"""Tri-state risk audit: threshold comparators, polarity/direction flips & qualifier omission."""

from __future__ import annotations

import re
from typing import Any

from citeflow.audit.numeric import _is_numeric_val, _nfkc

# Prioritized threshold operator patterns (longest / negated forms first to prevent substring shadowing)
_THRESHOLD_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r">=|≥|不低于|不少于|至少|最低|及以上|(?<=[\d元天年小时分钟秒%折份个步次万千])以上"), "GTE"),
    (
        re.compile(
            r"<=|≤|不超过|不高于|不多于|最多|至多|最高|上限|限额|及以下|以内|(?:分钟|小时|自然日|工作日|天|秒|日)内|(?<=[\d元天年小时分钟秒%折份个步次万千])以下"
        ),
        "LTE",
    ),
    (re.compile(r"(?<![<>=])>(?!=)|大于|高于|超过|多于"), "GT"),
    (re.compile(r"(?<![<>=])<(?!=)|小于|低于|少于|不足|未满|未达"), "LT"),
]

# Polarity markers (checked after stripping threshold phrases like 不低于/不超过)
_NEGATION_RE = re.compile(
    r"绝对禁止|严禁|禁止|不得|不允许|不支持|不享受|不享有|不参与|不适用|不提供|不含|不再受理|不可|不能|无法|无需|没有"
)
_AFFIRMATIVE_RE = re.compile(
    r"允许|支持|享受|享有|可享|参与|适用|提供|可以|须|必须|包含|赠送"
)
_POLARITY_ANTONYM_PAIRS: list[tuple[str, str]] = [
    ("不享受", "享受"),
    ("不享有", "享有"),
    ("不享受", "可享"),
    ("不支持", "支持"),
    ("不允许", "允许"),
    ("不参与", "参与"),
    ("不适用", "适用"),
    ("不提供", "提供"),
    ("不含", "包含"),
    ("不含税", "含税"),
    ("禁止", "允许"),
    ("严禁", "允许"),
    ("不得", "可以"),
    ("不能", "可以"),
    ("免费", "收费"),
]

# Semantic direction antonym pairs (catches "提前" vs "延期/延后/推迟", "税前" vs "税后")
_DIRECTION_ANTONYM_PAIRS: list[tuple[str, str]] = [
    ("提前", "延期"),
    ("提前", "延后"),
    ("提前", "推迟"),
    ("税前", "税后"),
    ("不含税", "含税"),
    ("全额退款", "不予退款"),
]

# Qualifier groups for condition_omitted detection when claim carries explicit statement/quote
_QUALIFIER_GROUPS: list[tuple[str, re.Pattern[str]]] = [
    ("restriction", re.compile(r"(?<!不)(?:仅限|仅针对|仅可|仅在|只限|限于)")),
    ("exception", re.compile(r"除非|除外|除了")),
    (
        "precondition",
        re.compile(
            r"前提|条件是|须满足|需满足|须提前|必须|须经|须关闭|经主管|经实体脱敏|书面立项|须附|需提前|需\s*rbac|须走",
            re.IGNORECASE,
        ),
    ),
]


def _extract_threshold_ops(text: str) -> set[str]:
    s = _nfkc(text)
    ops: set[str] = set()
    remaining = s
    for pat, op in _THRESHOLD_PATTERNS:
        if pat.search(remaining):
            ops.add(op)
            remaining = pat.sub(" ", remaining)
    return ops


def _extract_polarity(text: str) -> tuple[bool, bool]:
    """Return (has_negation, has_affirmative) after stripping threshold comparators like 不超过/不低于."""
    s = _nfkc(text)
    for pat, _op in _THRESHOLD_PATTERNS:
        s = pat.sub(" ", s)
    has_neg = bool(_NEGATION_RE.search(s))
    s_no_neg = _NEGATION_RE.sub(" ", s)
    has_aff = bool(_AFFIRMATIVE_RE.search(s_no_neg))
    return has_neg, has_aff


def _audit_risk_flags(
    claim: dict[str, Any],
    evidence_core: str,
    evidence_with_notes: str,
) -> tuple[list[dict[str, Any]], str]:
    """
    Evaluate tri-state risk flags on a value-grounded claim:
      - threshold_mismatch: opposite direction (>= vs <=) -> 'fail'; strictness (< vs <=) -> 'needs_review'
      - negation_mismatch: polarity or directional antonym flip between claim and evidence -> 'fail'
      - condition_omitted: explicit claim statement/quote drops qualifier (仅限/除非/除外/前提/...) -> 'needs_review'
    Returns (risk_flags, resulting_status) where resulting_status in {'pass', 'needs_review', 'fail'}.
    """
    flags: list[dict[str, Any]] = []
    status = "pass"

    pred = str(claim.get("predicate") or "").strip()
    val = claim.get("value")
    statement = str(claim.get("statement") or claim.get("quote") or claim.get("claim_text") or "").strip()
    is_num = _is_numeric_val(val)

    # 1) Threshold / comparator audit
    claim_op_text = " ".join(x for x in (statement, pred, str(val or "")) if x)
    claim_ops = _extract_threshold_ops(claim_op_text)
    ev_ops = _extract_threshold_ops(evidence_core)
    if claim_ops and ev_ops and not (claim_ops & ev_ops):
        claim_upper = bool(claim_ops & {"LT", "LTE"})
        claim_lower = bool(claim_ops & {"GT", "GTE"})
        ev_upper = bool(ev_ops & {"LT", "LTE"})
        ev_lower = bool(ev_ops & {"GT", "GTE"})
        opposite = (claim_upper and ev_lower and not claim_lower and not ev_upper) or (
            claim_lower and ev_upper and not claim_upper and not ev_lower
        )
        sev = "high" if opposite else "medium"
        flags.append({
            "code": "threshold_mismatch",
            "severity": sev,
            "claim_ops": sorted(claim_ops),
            "evidence_ops": sorted(ev_ops),
            "detail": (
                f"阈值方向冲突：声明比较关系 {sorted(claim_ops)} 与原文 {sorted(ev_ops)} 相反"
                if opposite
                else f"阈值边界严格度差异：声明比较关系 {sorted(claim_ops)} 与原文 {sorted(ev_ops)} 不一致"
            ),
        })
        if opposite:
            status = "fail"
        elif status == "pass":
            status = "needs_review"

    # 2) Negation / polarity & directional antonym flip audit
    if statement or not is_num:
        claim_pol_text = _nfkc(statement if statement else f"{pred} {val}")
        ev_pol_text = _nfkc(evidence_core)
        c_neg, c_aff = _extract_polarity(claim_pol_text)
        e_neg, e_aff = _extract_polarity(ev_pol_text)
        polarity_flip = (e_neg and not e_aff and c_aff and not c_neg) or (
            e_aff and not e_neg and c_neg and not c_aff
        )
        if not polarity_flip:
            c_no_neg = _NEGATION_RE.sub(" ", claim_pol_text)
            e_no_neg = _NEGATION_RE.sub(" ", ev_pol_text)
            for neg_tok, aff_tok in _POLARITY_ANTONYM_PAIRS:
                if (neg_tok in ev_pol_text and neg_tok not in claim_pol_text and aff_tok in c_no_neg) or (
                    neg_tok in claim_pol_text and neg_tok not in ev_pol_text and aff_tok in e_no_neg
                ):
                    polarity_flip = True
                    break
        if not polarity_flip:
            for left_tok, right_tok in _DIRECTION_ANTONYM_PAIRS:
                if (left_tok in ev_pol_text and left_tok not in claim_pol_text and right_tok in claim_pol_text) or (
                    right_tok in ev_pol_text and right_tok not in claim_pol_text and left_tok in claim_pol_text
                ):
                    polarity_flip = True
                    break
        if polarity_flip:
            flags.append({
                "code": "negation_mismatch",
                "severity": "high",
                "detail": "极性或语义方向反转冲突：声明表述与原文条款相反",
            })
            status = "fail"

    # 3) Qualifier / condition omission audit (ONLY when claim carries optional statement/quote text)
    if statement:
        omitted: list[str] = []
        for _q_group, q_re in _QUALIFIER_GROUPS:
            ev_match = q_re.search(_nfkc(evidence_with_notes))
            if ev_match and not q_re.search(_nfkc(statement)):
                omitted.append(ev_match.group(0))
        if omitted:
            flags.append({
                "code": "condition_omitted",
                "severity": "medium",
                "omitted_qualifiers": omitted,
                "detail": f"遗漏适用前提或限定词：{', '.join(omitted)}",
            })
            if status == "pass":
                status = "needs_review"

    return flags, status
