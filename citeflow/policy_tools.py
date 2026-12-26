"""Dynamic policy-driven Pydantic tools with CLARIFY missing-field detection & OpenAI Tool Calling schemas."""

from __future__ import annotations

import math
import re
import unicodedata
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from pydantic import BaseModel, Field, StrictBool, StrictInt, ValidationError


class TravelCalcInput(BaseModel):
    destination: str = Field(..., description="出差目的城市，例如：成都、上海、北京、西安、东京")
    employee_level: str = Field("普通员工", description="员工职级：普通员工 / 实习生 / 总监级及以上")
    nights: StrictInt | None = Field(None, ge=0, le=60, description="住宿晚数，未说明时留空")
    travel_days: StrictInt | None = Field(None, ge=1, le=60, description="实际出差自然日（天）；未明确说明时必须留空为 null，不要自行假设")
    covered_meal_days: StrictInt | None = Field(None, ge=0, le=60, description="公司或客户统一安排全天用餐的天数。未说明时传 null，明确没有时才填 0")
    is_peak_season: bool = Field(False, description="是否属于 7-8 月暑假旺季或法定节假日前后 3 天")
    is_same_city: bool = Field(False, description="是否同城出差（如常驻城市市内拜访）")
    taxi_paid_cny: Decimal | None = Field(None, ge=0, max_digits=12, decimal_places=2, description="当日垫付打车费合计，单位元")
    hotel_paid_per_night_cny: Decimal | None = Field(None, ge=0, max_digits=12, decimal_places=2, description="明确给出的每晚住宿实付，单位元")
    special_client_accompanied: StrictBool | None = Field(None, description="有特殊客户陪同为 true，明确没有为 false，未说明留空")


class QpsExpansionInput(BaseModel):
    edition: str = Field(..., description="客户所购版本形态：标准 SaaS 版 / 企业专享版 / 私有化旗舰版")
    target_qps: StrictInt = Field(..., ge=1, le=2000, description="目标并发 QPS 上限")


class MultiYearQuoteInput(BaseModel):
    edition: str = Field(..., description="版本形态：标准 SaaS 版 / 企业专享版 / 私有化旗舰版")
    contract_years: StrictInt = Field(..., ge=1, le=10, description="连续签约年限（年）")
    custom_mcp_connectors: StrictInt = Field(0, ge=0, le=50, description="需要的定制 MCP 业务连接器数量")
    include_implementation: bool = Field(False, description="是否计入首年一次性实施交付费")
    require_mcp_mount: StrictBool = Field(False, description="是否要求在所购版本中实际挂载定制连接器")
    mcp_whitelisted: StrictBool | None = Field(None, description="明确说明接口在白名单中才填 true，明确不在才填 false")


def _money_int(val: Decimal) -> int:
    return int(val.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


_OVERSEAS = ("日本", "东京", "大阪", "新加坡", "美国", "纽约", "伦敦", "法国", "巴黎", "欧洲", "香港", "海外", "国外", "境外", "出国")
_EDITION_PATTERNS = {
    "标准 SaaS 版": r"标准\s*(?:SaaS\s*)?版|SaaS",
    "企业专享版": r"企业\s*版|专享",
    "私有化旗舰版": r"私有化|旗舰",
}


def _normalize_edition(raw: str) -> str:
    """Do not choose between conflicting editions or accept arbitrary pricing keys."""
    matches = [name for name, pattern in _EDITION_PATTERNS.items() if re.search(pattern, raw, re.I)]
    return matches[0] if len(matches) == 1 else ""


_FIELD_LABELS = {
    "edition": "版本形态",
    "target_qps": "目标并发 QPS",
    "contract_years": "连续签约年限",
    "custom_mcp_connectors": "定制 MCP 连接器总数",
    "destination": "出差城市或城市分级",
    "nights": "住宿晚数",
    "travel_days": "实际出差自然日天数",
    "covered_meal_days": "公司或客户统一安排全天用餐的天数",
    "taxi_paid_cny": "当日垫付打车费（元）",
    "hotel_paid_per_night_cny": "每晚酒店实付金额（元）",
    "special_client_accompanied": "是否有特殊客户陪同",
}


def _clarify(tool: str, names: list[str]) -> dict[str, Any]:
    fields = [{"name": name, "label": _FIELD_LABELS[name], "suggested": None} for name in names]
    return {
        "tool": tool, "tool_mode": "read_only", "status": "clarify",
        "reason": "请确认" + "和".join(f["label"] for f in fields) + "后再核算。",
        "missing_fields": fields, "confirmed": {}, "claims": [], "derivations": [],
    }


def _same_city_result(params: TravelCalcInput, travel_cfg: dict[str, Any]) -> dict[str, Any]:
    source = travel_cfg["source_doc"]
    documents = "垫付打车费须同时上传电子发票与完整行程单。"
    if params.special_client_accompanied:
        return {
            "tool": "calc_travel_reimbursement", "tool_mode": "read_only", "status": "unsupported",
            "source_doc": source, "claims": [], "derivations": [],
            "reason": "现行制度未规定有特殊客户陪同时的打车报销上限，需向财务核实。" + documents,
        }
    paid = params.taxi_paid_cny
    if paid is not None and params.special_client_accompanied is None:
        return _clarify("calc_travel_reimbursement", ["special_client_accompanied"])
    taxi = int(travel_cfg["taxi_daily_cap"])
    result = {"is_same_city": True, "hotel_total": 0, "meal_total": 0, "taxi_daily_cap": taxi}
    summary = (
        "同城出差不享受住宿补贴与跨城伙食补助。往返公共交通或网约车费用按实报销。"
        f"无特殊客户陪同时，垫付打车费单日上限 {taxi:,} 元。"
    )
    if paid is not None:
        limit = min(paid, Decimal(taxi))
        result.update(taxi_paid_cny=float(paid), taxi_reimbursable_cap=float(limit))
        summary += f"当日垫付 {paid:,} 元，最多可报 {limit:,} 元。"
    return {
        "tool": "calc_travel_reimbursement", "tool_mode": "read_only", "status": "ok",
        "source_doc": source, "result": result, "summary": summary + documents,
        "claims": [
            {"subject": "同城出差", "predicate": "住宿补贴", "value": 0, "unit": "CNY", "source_doc": source},
            {"subject": "市内交通", "predicate": "无特殊客户陪同时的单日打车上限", "value": taxi, "unit": "CNY/day", "source_doc": source},
        ],
        "derivations": [],
    }


def calc_travel_reimbursement(params: TravelCalcInput, live_policy: dict[str, Any]) -> dict[str, Any]:
    """Read-only travel allowance calculator backed by live-parsed DOC-FIN-002 policy tables."""
    travel_cfg = live_policy["travel"]
    tiers = travel_cfg["tiers"]
    dest = params.destination.strip()

    # Reject overseas / unknown cities rather than silently defaulting to Tier-2 domestic!
    if any(m in dest for m in _OVERSEAS):
        return {
            "tool": "calc_travel_reimbursement",
            "tool_mode": "read_only",
            "status": "unsupported",
            "reason": f"当前《企业差旅与费用报销管理制度（DOC-FIN-002）》仅覆盖国内三类城市，未包含「{dest}」等海外差旅标准，拒绝估算。",
            "claims": [],
            "derivations": [],
        }

    # Local transportation has a single policy, independent of hotel tiers.
    if params.is_same_city:
        return _same_city_result(params, travel_cfg)

    matched_tier_name = None
    matched_tier = None
    for tname, tcfg in tiers.items():
        if tname in dest or any(c in dest for c in tcfg["cities"]):
            matched_tier_name = tname
            matched_tier = tcfg
            break
    if matched_tier is None:
        return _clarify("calc_travel_reimbursement", ["destination"])

    if params.nights is None:
        return _clarify("calc_travel_reimbursement", ["nights"])
    if params.travel_days is not None and params.nights > params.travel_days:
        return {
            "tool": "calc_travel_reimbursement",
            "tool_mode": "read_only",
            "status": "invalid_args",
            "source_doc": travel_cfg["source_doc"],
            "reason": (
                f"参数矛盾：住宿晚数（{params.nights} 晚）不能大于实际出差自然日（{params.travel_days} 天），"
                "拒绝估算，请核实后重新输入。"
            ),
            "invalid_fields": [
                {
                    "name": "nights",
                    "label": "住宿晚数不能大于实际出差自然日",
                    "value": params.nights,
                    "constraint": f"必须小于等于 travel_days ({params.travel_days})",
                }
            ],
            "claims": [],
            "derivations": [],
        }

    is_dir = any(k in params.employee_level for k in ("总监", "VP", "副总裁"))
    base_hotel = Decimal(str(matched_tier["director"] if is_dir else matched_tier["standard"]))
    peak_ratio = Decimal(str(travel_cfg["peak_uplift_ratio"]))
    uplift_applicable = params.is_peak_season and matched_tier_name in ("一类城市", "二类城市")
    peak_percent = f"{float(peak_ratio * 100):g}%"
    peak_label = f"旺季上浮{peak_percent}" if uplift_applicable else "常规"
    location = dest if dest == matched_tier_name else f"{dest}（{matched_tier_name}）"
    raw_cap = base_hotel * (Decimal("1") + peak_ratio) if uplift_applicable else base_hotel
    nightly_cap = _money_int(raw_cap) if uplift_applicable else int(base_hotel)
    paid = params.hotel_paid_per_night_cny
    nightly = nightly_cap if paid is None else min(paid, Decimal(nightly_cap))
    hotel_total = float(nightly * params.nights) if paid is not None else nightly * params.nights
    hotel_math = (
        (f"{nightly_cap:,} 元/晚，与实付 {paid:,} 元/晚取低，按 " if paid is not None else "")
        + f"{nightly:,} 元/晚 × {params.nights} 晚 = {hotel_total:,} 元。"
        + ("旺季上浮需附当晚比价截图。" if uplift_applicable else "")
    )
    meal_daily = int(matched_tier["meal"])

    confirmed_info = {
        "destination": dest,
        "city_tier": matched_tier_name,
        "employee_level": "总监级及以上" if is_dir else "普通员工/实习生",
        "nights": params.nights,
        "peak_uplift": f"+{peak_percent}" if uplift_applicable else "无上浮",
        "nightly_hotel_cap": nightly_cap,
        "hotel_total": hotel_total,
        "meal_daily_rate": meal_daily,
    }
    if uplift_applicable and raw_cap != nightly_cap:
        confirmed_info["nightly_hotel_cap_unrounded"] = float(raw_cap)
        hotel_math += (
            f"旺季单晚上限未取整为 {raw_cap.normalize():f} 元，当前按元四舍五入至 {nightly_cap} 元。"
            "制度未明确取整方式，需复核。"
        )

    # Crucial business rule from DOC-FIN-002 2.2: meal allowance depends on ACTUAL calendar travel days
    # and whether full-day conference meals were provided (half-rate if covered)!
    if params.travel_days is None or params.covered_meal_days is None:
        missing = []
        for name, days, label in (
            ("travel_days", params.travel_days, _FIELD_LABELS["travel_days"]),
            ("covered_meal_days", params.covered_meal_days, _FIELD_LABELS["covered_meal_days"]),
        ):
            if days is None:
                missing.append({"name": name, "label": label, "suggested": None})
            else:
                confirmed_info[name] = days
        needed = "和".join(field["label"] for field in missing)
        return {
            "tool": "calc_travel_reimbursement",
            "tool_mode": "read_only",
            "status": "clarify",
            "source_doc": travel_cfg["source_doc"],
            "confirmed": confirmed_info,
            "missing_fields": missing,
            "summary": (
                f"已确认{location}{peak_label}住宿报销上限为 "
                f"{hotel_math}"
                f"伙食补助按实际出差自然日发放，每天 {meal_daily} 元，统一安排全天用餐的当天减半。"
                f"请补充{needed}。"
                + ("没有统一安排全天用餐，请填 0。" if params.covered_meal_days is None else "")
            ),
            "claims": [
                {"subject": matched_tier_name, "predicate": "常规住宿上限", "value": int(base_hotel), "unit": "CNY/night", "source_doc": travel_cfg["source_doc"]},
                {"subject": matched_tier_name, "predicate": "伙食补助标准", "value": meal_daily, "unit": "CNY/day", "source_doc": travel_cfg["source_doc"]},
            ],
            "derivations": (
                [{"label": "旺季单晚住宿上限", "operation": "mul", "inputs": [int(base_hotel), float(Decimal("1") + peak_ratio)], "result": nightly_cap, "unit": "CNY/night"}]
                if uplift_applicable else []
            ) + [
                {"label": "住宿实付可报总额" if paid is not None else "住宿总上限", "operation": "mul", "inputs": [float(nightly), params.nights], "result": hotel_total, "unit": "CNY"},
            ],
        }

    if params.covered_meal_days > params.travel_days:
        return {
            "tool": "calc_travel_reimbursement",
            "tool_mode": "read_only",
            "status": "invalid_args",
            "source_doc": travel_cfg["source_doc"],
            "reason": (
                f"参数矛盾：统一安排全天用餐天数（{params.covered_meal_days} 天）"
                f"不能大于实际出差自然日（{params.travel_days} 天），拒绝估算，请核实后重新输入。"
            ),
            "invalid_fields": [
                {
                    "name": "covered_meal_days",
                    "label": "公司或客户统一安排全天用餐的天数",
                    "value": params.covered_meal_days,
                    "constraint": f"必须小于等于 travel_days ({params.travel_days})",
                }
            ],
            "claims": [],
            "derivations": [],
        }

    covered = params.covered_meal_days
    normal_days = params.travel_days - covered
    half_rate = Decimal(meal_daily) / 2
    meal_total = _money_int(normal_days * Decimal(meal_daily) + covered * half_rate)
    grand_total = float(nightly * params.nights + meal_total) if paid is not None else hotel_total + meal_total

    return {
        "tool": "calc_travel_reimbursement",
        "tool_mode": "read_only",
        "status": "ok",
        "source_doc": travel_cfg["source_doc"],
        "result": {
            **confirmed_info,
            "travel_days": params.travel_days,
            "covered_meal_days": covered,
            "meal_total": meal_total,
            "grand_total": grand_total,
        },
        "summary": (
            f"{location}{peak_label}住宿上限 "
            f"{hotel_math}"
            f"定额伙食补助按 {params.travel_days} 个自然日核算（常规 {normal_days} 天 × {meal_daily} 元"
            + (f" + 统一用餐 {covered} 天 × {half_rate:g} 元" if covered else "")
            + f"）= {meal_total:,} 元；合计报销上限 {grand_total:,} 元。"
        ),
        "claims": [
            {"subject": matched_tier_name, "predicate": "常规住宿上限", "value": int(base_hotel), "unit": "CNY/night", "source_doc": travel_cfg["source_doc"]},
            {"subject": matched_tier_name, "predicate": "伙食补助标准", "value": meal_daily, "unit": "CNY/day", "source_doc": travel_cfg["source_doc"]},
        ],
        "derivations": (
            [{"label": "旺季单晚住宿上限", "operation": "mul", "inputs": [int(base_hotel), float(Decimal("1") + peak_ratio)], "result": nightly_cap, "unit": "CNY/night"}]
            if uplift_applicable else []
        ) + [
            {"label": "住宿实付可报总额" if paid is not None else "住宿总上限", "operation": "mul", "inputs": [float(nightly), params.nights], "result": hotel_total, "unit": "CNY"},
            {"label": "伙食补助（合并后按元取整）", "operation": "mul", "inputs": [normal_days + covered / 2, meal_daily], "result": meal_total, "unit": "CNY"},
            {"label": "差旅报销合计", "operation": "sum", "inputs": [hotel_total, meal_total], "result": grand_total, "unit": "CNY"},
        ],
    }


def calc_qps_expansion(params: QpsExpansionInput, live_policy: dict[str, Any]) -> dict[str, Any]:
    """Read-only QPS expansion calculator backed by live-parsed DOC-PRICE-006 PDF tables."""
    pcfg = live_policy["pricing"]
    ed = _normalize_edition(params.edition)
    ed_info = pcfg.get(ed)
    if not ed_info:
        return _clarify("calc_qps_expansion", ["edition"])

    if not ed_info["supports_qps_pack"]:
        return {
            "tool": "calc_qps_expansion",
            "tool_mode": "read_only",
            "status": "unsupported",
            "source_doc": pcfg["source_doc"],
            "reason": f"根据《云枢部署规格与硬件报价表（DOC-PRICE-006）》，「专属 QPS 弹性扩容」仅限企业专享版按年加购，{ed}（默认含 {ed_info['qps']} QPS）不适用该扩容包。",
            "claims": [
                {"subject": ed, "predicate": "默认并发 QPS", "value": ed_info["qps"], "unit": "QPS", "source_doc": pcfg["source_doc"]},
            ],
            "derivations": [],
        }

    base_qps = int(ed_info["qps"])
    unit_qps = int(pcfg["qps_pack_unit"])
    unit_price = int(pcfg["qps_pack_price"])
    delta_qps = max(0, params.target_qps - base_qps)
    packs = math.ceil(delta_qps / unit_qps) if delta_qps > 0 else 0
    extra_annual = packs * unit_price

    return {
        "tool": "calc_qps_expansion",
        "tool_mode": "read_only",
        "status": "ok",
        "source_doc": pcfg["source_doc"],
        "result": {
            "edition": ed,
            "base_qps": base_qps,
            "target_qps": params.target_qps,
            "delta_qps": delta_qps,
            "pack_unit_qps": unit_qps,
            "packs_needed": packs,
            "pack_unit_price": unit_price,
            "annual_extra_cny": extra_annual,
        },
        "summary": (
            f"{ed}默认含 {base_qps} QPS，扩容至 {params.target_qps} QPS 需净增 {delta_qps} QPS，"
            f"对应加购 {packs} 份「每增 {unit_qps} QPS」弹性扩容包（单价 {unit_price:,} 元/年），"
            f"每年新增费用 {extra_annual:,} 元。"
        ),
        "claims": [
            {"subject": ed, "predicate": "默认并发 QPS", "value": base_qps, "unit": "QPS", "source_doc": pcfg["source_doc"]},
            {"subject": "专属 QPS 弹性扩容", "predicate": "单价", "value": unit_price, "unit": "CNY/year", "source_doc": pcfg["source_doc"]},
        ],
        "derivations": [
            {"label": "扩容年度增量费用", "operation": "mul", "inputs": [packs, unit_price], "result": extra_annual, "unit": "CNY/year"},
        ],
    }


def calc_multiyear_mcp_quote(params: MultiYearQuoteInput, live_policy: dict[str, Any]) -> dict[str, Any]:
    """Read-only enterprise software & custom MCP connector quote calculator (supports >=3 years!)."""
    pcfg = live_policy["pricing"]
    ed = _normalize_edition(params.edition)
    ed_info = pcfg.get(ed)
    if not ed_info:
        return _clarify("calc_multiyear_mcp_quote", ["edition"])

    if params.require_mcp_mount and (
        ed == "标准 SaaS 版" or (ed == "企业专享版" and params.mcp_whitelisted is False)
    ):
        scope = "标准 SaaS 版不支持 MCP 挂载" if ed == "标准 SaaS 版" else "企业专享版仅支持白名单 MCP"
        return {
            "tool": "calc_multiyear_mcp_quote", "tool_mode": "read_only", "status": "unsupported",
            "source_doc": "DOC-PROD-001", "claims": [], "derivations": [],
            "reason": f"产品手册规定{scope}。按当前挂载要求不能给出可交付的合同总价。",
        }
    annual = Decimal(str(ed_info["annual"]))
    impl = int(ed_info["impl"]) if params.include_implementation else 0
    if params.contract_years >= 3:
        discount = Decimal(str(pcfg["discount_3y"]))
        free_mcp = int(pcfg["free_mcp_on_3y"])
    elif params.contract_years == 2:
        discount = Decimal(str(pcfg["discount_2y"]))
        free_mcp = 0
    else:
        discount = Decimal("1.0")
        free_mcp = 0

    discounted_annual = _money_int(annual * discount)
    software_total = discounted_annual * params.contract_years
    billable_mcp = max(0, params.custom_mcp_connectors - free_mcp)
    mcp_unit = int(pcfg["mcp_connector_price"])
    mcp_total = billable_mcp * mcp_unit
    grand_total = software_total + impl + mcp_total

    discount_label = f"{float(discount * 10):.1f} 折" if discount < Decimal("1.0") else "原价（无多年度折扣）"
    quote_claims = [
        {"subject": ed, "predicate": "年度软件费", "value": int(annual), "unit": "CNY/year", "source_doc": pcfg["source_doc"]},
    ]
    if impl > 0:
        quote_claims.append({"subject": ed, "predicate": "实施交付费", "value": impl, "unit": "CNY/once", "source_doc": pcfg["source_doc"]})
    if params.custom_mcp_connectors > 0:
        quote_claims.append({"subject": "定制 MCP 业务连接器开发", "predicate": "单价", "value": mcp_unit, "unit": "CNY/once", "source_doc": pcfg["source_doc"]})

    quote_derivs = []
    if params.contract_years > 1:
        quote_derivs.extend([
            {"label": "折后年度软件费（按元取整）", "operation": "mul", "inputs": [int(annual), float(discount)], "result": discounted_annual, "unit": "CNY/year"},
            {"label": "合同期软件费", "operation": "mul", "inputs": [discounted_annual, params.contract_years], "result": software_total, "unit": "CNY"},
        ])
    if free_mcp and params.custom_mcp_connectors:
        applied = min(free_mcp, params.custom_mcp_connectors)
        quote_derivs.append({"label": "付费连接器数量", "operation": "sub", "inputs": [params.custom_mcp_connectors, applied], "result": billable_mcp, "unit": "个"})
    if billable_mcp > 0:
        quote_derivs.append({"label": "付费定制连接器费用", "operation": "mul", "inputs": [billable_mcp, mcp_unit], "result": mcp_total, "unit": "CNY"})
    if impl > 0 or billable_mcp > 0 or params.contract_years > 1:
        quote_derivs.append({"label": "报价合计", "operation": "sum", "inputs": [software_total, impl, mcp_total], "result": grand_total, "unit": "CNY"})

    return {
        "tool": "calc_multiyear_mcp_quote",
        "tool_mode": "read_only",
        "status": "ok",
        "source_doc": pcfg["source_doc"],
        "result": {
            "edition": ed,
            "contract_years": params.contract_years,
            "list_annual_cny": int(annual),
            "discount_ratio": float(discount),
            "discounted_annual_cny": discounted_annual,
            "software_total_cny": software_total,
            "implementation_cny": impl,
            "requested_mcp": params.custom_mcp_connectors,
            "free_mcp": free_mcp,
            "billable_mcp": billable_mcp,
            "mcp_unit_price_cny": mcp_unit,
            "mcp_total_cny": mcp_total,
            "grand_total_cny": grand_total,
        },
        "summary": (
            f"{ed}连续签约 {params.contract_years} 年享软件费 {discount_label}（折后 {discounted_annual:,} 元/年，"
            f"{params.contract_years} 年软件费合计 {software_total:,} 元）；"
            + (f"连续签约 3 年及以上免费赠送 {free_mcp} 个定制 MCP 连接器名额，" if free_mcp else "")
            + (f"需求 {params.custom_mcp_connectors} 个连接器实际需额外付费 {billable_mcp} 个 × {mcp_unit:,} 元 = {mcp_total:,} 元" if params.custom_mcp_connectors else "本次未计入定制 MCP 连接器")
            + (f"；另含一次性实施交付费 {impl:,} 元（不参与折扣）" if impl else "")
            + f"；测算总计 {grand_total:,} 元。"
        ),
        "claims": quote_claims,
        "derivations": quote_derivs,
    }


OPENAI_TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "calc_travel_reimbursement",
            "description": "按最新财务制度核算企业国内差旅住宿上限与定额伙食补助。出差自然日与统一安排全天用餐天数分别核实。未说明的天数传 null，明确没有统一用餐才填 0。",
            "parameters": TravelCalcInput.model_json_schema(),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calc_qps_expansion",
            "description": "按最新 PDF 报价表核算云枢 QPS 并发弹性扩容年度增量费用，并校验版本适用资格。",
            "parameters": QpsExpansionInput.model_json_schema(),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calc_multiyear_mcp_quote",
            "description": "按最新 PDF 报价表核算多年签约阶梯折扣、赠送及付费定制 MCP 连接器与实施费总报价。",
            "parameters": MultiYearQuoteInput.model_json_schema(),
        },
    },
]


REGISTERED_TOOL_MAP: dict[str, tuple[type[BaseModel], Any]] = {
    "calc_travel_reimbursement": (TravelCalcInput, calc_travel_reimbursement),
    "calc_qps_expansion": (QpsExpansionInput, calc_qps_expansion),
    "calc_multiyear_mcp_quote": (MultiYearQuoteInput, calc_multiyear_mcp_quote),
}


def execute_registered_tool(
    tool_name: str,
    raw_args: dict[str, Any],
    live_policy: dict[str, Any],
) -> dict[str, Any]:
    """Bounded, allowlisted tool execution with strict Pydantic argument validation."""
    entry = REGISTERED_TOOL_MAP.get(tool_name)
    if entry is None:
        return {
            "tool": tool_name,
            "status": "rejected_unregistered",
            "reason": f"安全策略拒绝执行未注册工具：{tool_name}",
            "claims": [],
            "derivations": [],
        }
    schema_cls, fn = entry
    try:
        validated = schema_cls.model_validate(raw_args)
    except ValidationError as exc:
        missing = []
        inv_fields = []
        for err in exc.errors():
            loc = ".".join(str(p) for p in (err.get("loc") or ())) or "arguments"
            if loc in _FIELD_LABELS and (err["type"] == "missing" or err.get("input") is None):
                missing.append(loc)
                continue
            inv_fields.append({
                "name": loc,
                "label": _FIELD_LABELS.get(loc, loc),
                "value": err.get("input"),
                "constraint": str(err.get("msg") or "invalid value"),
            })
        if missing and not inv_fields:
            return _clarify(tool_name, missing)
        return {
            "tool": tool_name,
            "status": "invalid_args",
            "reason": "请核对" + "、".join(f["label"] for f in inv_fields) + "，参数类型或取值超出允许范围。",
            "invalid_fields": inv_fields,
            "claims": [],
            "derivations": [],
        }
    return fn(validated, live_policy)


# Capture the *whole* signed quantity. Unsupported fractions must fail validation,
# never turn e.g. "60.5 QPS" into 5 QPS or silently drop the sign of "-3 晚".
_NUMBER = r"((?:[+-]\s*)?\d+(?:[,.]\d+)*)"
_CHINESE_COUNT = re.compile(r"(?<![第零〇一两二三四五六七八九十百千点])([零〇一两二三四五六七八九十百千]+)(?=\s*(?:QPS|年|晚|天|自然日|个|月|元))", re.I)
_DESTINATIONS = (
    *_OVERSEAS,
    "北京", "上海", "深圳", "广州", "杭州", "成都", "重庆", "武汉", "南京", "苏州", "西安",
    "厦门", "贵阳", "昆明", "绵阳", "德阳", "南宁", "太原", "一类城市", "二类城市", "三类城市",
)


def _convert_count(match: re.Match[str]) -> str:
    """Convert only unambiguous counts with a unit, without changing policy names."""
    raw = match.group(1).replace("两", "二").replace("〇", "零")
    digits = "零一二三四五六七八九"
    if raw in digits and len(raw) == 1:
        return str(digits.index(raw))
    # Do not guess abbreviated forms such as 两百五 (205 or 250).
    if not re.fullmatch(r"(?:[一二三四五六七八九]千)?(?:零?[一二三四五六七八九]百)?(?:零?[一二三四五六七八九]?十)?(?:零?[一二三四五六七八九])?", raw):
        return match.group(0)
    if re.search(r"[百千][一二三四五六七八九]$", raw):
        return match.group(0)
    total = 0
    current = 0
    for char in raw:
        if char in digits:
            current = digits.index(char)
        else:
            total += (current or 1) * {"十": 10, "百": 100, "千": 1000}[char]
            current = 0
    return str(total + current)


def _quantity(match: re.Match[str] | None) -> int | str | None:
    if not match:
        return None
    raw = match.group(1).replace(" ", "")
    if re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?", raw):
        raw = raw.replace(",", "")
    # Keep invalid inputs unchanged for field-specific errors in execute_registered_tool.
    return int(raw) if re.fullmatch(r"[+-]?\d{1,9}", raw) else raw


def _travel_location(query: str, tiers: dict[str, Any]) -> tuple[str | None, bool]:
    """Exclude the point of departure. A local visit also needs a local marker."""
    cities = "|".join(_DESTINATIONS)
    resident = re.search(rf"({cities})市?\s*驻地|常驻(?:地)?(?:在|为)?\s*({cities})", query)
    home = (resident.group(1) or resident.group(2)) if resident else None
    route = re.sub(rf"(?:从|由)\s*(?:{cities})市?|(?:{cities})市?\s*出发", "", query)
    candidates = set(re.findall(cities, route))
    if home:
        candidates.discard(home)
    # A city and its matching grade refer to a single destination. Never ignore a conflicting grade.
    if len(candidates) == 2:
        for tier, info in tiers.items():
            if tier in candidates and candidates.intersection(info["cities"]):
                candidates.discard(tier)
                break
    negated = re.search(r"(?:非|不(?:是|属于|算)?)\s*同城|跨城|异地", query)
    local = "同城" in query or (home and "市内" in query and not candidates)
    same_city = bool(local and not negated)
    if not candidates and same_city:
        return home or "同城", True
    if candidates and candidates.issubset(_OVERSEAS):
        return next(name for name in _OVERSEAS if name in candidates), False
    if not candidates and re.search(r"地级市|县级行政区|(?:到|去|赴)(?:外地)?[\u4e00-\u9fff]{2,9}县(?:出差|的出差|办事|[,。])", route):
        return "三类城市", False
    return (candidates.pop() if len(candidates) == 1 else None), same_city


def _taxi_args(q: str) -> dict[str, Any]:
    special = None
    accompanied = r"(?:特殊客户陪同|陪同特殊客户)"
    if re.search(rf"(?:有无|有没有|是否有?){accompanied}", q):
        special = None
    elif re.search(rf"(?:无|没有|未有?|不涉及|没|不)\s*{accompanied}", q):
        special = False
    elif re.search(accompanied, q):
        special = True
    # Only an outlay tied to the trip is eligible. A quoted policy limit is not a payment.
    amount = re.search(
        rf"(?:垫付|支付|实付|打车|网约车|车费)(?:了|的|当日|打车|网约车|车费|费|共计|合计|共|为|花了|:|\s)*{_NUMBER}\s*元", q
    )
    return {"taxi_paid_cny": _quantity(amount), "special_client_accompanied": special}


_DAY_COUNT = rf"(?<!第){_NUMBER}\s*(?:个?自然日|天)"
_MEAL = r"统一(?:安排)?(?:全天)?(?:会务)?用餐|全天(?:会务|会议)?(?:用餐|餐|伙食)|三餐|早中晚(?:餐|饭)"
_SELF_MEAL = r"自理|自行(?:就|用)餐|自己(?:吃|解决|付|管饭)|没人(?:管饭|包饭)|没(?:有)?安排吃饭"


def _trip_span(q: str) -> int | None:
    """Count inclusive calendar days only for a clear same-month itinerary."""
    span = re.search(
        r"(\d{1,2})月(\d{1,2})日(?:至|到|出发、|[^。月日]{1,16},到?)(?:(\d{1,2})月)?(\d{1,2})日", q
    )
    if not span:
        return None
    month, first, end_month, last = span.groups()
    if end_month and month != end_month:
        return None
    if 1 <= int(month) <= 12 and 1 <= int(first) <= int(last) <= (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)[int(month)-1]:
        return int(last) - int(first) + 1
    return None


def _trip_meals(q: str, same_day: bool) -> tuple[int | str | None, int | str | None]:
    """A duration in a meal clause alone does not establish trip length."""
    days = 1 if same_day else _trip_span(q)
    covered = None
    self_paid = False
    unknown = False
    for clause in re.split(r"[,。;?！!]", q):
        duration = re.search(_DAY_COUNT, clause)
        meal = re.search(_MEAL, clause)
        supplied = meal and re.search(r"统一|公司|客户|会务餐", clause)
        if re.search(_SELF_MEAL, clause) and not re.search(r"其他|剩下|另外|其余|首尾|另\d|随后", clause):
            self_paid = True
        if re.search(rf"(?:无|没有|未)(?:{_MEAL})", clause) and not re.search(r"有无|有没有|是否", clause):
            self_paid = True
            supplied = False
        if duration and (not supplied or re.search(r"(?:出差|行程)(?:共|计)?\s*$", clause[:duration.start()])
                         or re.match(r"的?出差|住|\d+晚", clause[duration.end():])):
            if days is None and not re.search(r"最后|剩下|首尾|另|接下来", clause[:duration.start()]):
                days = _quantity(duration)
        if not supplied:
            continue
        if re.search(r"部分|几天|是否|有没有|有无|不确定|待定", clause):
            unknown = True
            continue
        if re.search(r"除最后1天外.*每天", clause):
            covered = days - 1 if isinstance(days, int) else None
            continue
        ordinals = re.findall(r"第[一二三四五六七八九十\d]+天|最后1天|返程那天|到达那天|\d{1,2}日", clause)
        if ordinals and (not duration or "最后1天" in clause or re.search(r"第.+天", clause)):
            covered = len(set(ordinals))
            continue
        after = re.search(rf"(?:{_MEAL})(?:的?天数)?\s*(?:共|为|是|:)?\s*{_DAY_COUNT}", clause)
        count = after or duration
        if count:
            covered = _quantity(count)
            if days is None and (re.search(r"天(?:都|全部|全由)|全由", clause) or "全程" in clause):
                days = covered
        elif same_day or "一整天" in clause:
            covered = 1
        elif re.search(r"全程|每天|全部", clause):
            covered = days
        else:
            unknown = True
    if unknown:
        return days, None
    return days, 0 if covered is None and self_paid else covered


def _travel_args(q: str, tiers: dict[str, Any]) -> dict[str, Any] | None:
    if not any(k in q for k in ("出差", "住宿", "伙食", "差旅", "打车", "网约车", "车费", "酒店", "餐补", "房费", "跨城", "公干")):
        return None
    destination, same_city = _travel_location(q, tiers)
    # A weekday followed by a count (周三两天) is not a single numeral.
    q = re.sub(r"(周|星期)([一二三四五六日])(?=[一两二三四五六七八九十]+天)", r"\1\2 ", q)
    q = _CHINESE_COUNT.sub(_convert_count, q)
    q = re.sub(r"(?<!第)([一两二三四五六七八九十]+)(?=夜|宿)", _convert_count, q)
    nights = _quantity(re.search(rf"(?:只付了|付费住|入住|住了?)\s*{_NUMBER}\s*晚", q)
                       or re.search(rf"(?<!第){_NUMBER}\s*(?:个?晚|夜|宿)", q))
    same_day = bool(re.search(r"当[天日](?:返回|往返|来回)|早上去晚上就?回", q))
    if nights is None and not same_day and not same_city and destination not in _OVERSEAS and not (
        re.search(_DAY_COUNT, q) and re.search(r"住宿|酒店|房费|住店", q)
    ):
        return None
    if nights is None and (same_day or same_city):
        nights = 0

    days, covered = _trip_meals(q, same_day)
    paid = re.search(rf"每晚(?:酒店|房费)?(?:实付|花了)?\s*{_NUMBER}\s*元", q)
    if nights == 1 and not paid:
        paid = re.search(rf"(?:酒店(?:实付|花了)|房费实付|住了?1晚)\s*{_NUMBER}\s*元", q)
    peak = re.search(r"(?<!\d)[78]\s*月|(?<!非)(?<!不是)(?:暑假|旺季|节假日)", q)
    return {
        "destination": destination,
        "employee_level": "总监级及以上" if re.search(r"总监|VP|副总裁", q, re.I) else "普通员工",
        "nights": nights,
        "travel_days": days,
        "covered_meal_days": covered,
        "is_peak_season": bool(peak),
        "is_same_city": same_city,
        **({"hotel_paid_per_night_cny": _quantity(paid)} if paid else {}),
        **(_taxi_args(q) if same_city else {}),
    }


def _qps_target(q: str, base_qps: int | None = None) -> int | str | None:
    # Normalize explicit request rates, never seats, daily totals or pack sizes.
    q = re.sub(
        rf"每秒(?:钟)?(?:要|需|最多|达到|处理|发送|发|承载|支持|\s)*{_NUMBER}\s*(?:次|笔|个)\s*(?:查询请求|请求|查询|调用)",
        r"\1 QPS", q,
    )
    q = re.sub(rf"每(?:增|包|份)?\s*(?:增加|新增|含|加)?\s*{_NUMBER}\s*QPS", "", q, flags=re.I)
    rates = list(re.finditer(rf"{_NUMBER}\s*QPS", q, re.I))
    if not rates and re.search(r"(?<![不非])(?:均匀|平均分配|均摊)", q) and "每秒" in q:
        minutes = list(re.finditer(rf"每分钟\s*{_NUMBER}\s*(?:个|次|笔)\s*(?:请求|查询|调用)", q))
        per_minute = _quantity(minutes[0]) if len(minutes) == 1 else None
        if isinstance(per_minute, int) and per_minute > 0 and per_minute % 60 == 0:
            return per_minute // 60

    # Add peaks only when explicitly asked to size for their sum.
    if re.search(r"相加|峰值求和|峰值之和", q):
        pair = re.search(rf"{_NUMBER}\s*(?:QPS)?\s*(?:和|与|、|\+)\s*{_NUMBER}\s*QPS", q, re.I)
        if pair and all(pair.start() <= r.start() < pair.end() for r in rates):
            left = _quantity(pair)
            right = _quantity(rates[-1])
            if isinstance(left, int) and isinstance(right, int) and left > 0 and right > 0:
                return left + right
        return None
    if re.search(rf"\d\s*(?:QPS)?\s*(?:或(?:者)?|和|与|、|~|至|-)\s*{_NUMBER}\s*QPS", q, re.I):
        return None

    headroom = re.search(rf"(?:多留|预留|另留|再留|再加|加上)\s*{_NUMBER}\s*QPS", q, re.I)
    if headroom and "峰值" in q:
        peaks = [r for r in rates if not headroom.start() <= r.start() < headroom.end()]
        peak = _quantity(peaks[0]) if len(peaks) == 1 else None
        margin = _quantity(headroom)
        if isinstance(peak, int) and isinstance(margin, int) and peak > 0 and margin >= 0:
            return peak + margin
        return None
    if re.search(r"(?:多留|预留|另留|再留).{0,10}(?:QPS|余量|%)", q, re.I):
        return None

    destination = r"(?:扩容?|提[升高]?|增加|调|拉|扛|升)\s*[到至]|改[为成]了?|目标(?:并发)?\s*(?:QPS)?(?:上限)?\s*[为是:]?"
    targets = list(re.finditer(
        rf"(?:{destination})\s*{_NUMBER}(?!\d|[,.]\d|\s*(?:人|个|万|元|%|包|份|年|名|台|位|次))",
        q, re.I,
    ))
    if targets:
        return _quantity(targets[0]) if len(targets) == 1 else None

    anchored = re.search(r"原配|自带|默认|基础(?:配额|额度|容量|\s*QPS)", q, re.I)
    if anchored and re.search(r"翻\s*1\s*倍|翻倍|扩为\s*2\s*倍", q):
        return base_qps * 2 if base_qps and not rates else None
    increments = list(re.finditer(
        rf"(?:增加|新增|再加|再增|加上|提升)\s*{_NUMBER}(?=\s*(?:QPS|或|和|与|[,。;?、]|$))", q, re.I
    ))
    if increments:
        starts = list(re.finditer(
            rf"(?:从|当前|现有|已有|目前|默认|原有|原来)(?:默认|并发|QPS|上限|为|是|:|\s)*{_NUMBER}(?=\s*(?:QPS|再加|增加|提升))",
            q, re.I,
        ))
        if len(increments) != 1 or len(starts) > 1 or re.search(r"或(?:者)?\s*\d", q):
            return None
        start = _quantity(starts[0]) if starts else (base_qps if anchored else None)
        increment = _quantity(increments[0])
        if isinstance(start, int) and isinstance(increment, int) and start > 0 and increment > 0:
            return start + increment
        return None
    if len(rates) == 1 and not re.search(
        r"(?:从|默认|现有|原有|当前|已有|目前|每增|每包|每份|加购|扩容|再加|增量)(?:并发|上限|为|是|有|:|\s)*$",
        q[:rates[0].start()],
    ):
        return _quantity(rates[0])
    return None


def _connector_count(q: str) -> int | str | None:
    # Count requested connectors before applying the allowance from the price sheet.
    item = r"(?:MCP(?:\s*(?:业务|定制|业务定制)?\s*(?:连接器|接口|对接|开发))?|连接器)"
    demand = re.sub(rf"(?:赠送|赠|送|免费赠予)\s*{_NUMBER}\s*个\s*(?:定制)?\s*{item}", "", q, flags=re.I)
    if not re.search(item, demand, re.I):
        return 0
    excluded = r"(?:不(?:做|开发|含|包含|需要|要|计入)|无[需须])\s*(?:(?:定制|任何|额外|新增)\s*)*"
    no_demand = rf"(?:没有|无)\s*(?:任何)?(?:定制)?\s*{item}\s*(?:的)?(?:定制)?需求|{item}\s*(?:没有|无)(?:定制)?需求"
    if re.search(rf"{excluded}{item}|{no_demand}|{item}\s*1\s*个(?:也|都)不", demand, re.I):
        return 0
    if re.search(r"\d\s*(?:个)?\s*(?:或|还是|到|至|~|-)\s*\d\s*个", demand):
        return None
    modifiers = r"(?:定制|业务|额外|(?:已进|已获|不在)?白名单(?:里|内|批准)?的?|[A-Za-z]+\s*的)"
    counts = list(re.finditer(rf"{_NUMBER}\s*个\s*(?:{modifiers}\s*)*{item}", demand, re.I))
    counts.extend(re.finditer(
        rf"{item}\s*(?:定制需求|需求|数量)?\s*(?:为|是|:|共|合计|总共|就)?\s*{_NUMBER}\s*个", demand, re.I
    ))
    if len(counts) != 1:
        return None
    count = _quantity(counts[0])
    prefix = demand[:counts[0].start()]
    if re.search(r"每(?:套|个系统|个业务系统)(?:要|需要|做|定制|\s)*$", prefix):
        systems = _quantity(re.search(rf"{_NUMBER}\s*(?:套|个)(?:业务)?系统", prefix))
        return systems * count if isinstance(systems, int) and systems > 0 and isinstance(count, int) else None
    if re.search(r"各(?:要|需要|做|定制|\s)*$", prefix):
        systems = re.search(r"([A-Za-z][\w.-]*(?:\s*(?:、|和|与|及)\s*[A-Za-z][\w.-]*)+)\s*各", prefix, re.ASCII)
        if not systems or not isinstance(count, int):
            return None
        return len(re.split(r"、|和|与|及", systems[1])) * count
    return count


def _contract_args(q: str) -> dict[str, Any] | None:
    # Existing or explicitly excluded subscriptions provide context, not a second order.
    if re.search(r"QPS|每秒|扩容", q, re.I):
        if re.search(r"(?:只|仅)(?:核算|算|看|报|列)\s*(?:QPS\s*)?扩容", q, re.I):
            return None
        base = r"(?:基础)?(?:订阅费?|软件费)"
        q = re.sub(rf"(?:买了|已买|已购|已有|不重算|不算|不含|不计入|剔除)\s*{base}|{base}\s*(?:剔出|剔除|不重算|不计|不算)", "", q)
    # Repeated equivalent durations (e.g. 24 months and two years) describe one contract.
    terms = list(re.finditer(rf"{_NUMBER}\s*(年(?!度)|个月)", q))
    first = "首年总费用" in q or ("软件费" in q and "实施交付费" in q and "合同" not in q)
    products = re.search(r"订阅|MCP|连接器|软件|实施|交付", q, re.I)
    purchase = re.search(r"签|续约|订阅|买|采购|合同", q)
    price = re.search(r"折|报价|总价|总费|全款|合计|多少|预算|费用|花费|软件费|金额|付款|价格|付钱", q)
    if not first:
        if not (products or purchase or _normalize_edition(q)):
            return None
        if not (price or (terms and products)):
            return None
        if not terms and not (purchase and products and price):
            return None
        if not products and re.search(r"QPS|每秒|扩容", q, re.I):
            return None

    if re.search(r"(?:半年|年半|年零?\s*\d+\s*个月)", q):
        # The tool quotes whole-year contracts only.
        terms = []
        first = False

    durations = set()
    for term in terms:
        value = _quantity(term)
        if term[2] == "个月":
            value = value // 12 if isinstance(value, int) and value % 12 == 0 else None
        durations.add(value)
    contract_years = next(iter(durations)) if len(durations) == 1 else (1 if first and not terms else None)
    if re.search(r"\d\s*(?:或(?:者)?|和|与|、|~|至|-)\s*\d\s*(?:年|个月)", q):
        contract_years = None

    implementation = "实施" in q or "交付" in q or "首年总费用" in q
    exclude = r"(?:不(?:包含|含|包括|计入|算|计|要|需要)|排除|去掉|无[需须])\s*(?:一次性?|首年|现场|\s)*"
    if re.search(rf"{exclude}(?:实施|交付)|(?:实施(?:交付)?|交付)费?不(?:计|含|算)", q):
        implementation = False
    args = {
        "contract_years": contract_years,
        "custom_mcp_connectors": _connector_count(q),
        "include_implementation": implementation,
    }
    if "挂载" in q and not re.search(r"(?:不|不用|不需|不需要|无需)\s*挂载", q):
        args["require_mcp_mount"] = True
    if re.search(r"不在白名单|未(?:进|入|列入)白名单|白名单(?:以)?外|非白名单", q):
        args["mcp_whitelisted"] = False
    return args


def plan_deterministic_tool_calls(
    query: str,
    clarify_overrides: dict[str, Any] | None = None,
    *,
    live_policy: dict[str, Any] | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    """Plan explicit business calculations and merge only their own clarification fields."""
    q = unicodedata.normalize("NFKC", str(query or "")).replace("\u2212", "-")
    q = _CHINESE_COUNT.sub(_convert_count, q)
    if "QPS" in q.upper():
        q = re.sub(r"(?<=增加)([零〇一两二三四五六七八九十百千]+)(?=[,。?；;\s]|$)", _convert_count, q)
    q = re.sub(r"负(?=\d)", "-", q)
    ov = clarify_overrides or {}
    planned = []
    travel = _travel_args(q, (live_policy or {}).get("travel", {}).get("tiers", {}))
    if travel:
        planned.append(("calc_travel_reimbursement", travel))
    edition = _normalize_edition(q) or None
    q = re.sub(r"(?<![第零〇一两二三四五六七八九十百千点])([零〇一两二三四五六七八九十百千]+)(?=\s*(?:套|倍|(?:次|笔)(?:请求|调用|查询)))", _convert_count, q)
    if re.search(r"QPS|每秒.{0,12}(?:请求|查询|调用)", q, re.I) and re.search(
        r"扩容|扩到|扩至|提到|改[为成]|增购|加购|买|翻\s*1?\s*倍|峰值|余量|包数|年费|加价|年增费|多付|(?:增加|新增|再加|再增|提升)\s*(?:到|至)?\s*[-+]?\d", q,
    ):
        policy = (live_policy or {}).get("pricing") or {}
        selected = _normalize_edition(str(ov.get("edition", edition)))
        base_qps = policy.get(selected, {}).get("qps")
        planned.append(("calc_qps_expansion", {"edition": edition, "target_qps": _qps_target(q, base_qps)}))
    quote = _contract_args(q)
    if quote:
        planned.append(("calc_multiyear_mcp_quote", {"edition": edition, **quote}))
    for _, args in planned:
        for name in args.keys() & _FIELD_LABELS.keys() & ov.keys():
            args[name] = ov[name]
    return planned
