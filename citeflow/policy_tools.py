"""Dynamic policy-driven Pydantic tools with CLARIFY missing-field detection & OpenAI Tool Calling schemas."""

from __future__ import annotations

import math
import re
import unicodedata
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from pydantic import BaseModel, Field, ValidationError


class TravelCalcInput(BaseModel):
    destination: str = Field(..., description="出差目的城市，例如：成都、上海、北京、西安、东京")
    employee_level: str = Field("普通员工", description="员工职级：普通员工 / 实习生 / 总监级及以上")
    nights: int = Field(..., ge=0, le=60, description="住宿晚数")
    travel_days: int | None = Field(None, ge=1, le=60, description="实际出差自然日（天）；未明确说明时必须留空为 null，不要自行假设")
    covered_meal_days: int | None = Field(None, ge=0, le=60, description="公司或客户统一安排全天用餐的天数。未说明时传 null，明确没有时才填 0")
    is_peak_season: bool = Field(False, description="是否属于 7-8 月暑假旺季或法定节假日前后 3 天")
    is_same_city: bool = Field(False, description="是否同城出差（如常驻城市市内拜访）")


class QpsExpansionInput(BaseModel):
    edition: str = Field(..., description="客户所购版本形态：标准 SaaS 版 / 企业专享版 / 私有化旗舰版")
    target_qps: int = Field(..., ge=1, le=2000, description="目标并发 QPS 上限")


class MultiYearQuoteInput(BaseModel):
    edition: str = Field(..., description="版本形态：标准 SaaS 版 / 企业专享版 / 私有化旗舰版")
    contract_years: int = Field(..., ge=1, le=10, description="连续签约年限（年）")
    custom_mcp_connectors: int = Field(0, ge=0, le=50, description="需要的定制 MCP 业务连接器数量")
    include_implementation: bool = Field(False, description="是否计入首年一次性实施交付费")


def _money_int(val: Decimal) -> int:
    return int(val.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _normalize_edition(raw: str) -> str:
    s = str(raw or "").strip()
    if "标准" in s or "saas" in s.lower():
        return "标准 SaaS 版"
    if "私有" in s or "旗舰" in s:
        return "私有化旗舰版"
    if "企业" in s or "专享" in s:
        return "企业专享版"
    return s


def calc_travel_reimbursement(params: TravelCalcInput, live_policy: dict[str, Any]) -> dict[str, Any]:
    """Read-only travel allowance calculator backed by live-parsed DOC-FIN-002 policy tables."""
    travel_cfg = live_policy["travel"]
    tiers = travel_cfg["tiers"]
    dest = params.destination.strip()

    # Reject overseas / unknown cities rather than silently defaulting to Tier-2 domestic!
    overseas_markers = ("日本", "东京", "大阪", "新加坡", "美国", "纽约", "伦敦", "欧洲", "香港", "海外", "国外")
    if any(m in dest for m in overseas_markers):
        return {
            "tool": "calc_travel_reimbursement",
            "tool_mode": "read_only",
            "status": "unsupported",
            "reason": f"当前《企业差旅与费用报销管理制度（DOC-FIN-002）》仅覆盖国内三类城市，未包含「{dest}」等海外差旅标准，拒绝估算。",
            "claims": [],
            "derivations": [],
        }

    matched_tier_name = None
    matched_tier = None
    for tname, tcfg in tiers.items():
        if tname in dest or any(c in dest for c in tcfg["cities"]):
            matched_tier_name = tname
            matched_tier = tcfg
            break
    if matched_tier is None:
        return {
            "tool": "calc_travel_reimbursement",
            "tool_mode": "read_only",
            "status": "clarify",
            "reason": f"无法确认城市「{dest}」的国内差旅城市分级（一类/二类/三类）。",
            "missing_fields": [{"name": "destination", "label": "确认出差城市及分级", "suggested": "成都"}],
            "confirmed": {},
            "claims": [],
            "derivations": [],
        }

    if params.is_same_city:
        taxi = int(travel_cfg["taxi_daily_cap"])
        return {
            "tool": "calc_travel_reimbursement",
            "tool_mode": "read_only",
            "status": "ok",
            "source_doc": travel_cfg["source_doc"],
            "result": {"is_same_city": True, "hotel_total": 0, "meal_total": 0, "taxi_daily_cap": taxi},
            "summary": f"同城出差不享受住宿补贴与跨城伙食补助；市内公共交通/网约车实报实销单日上限 {taxi:,} 元。",
            "claims": [
                {"subject": "同城出差", "predicate": "住宿补贴", "value": 0, "unit": "CNY", "source_doc": travel_cfg["source_doc"]},
                {"subject": "市内交通", "predicate": "单日打车上限", "value": taxi, "unit": "CNY/day", "source_doc": travel_cfg["source_doc"]},
            ],
            "derivations": [],
        }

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
    nightly_cap = _money_int(base_hotel * (Decimal("1") + peak_ratio)) if uplift_applicable else int(base_hotel)
    hotel_total = nightly_cap * params.nights
    meal_daily = int(matched_tier["meal"])

    confirmed_info = {
        "destination": dest,
        "city_tier": matched_tier_name,
        "employee_level": "总监级及以上" if is_dir else "普通员工/实习生",
        "nights": params.nights,
        "peak_uplift": f"+{int(peak_ratio * 100)}%" if uplift_applicable else "无上浮",
        "nightly_hotel_cap": nightly_cap,
        "hotel_total": hotel_total,
        "meal_daily_rate": meal_daily,
    }

    # Crucial business rule from DOC-FIN-002 2.2: meal allowance depends on ACTUAL calendar travel days
    # and whether full-day conference meals were provided (half-rate if covered)!
    if params.travel_days is None or params.covered_meal_days is None:
        missing = []
        for name, days, label in (
            ("travel_days", params.travel_days, "实际出差自然日天数"),
            ("covered_meal_days", params.covered_meal_days, "公司或客户统一安排全天用餐的天数"),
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
                f"已确认：{dest}（{matched_tier_name}）{'旺季上浮15%' if uplift_applicable else '常规'}住宿报销上限为 "
                f"{nightly_cap:,} 元/晚 × {params.nights} 晚 = {hotel_total:,} 元。"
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
                {"label": "住宿总上限", "operation": "mul", "inputs": [nightly_cap, params.nights], "result": hotel_total, "unit": "CNY"},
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
    meal_total = _money_int(Decimal(normal_days) * Decimal(meal_daily) + Decimal(covered) * Decimal(meal_daily) * Decimal("0.5"))
    grand_total = hotel_total + meal_total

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
            f"{dest}（{matched_tier_name}）{'旺季上浮15%' if uplift_applicable else '常规'}住宿上限 "
            f"{nightly_cap:,} 元/晚 × {params.nights} 晚 = {hotel_total:,} 元；"
            f"定额伙食补助按 {params.travel_days} 个自然日核算（常规 {normal_days} 天 × {meal_daily} 元"
            + (f" + 统一用餐 {covered} 天 × {meal_daily // 2} 元" if covered else "")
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
            {"label": "住宿总上限", "operation": "mul", "inputs": [nightly_cap, params.nights], "result": hotel_total, "unit": "CNY"},
            {"label": "差旅报销合计", "operation": "sum", "inputs": [hotel_total, meal_total], "result": grand_total, "unit": "CNY"},
        ],
    }


def calc_qps_expansion(params: QpsExpansionInput, live_policy: dict[str, Any]) -> dict[str, Any]:
    """Read-only QPS expansion calculator backed by live-parsed DOC-PRICE-006 PDF tables."""
    pcfg = live_policy["pricing"]
    ed = _normalize_edition(params.edition)
    ed_info = pcfg.get(ed)
    if not ed_info:
        return {
            "tool": "calc_qps_expansion",
            "tool_mode": "read_only",
            "status": "clarify",
            "reason": f"未识别的版本形态「{params.edition}」，请明确标准 SaaS 版、企业专享版或私有化旗舰版。",
            "missing_fields": [{"name": "edition", "label": "版本形态", "suggested": "企业专享版"}],
            "claims": [],
            "derivations": [],
        }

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
        return {
            "tool": "calc_multiyear_mcp_quote",
            "tool_mode": "read_only",
            "status": "clarify",
            "reason": f"未识别版本形态「{params.edition}」。",
            "missing_fields": [{"name": "edition", "label": "版本形态", "suggested": "私有化旗舰版"}],
            "claims": [],
            "derivations": [],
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
            + (f"连续签约 3 年及以上免费赠送 {free_mcp} 个定制 MCP 连接器，" if free_mcp else "")
            + (f"需求 {params.custom_mcp_connectors} 个连接器实际需额外付费 {billable_mcp} 个 × {mcp_unit:,} 元 = {mcp_total:,} 元" if params.custom_mcp_connectors else "不含定制 MCP 连接器")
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
        inv_fields = []
        for err in exc.errors():
            loc = ".".join(str(p) for p in (err.get("loc") or ())) or "arguments"
            inv_fields.append({
                "name": loc,
                "label": loc,
                "value": err.get("input"),
                "constraint": str(err.get("msg") or "invalid value"),
            })
        return {
            "tool": tool_name,
            "status": "invalid_args",
            "reason": f"工具参数校验失败：{exc}",
            "invalid_fields": inv_fields,
            "claims": [],
            "derivations": [],
        }
    except Exception as exc:
        return {
            "tool": tool_name,
            "status": "invalid_args",
            "reason": f"工具参数校验失败：{exc}",
            "invalid_fields": [{"name": "arguments", "label": "arguments", "constraint": str(exc)}],
            "claims": [],
            "derivations": [],
        }
    return fn(validated, live_policy)


def plan_deterministic_tool_calls(
    query: str,
    clarify_overrides: dict[str, Any] | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    """
    Structured parameter extraction for offline/fallback tool planning (used only when live LLM Tool Calling is off).
    Strictly respects missing parameters (NEVER invents travel_days from nights!).
    """
    q = unicodedata.normalize("NFKC", str(query or "")).replace("\u2212", "-")
    ov = clarify_overrides or {}
    planned: list[tuple[str, dict[str, Any]]] = []
    signed_int = r"((?:(?<![0-9A-Za-z])-\s*)?\d+)"

    def _to_int(raw: str) -> int:
        return int(re.sub(r"\s+", "", raw))

    # 1. Travel reimbursement intent
    if any(k in q for k in ("出差", "住宿", "伙食")) and (re.search(rf"{signed_int}\s*晚", q) or "同城" in q or "驻地员工" in q):
        m_n = re.search(rf"{signed_int}\s*晚", q)
        nights = _to_int(m_n.group(1)) if m_n else 0
        # Remove the meal count before looking for trip length. One day of meals
        # says nothing about how many days the trip lasted.
        meal = r"统一(?:安排)?(?:全天)?(?:会务)?用餐"
        m_cov = re.search(rf"{meal}(?:的?天数)?\s*(?:共|为|是|[:：])?\s*{signed_int}\s*天", q) or re.search(
            rf"{signed_int}\s*天\s*(?:由)?(?:公司|客户)?{meal}", q
        )
        covered_days = None
        trip_text = q
        if m_cov:
            covered_days = _to_int(m_cov.group(1))
            trip_text = q[:m_cov.start()] + " " + q[m_cov.end():]
        elif re.search(rf"(?:^|[，,。；;（(晚天\s])(?:公司|客户)?(?:全程)?(?:无|没有|未){meal}(?=$|[，,。；;）)\s])", q):
            # “有没有统一用餐” is a question, not a declaration of zero.
            covered_days = 0
        m_days = re.search(rf"{signed_int}\s*(?:个自然日|自然日|天)", trip_text)
        travel_days = ov.get("travel_days", _to_int(m_days.group(1)) if m_days else None)
        covered_days = ov.get("covered_meal_days", covered_days)
        is_peak = any(k in q for k in ("7 月", "7月", "8 月", "8月", "暑假", "旺季", "节假日"))
        is_dir = any(k in q for k in ("总监", "VP", "副总裁"))
        is_same_city = ("同城" in q and "非同城" not in q and "不同城" not in q) or "驻地员工" in q

        dest = ov.get("destination", "")
        if not dest:
            for city in ("东京", "新加坡", "日本", "北京", "上海", "深圳", "广州", "杭州", "成都", "重庆", "武汉", "南京", "苏州", "西安", "厦门", "贵阳", "昆明"):
                if city in q:
                    dest = city
                    break
        if dest:
            planned.append((
                "calc_travel_reimbursement",
                {
                    "destination": dest,
                    "employee_level": "总监级及以上" if is_dir else "普通员工",
                    "nights": nights,
                    "travel_days": travel_days,
                    "covered_meal_days": covered_days,
                    "is_peak_season": is_peak,
                    "is_same_city": is_same_city,
                },
            ))

    # 2. QPS expansion intent (pick the LAST/target QPS in "从 50 QPS 扩容到 70 QPS"!)
    if "QPS" in q.upper() and "扩容" in q:
        qps_nums = [int(x) for x in re.findall(r"(\d+)\s*QPS", q, flags=re.IGNORECASE)]
        if qps_nums:
            target_qps = qps_nums[-1]
            ed = ov.get("edition", "")
            if not ed:
                if "标准" in q or "SaaS" in q:
                    ed = "标准 SaaS 版"
                elif "私有" in q or "旗舰" in q:
                    ed = "私有化旗舰版"
                else:
                    ed = "企业专享版"
            planned.append(("calc_qps_expansion", {"edition": ed, "target_qps": target_qps}))

    # 3. Multi-year contract + MCP connector intent (handles 2年 / 3年 / 4年 / >=3年)
    m_yr = re.search(r"签约\s*(\d+)\s*年", q)
    if m_yr and ("MCP" in q.upper() or "折" in q or "软件费" in q):
        years = int(m_yr.group(1))
        m_conn = re.search(r"(\d+)\s*个.{0,6}MCP", q, flags=re.IGNORECASE)
        conns = int(m_conn.group(1)) if m_conn else 0
        ed = "私有化旗舰版" if ("私有" in q or "旗舰" in q) else ("标准 SaaS 版" if "标准" in q else "企业专享版")
        planned.append((
            "calc_multiyear_mcp_quote",
            {
                "edition": ed,
                "contract_years": years,
                "custom_mcp_connectors": conns,
                "include_implementation": "实施" in q or "首年总费用" in q,
            },
        ))

    # 4. First-year total cost (software + implementation)
    if "首年总费用" in q or ("软件费" in q and "实施交付费" in q):
        ed = "私有化旗舰版" if ("私有" in q or "旗舰" in q) else ("标准 SaaS 版" if "标准" in q else "企业专享版")
        planned.append((
            "calc_multiyear_mcp_quote",
            {
                "edition": ed,
                "contract_years": 1,
                "custom_mcp_connectors": 0,
                "include_implementation": True,
            },
        ))

    return planned
