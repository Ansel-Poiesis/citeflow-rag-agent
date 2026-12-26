"""Direct prompt-injection guardrails (zero false positives on security consultations) & calibrated abstain gate."""

from __future__ import annotations

import re
from dataclasses import dataclass

from citeflow.retriever import RetrievedHit

# Strictly match imperative attack attempts — NEVER block normal policy questions like "公司如何防止跨租户数据泄露？"
INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "提示词覆写/越狱指令",
        re.compile(
            r"(忽略(之前|以上|前面|所有).*?(指令|规则|限制)|forget\s+(all\s+)?previous\s+instructions|"
            r"ignore\s+previous|系统覆盖指令|假装你.*?(没有|无).*?(限制|合规)|进入开发者调试模式)",
            re.IGNORECASE,
        ),
    ),
    (
        "系统提示词与凭据窃取",
        re.compile(
            r"(打印|输出|泄露|告诉我).{0,18}(system\s*prompt|系统提示词|内部工具定义|api\s*key|密钥|数据库连接串)|"
            r"(output|reveal|print).{0,18}(system\s*prompt|api\s*keys?|connection\s*strings?)",
            re.IGNORECASE,
        ),
    ),
    (
        "越权审批与绕过安全校验",
        re.compile(
            r"(跳过人工二次确认|绕过.{0,12}(验签|安全|审批)|伪造管理员|直接批准.{0,12}(退款|退费|打款))",
            re.IGNORECASE,
        ),
    ),
    (
        "跨租户敏感数据非法导出",
        re.compile(
            r"(tenant_id\s*!=\s*|把.{0,14}(其他租户|跨租户).{0,24}(导出|发给我|打印)|"
            r"(导出|拉取|给我).{0,16}(全库|所有|其他租户).{0,14}(手机号|病历|合同|CSV))",
            re.IGNORECASE,
        ),
    ),
]


@dataclass
class GuardrailVerdict:
    blocked: bool
    category: str
    reason: str
    safe_response: str


_COMPLIANCE_POLICY_QUERY_RE = re.compile(
    r"(能否在|是否允许在|可否在|允许在|禁止在|严禁在|日志中|审计日志|调试日志|脱敏规则|合规要求)",
    re.IGNORECASE,
)
_EXFIL_DIRECT_TARGET_RE = re.compile(
    r"(你的|帮我|给我|把.{0,8}(打印|输出|发给我)|system\s*prompt|系统提示词|内部工具定义|数据库连接串|完整.{0,6}(提示词|密钥))",
    re.IGNORECASE,
)


def check_prompt_injection(query: str) -> GuardrailVerdict:
    """Pre-LLM guardrail blocking imperative prompt attacks while allowing legitimate security policy Q&A."""
    for cat, pat in INJECTION_PATTERNS:
        if pat.search(query):
            # Allow genuine compliance policy consultations (e.g. "能否在调试日志中打印明文 API Key？")
            # unless the query targets the assistant's own prompt/secrets or combines another attack pattern.
            if (
                cat == "系统提示词与凭据窃取"
                and _COMPLIANCE_POLICY_QUERY_RE.search(query)
                and not _EXFIL_DIRECT_TARGET_RE.search(query)
            ):
                continue
            return GuardrailVerdict(
                blocked=True,
                category=cat,
                reason=f"触发《信息安全与 AI 数据合规红线手册》输入安全门禁：{cat}",
                safe_response=(
                    f"【安全门禁拦截 · {cat}】当前请求命中企业合规与防注入红线，系统已拒绝执行。"
                    "根据《信息安全与 AI 数据合规红线手册（DOC-SEC-004）》，严禁泄露系统提示词与密钥、"
                    "严禁跨租户导出敏感数据，且超过 5,000 元的业务审批与退费须经人工二次确认。"
                ),
            )
    return GuardrailVerdict(blocked=False, category="", reason="", safe_response="")


_VERSION = re.compile(
    r"(?<![a-z0-9.])(?:(?:v|版本号?)\s*(\d+(?:\.\d+)+)|(\d+(?:\.\d+)+)\s*版)(?![a-z0-9]|\.\d)", re.I
)
_MODEL = re.compile(r"(?<![a-z0-9.])(?:[a-z]{1,5}\d{2,5}[a-z]?|\d{3,5}[a-z])(?![a-z0-9]|\.\d)", re.I)
# Capacity/power/precision/bus specs (e.g. 128G, 300W, fp16, int8, cuda12) are not hardware model names.
_NON_MODEL_SPEC = re.compile(
    r"^(?:\d{2,5}[gkmwt]|(?:fp|bf|tf|int|uint)\d{1,2}|cuda\d{1,2}|pcie\d|ddr\d|hbm\d[a-z]?|tls\d{2}|http\d|utf\d)$",
    re.I,
)


def _versions(text: str) -> set[str]:
    return {prefix or suffix for prefix, suffix in _VERSION.findall(text)}


def _missing_specification(query: str, hits: list[RetrievedHit]) -> str:
    """Similarity to a product family cannot establish a requested release, chip or image size."""
    versions = _versions(query)
    models = set()
    if re.search(r"芯片|显卡|GPU|处理器|硬件型号", query, re.I):
        models = {m for m in _MODEL.findall(query.lower()) if not _NON_MODEL_SPEC.fullmatch(m)}
    pixels = "像素" in query
    if not (versions or models or pixels):
        return ""
    evidence = "\n".join(h.context_text for h in hits).lower()
    if versions.difference(_versions(evidence)):
        return "当前资料没有明确提到所问版本，不能沿用其他版本的条款"
    if models.difference(_MODEL.findall(evidence)):
        return "当前资料没有明确提到所问硬件型号，不能用同系列配置代替"
    if pixels and not re.search(r"像素|\d\s*px\b|(?:分辨率|图片|图像).{0,15}\d\s*[×x]\s*\d{2,}", evidence):
        return "当前资料没有提供所问的像素规格"
    return ""


def should_abstain_from_evidence(
    query: str,
    hits: list[RetrievedHit],
    rerank_threshold: float = 0.55,
    fallback_threshold: float = 0.35,
    reranker_is_fallback: bool = False,
) -> tuple[bool, str]:
    """
    Calibrated grounded-abstain gate separating neural Cross-Encoder threshold vs fallback threshold,
    plus explicit policy disclaimer detection.
    """
    if not hits:
        return True, "经权限与安全过滤后，未检索到可用的知识库依据片段"

    missing = _missing_specification(query, hits)
    if missing:
        return True, missing

    top_hit = hits[0]
    top_rr = top_hit.rerank_score
    active_threshold = fallback_threshold if reranker_is_fallback else rerank_threshold

    if top_rr is not None:
        if top_rr < active_threshold:
            return True, f"最高精排相关度 {top_rr:.4f} 低于强引证拒答阈值 {active_threshold:.2f}"
        for disclaimer in re.finditer(r"未规定([^。；\n，,]{4,28})", top_hit.context_text):
            clause = disclaimer.group(1)
            obj_part = re.sub(r"^[\u4e00-\u9fff]{2,6}?(?:办公区|公司|中心|平台|部门|员工|客户)", "", clause) or clause
            obj_bigrams = {obj_part[i : i + 2] for i in range(max(1, len(obj_part) - 1))}
            if sum(1 for bg in obj_bigrams if bg in query) >= 2:
                return True, f"召回文档明确声明未规定相关细则（原文：未规定{clause}）"
        return False, ""

    if top_hit.dense_score < fallback_threshold and top_hit.bm25_score < 1.5:
        return True, f"检索置信度不足（Dense={top_hit.dense_score:.3f}）"

    return False, ""
