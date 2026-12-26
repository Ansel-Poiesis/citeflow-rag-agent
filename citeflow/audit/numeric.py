"""Numeric, currency, discount & unit normalization and strict boundary matching."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation
from typing import Any

# Currency/unit-wrapped numeric claim parser (handles "¥12000", "80,000 元/年", "−12 度", "8.5 折", "99.9%")
_CURRENCY_PREFIX_RE = r"(?:(?:¥|￥|\$|€|£|rmb|cny|usd)\s*)?"
_UNIT_SUFFIX_RE = (
    r"(?:"
    r"%|折|"
    r"元\s*/\s*(?:年|次|晚|人天|天|包|月)|"
    r"人民币|元|"
    r"qps|rpm|tokens?|ms|gb|mb|tb|kb|"
    r"个自然日|个工作日|自然日|工作日|小时|分钟|秒|天|年|月|周|"
    r"份|路|步|个|次|°c|℃|度"
    r")"
)
_NUMERIC_CLAIM_RE = re.compile(
    rf"^{_CURRENCY_PREFIX_RE}"
    rf"(-?(?:\d{{1,3}}(?:,\d{{3}})+|\d+)(?:\.\d+)?)"
    rf"(?:\s*({_UNIT_SUFFIX_RE}))?$",
    re.IGNORECASE,
)

# Full numeric token regex (strict boundaries: never matches inside a larger number or decimal)
_NUM_TOKEN_RE = re.compile(
    r"(?<![0-9])(?<!\d\.)(?<!\d,)"
    r"((?:(?<![0-9A-Za-z])-)?\d+(?:,\d{3})*(?:\.\d+)?)"
    r"(?:\s*(%|折))?"
    r"(?![0-9]|\.\d|,\d)"
)


def _nfkc(s: Any) -> str:
    """NFKC-normalize text and convert Unicode mathematical minus (U+2212) to ASCII '-'."""
    return unicodedata.normalize("NFKC", str(s or "")).replace("\u2212", "-")


def _norm_text(s: Any) -> str:
    return re.sub(r"[\s`*_#>|【】\[\]()（）,，:：;；]+", "", _nfkc(s)).lower()


def _decimal_to_plain_str(d: Decimal) -> str:
    """Render Decimal cleanly without scientific notation (e.g., Decimal('90') -> '90', not '9E+1')."""
    if d == d.to_integral_value():
        return str(int(d))
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s


def _infer_unit_from_suffix(suffix: str) -> str:
    """Map an embedded unit suffix inside a numeric claim string to canonical unit tag."""
    sf = re.sub(r"\s+", "", _nfkc(suffix).lower())
    mapping = {
        "元/年": "CNY/year",
        "元/次": "CNY/once",
        "元/晚": "CNY/night",
        "元/天": "CNY/day",
        "元/人天": "CNY/day",
        "元/包": "CNY/pack",
        "元": "CNY",
        "人民币": "CNY",
        "qps": "QPS",
        "rpm": "RPM",
        "天": "days",
        "自然日": "days",
        "个自然日": "days",
        "工作日": "days",
        "个工作日": "days",
        "小时": "hours",
        "分钟": "minutes",
        "秒": "seconds",
        "%": "percent",
        "折": "percent",
        "gb": "GB",
        "mb": "MB",
        "tb": "TB",
        "tokens": "tokens",
        "token": "tokens",
    }
    return mapping.get(sf, "")


def _parse_numeric_claim_full(val: Any) -> tuple[Decimal, str, str] | None:
    """
    Parse a numeric/currency/unit-formatted claim into (Decimal, kind, inferred_unit).
    Handles ints, floats, '120,000', '80,000 元/年', '¥12000', '−12 度', '8.5 折', '99.9%'.
    """
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        try:
            return Decimal(str(val)), "number", ""
        except InvalidOperation:
            return None
    s = _nfkc(val).strip()
    if not s:
        return None
    m = _NUMERIC_CLAIM_RE.match(s)
    if not m:
        return None
    num_raw = m.group(1).replace(",", "")
    suffix = (m.group(2) or "").strip()
    try:
        dec = Decimal(num_raw)
    except InvalidOperation:
        return None
    if suffix == "折":
        return dec, "fold", "percent"
    if suffix == "%":
        return dec, "percent", "percent"
    inferred_unit = _infer_unit_from_suffix(suffix)
    if not inferred_unit and re.match(r"^(?:¥|￥|rmb|cny)", s, re.IGNORECASE):
        inferred_unit = "CNY"
    return dec, "number", inferred_unit


def _parse_numeric_claim(val: Any) -> tuple[Decimal, str] | None:
    """Parse a numeric/percent/discount claim into (Decimal, kind) where kind in {'number', 'percent', 'fold'}."""
    res = _parse_numeric_claim_full(val)
    if res is None:
        return None
    return res[0], res[1]


def _is_numeric_val(val: Any) -> bool:
    return _parse_numeric_claim_full(val) is not None


def _format_num_variants(val: Any) -> list[str]:
    """Return canonical numeric/discount/text variants for display & derived value tracking."""
    raw_s = _nfkc(val).strip()
    if not raw_s:
        return []
    out: list[str] = []
    parsed = _parse_numeric_claim(val)
    if parsed is not None:
        d, kind = parsed
        plain = _decimal_to_plain_str(d)
        if kind == "number":
            if d == d.to_integral_value():
                iv = int(d)
                out.extend([str(iv), f"{iv:,}"])
            else:
                out.append(plain)
                if Decimal("0") < d < Decimal("1"):
                    fold = _decimal_to_plain_str(d * Decimal("10"))
                    pct = _decimal_to_plain_str(d * Decimal("100"))
                    out.extend([f"{fold}折", f"{pct}%"])
        elif kind == "fold":
            out.append(f"{plain}折")
            out.append(_decimal_to_plain_str(d / Decimal("10")))
        elif kind == "percent":
            out.append(f"{plain}%")
            out.append(plain)
    out.append(raw_s)
    out.append(_norm_text(raw_s))
    return list(dict.fromkeys(x for x in out if x))


def _extract_numeric_tokens(text: str) -> list[tuple[Decimal, str, str]]:
    """
    Extract full numeric tokens from text with strict token boundaries.
    Returns list of (Decimal_value, kind, plain_abs_str).
    Strips Markdown emphasis (*, `, _) first so **120,000** and **8.5** 折 parse cleanly
    without merging separated numbers.
    """
    cleaned = re.sub(r"[*`_]+", "", _nfkc(text))
    tokens: list[tuple[Decimal, str, str]] = []
    for m in _NUM_TOKEN_RE.finditer(cleaned):
        raw_num = m.group(1).replace(",", "")
        suffix = m.group(2) or ""
        try:
            dec = Decimal(raw_num)
        except InvalidOperation:
            continue
        kind = "percent" if suffix == "%" else ("fold" if suffix == "折" else "number")
        tokens.append((dec, kind, _decimal_to_plain_str(abs(dec))))
    return tokens


def _numeric_tokens_equal(
    claim_dec: Decimal,
    claim_kind: str,
    tok_dec: Decimal,
    tok_kind: str,
    unit: str = "",
) -> bool:
    """
    Exact Decimal equality across number / percent / Chinese discount (折) representations.
    STRICT: percent/fold claims ONLY convert against decimal fractions strictly in (0, 1)
    so integer counts like '2 年' NEVER falsely match '200%' or '20折'.
    """
    u = unit.strip().lower()
    if claim_kind == tok_kind:
        return claim_dec == tok_dec
    if claim_kind == "number" and tok_kind == "percent":
        if claim_dec == tok_dec:
            return True
        if Decimal("0") < claim_dec < Decimal("1") and claim_dec * Decimal("100") == tok_dec:
            return True
        return False
    if claim_kind == "number" and tok_kind == "fold":
        if Decimal("0") < claim_dec < Decimal("1") and claim_dec * Decimal("10") == tok_dec:
            return True
        if u == "percent" and Decimal("0") < claim_dec < Decimal("100") and claim_dec == tok_dec * Decimal("10"):
            return True
        return False
    if claim_kind == "percent" and tok_kind == "number":
        return Decimal("0") < tok_dec < Decimal("1") and claim_dec == tok_dec * Decimal("100")
    if claim_kind == "percent" and tok_kind == "fold":
        return claim_dec == tok_dec * Decimal("10")
    if claim_kind == "fold" and tok_kind == "number":
        return Decimal("0") < tok_dec < Decimal("1") and claim_dec == tok_dec * Decimal("10")
    if claim_kind == "fold" and tok_kind == "percent":
        return claim_dec * Decimal("10") == tok_dec
    return False


def _match_numeric_in_text(val: Any, text: str, unit: str = "") -> str:
    """
    Strictly match a numeric claim against full numeric tokens in text.
    Returns:
      - 'exact' if an exact Decimal (or valid discount/percent equivalent) token matches
      - 'boundary_mismatch' if the claimed number is only a substring of a larger numeric token
      - 'none' otherwise
    """
    parsed = _parse_numeric_claim(val)
    if parsed is None:
        return "none"
    c_dec, c_kind = parsed
    tokens = _extract_numeric_tokens(text)
    if not tokens:
        return "none"

    for t_dec, t_kind, _t_plain in tokens:
        if _numeric_tokens_equal(c_dec, c_kind, t_dec, t_kind, unit=unit):
            return "exact"

    c_plain = _decimal_to_plain_str(abs(c_dec))
    for _t_dec, _t_kind, t_plain in tokens:
        if c_plain != t_plain:
            if (len(c_plain) >= 2 and c_plain in t_plain) or (
                c_plain != "0" and t_plain.startswith(c_plain)
            ):
                return "boundary_mismatch"
    return "none"


def _verify_embedded_numbers_in_prose(claim_text: str, evidence_text: str, unit: str = "") -> str:
    """
    Ensure every numeric token embedded in a non-numeric prose claim passes exact numeric
    token boundary matching against evidence_text (prevents prose substring bypass).
    Returns 'ok', 'boundary_mismatch', or 'ungrounded'.
    """
    c_tokens = _extract_numeric_tokens(claim_text)
    if not c_tokens:
        return "ok"
    ev_tokens = _extract_numeric_tokens(evidence_text)
    for c_dec, c_kind, c_plain in c_tokens:
        matched = any(
            _numeric_tokens_equal(c_dec, c_kind, t_dec, t_kind, unit=unit)
            for t_dec, t_kind, _ in ev_tokens
        )
        if matched:
            continue
        is_boundary = any(
            c_plain != t_plain
            and ((len(c_plain) >= 2 and c_plain in t_plain) or (c_plain != "0" and t_plain.startswith(c_plain)))
            for _td, _tk, t_plain in ev_tokens
        )
        return "boundary_mismatch" if is_boundary else "ungrounded"
    return "ok"


def _match_value_in_cell(val: Any, cell: str, unit: str = "") -> str:
    """
    Match claim value against a single cell/line.
    Returns 'exact', 'zero_clause', 'boundary_mismatch', or 'none'.
    """
    parsed_full = _parse_numeric_claim_full(val)
    if parsed_full is not None:
        c_dec, _c_kind, inferred_u = parsed_full
        eff_unit = unit or inferred_u
        num_res = _match_numeric_in_text(val, cell, unit=eff_unit)
        if num_res != "none":
            return num_res
        # A literal 0% must have matched a whole number above. Neither the suffix
        # of 30% nor a partial fee reduction ("减免 500 元") is a zero charge.
        if c_dec == 0 and (not eff_unit or eff_unit.lower().startswith("cny")):
            if re.fullmatch(r"免(?:收)?(?:(?:实施(?:交付)?|交付|服务|安装|配送)?费)?|不享受(?:住宿补贴|伙食补助)", _norm_text(cell)):
                return "zero_clause"
        return "none"

    val_str = str(val or "")
    num_check = _verify_embedded_numbers_in_prose(val_str, cell, unit=unit)
    if num_check == "boundary_mismatch":
        return "boundary_mismatch"
    if num_check == "ungrounded":
        return "none"

    v_norm = _norm_text(val)
    c_norm = _norm_text(cell)
    if v_norm and v_norm in c_norm:
        return "exact"
    return "none"


def _units_conflict(explicit_unit: str, embedded_unit: str) -> bool:
    """Return True if an explicit claim unit contradicts an embedded unit inside claim['value']."""
    u1 = _nfkc(explicit_unit).strip().lower()
    u2 = _nfkc(embedded_unit).strip().lower()
    if not u1 or not u2 or u1 == u2:
        return False

    explicit_billing = {"cny/year", "cny/once", "cny/night", "cny/day", "cny/pack"}
    if u1 in explicit_billing and u2 in explicit_billing:
        return u1 != u2

    # Generic 'cny' is compatible with specific 'cny/*' refinements (e.g. '¥120,000' + 'CNY/year')
    if (u1 == "cny" and u2 in explicit_billing) or (u2 == "cny" and u1 in explicit_billing):
        return False

    def _family(u: str) -> str:
        if u == "cny" or u.startswith("cny/"):
            return "currency"
        if u in ("qps", "rpm"):
            return u
        if u in ("days", "hours", "minutes", "seconds"):
            return u
        if u in ("gb", "mb", "tb"):
            return u
        return u

    return _family(u1) != _family(u2)


def _verify_unit_compatibility(unit: str, context_text: str) -> bool:
    """
    Strictly verify claim unit against a scoped cell+header (or single evidence line).
    Rejects explicit conflicting billing/time units (e.g., 元/次 vs CNY/year, 元/年 vs CNY/once).
    """
    u = _nfkc(unit).strip().lower()
    if not u:
        return True
    low = re.sub(r"\s*/\s*", "/", _nfkc(context_text).lower())

    explicit_groups: dict[str, tuple[str, ...]] = {
        "cny/year": ("元/年", "/年", "每年"),
        "cny/once": ("元/次", "/次", "一次性", "每个接口"),
        "cny/night": ("元/晚", "/晚"),
        "cny/day": ("元/天", "元/人天", "/天", "/人天", "每日"),
        "cny/pack": ("元/包", "/包"),
    }
    if u in explicit_groups:
        own_explicit = explicit_groups[u]
        has_own_explicit = any(tok in low for tok in own_explicit)
        if not has_own_explicit:
            for other_u, other_toks in explicit_groups.items():
                if other_u != u and any(tok in low for tok in other_toks):
                    return False

    checks: dict[str, tuple[str, ...]] = {
        "cny/year": ("元/年", "/年", "每年", "年费", "年度"),
        "cny/once": ("元/次", "/次", "一次性", "每个接口", "实施交付费", "交付费", "免实施费"),
        "cny/night": ("元/晚", "/晚", "住宿", "晚"),
        "cny/day": ("元/天", "元/人天", "/天", "/人天", "每日", "单日", "伙食", "人天"),
        "cny/pack": ("元/包", "/包"),
        "cny": ("元", "人民币", "住宿", "补助", "费"),
        "qps": ("qps",),
        "rpm": ("rpm",),
        "days": ("天", "自然日", "工作日"),
        "hours": ("小时",),
        "minutes": ("分钟",),
        "seconds": ("秒",),
        "percent": ("%", "折"),
        "tokens": ("tokens", "token"),
        "gb": ("gb",),
        "mb": ("mb",),
        "tb": ("tb",),
    }
    expected_tokens = checks.get(u)
    if not expected_tokens:
        return True
    return any(tok in low for tok in expected_tokens)
