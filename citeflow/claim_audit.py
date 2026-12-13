"""Claim-Level Evidence Auditing v2: Row/Column table matrix binding, mutually exclusive entity check & derivation verification."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from citeflow.retriever import RetrievedHit

# Mutually exclusive enterprise entity cohorts: mixing up entities within a cohort MUST trigger subject_mismatch
EXCLUSIVE_COHORTS: list[list[str]] = [
    ["标准saas版", "企业专享版", "私有化旗舰版"],
    ["一类城市", "二类城市", "三类城市"],
    ["轻量单卡版", "标准双卡版", "高可用集群版"],
    ["l1", "l2", "l3", "l4"],
    ["p0", "p1", "p2", "p3", "p4"],
]


def _norm_text(s: str) -> str:
    return re.sub(r"[\s`*_#>|【】\[\]()（）,，]+", "", str(s or "")).lower()


def _format_num_variants(val: Any) -> list[str]:
    """Return canonical numeric/discount/text variants for grounded matching."""
    raw_s = str(val or "").strip()
    if not raw_s:
        return []
    out: list[str] = []
    try:
        cleaned = raw_s.replace(",", "").replace("%", "")
        d = Decimal(cleaned)
        if d == d.to_integral_value():
            iv = int(d)
            out.extend([str(iv), f"{iv:,}"])
        else:
            out.append(str(d.normalize()))
            # Support discount equivalence: 0.85 <-> 8.5折, 0.9 <-> 9折
            if Decimal("0") < d < Decimal("1"):
                fold = (d * Decimal("10")).normalize()
                pct = (d * Decimal("100")).normalize()
                out.extend([f"{fold}折", f"{pct}%"])
    except Exception:
        pass
    out.append(raw_s)
    out.append(_norm_text(raw_s))
    return list(dict.fromkeys(x for x in out if x))


def _is_numeric_val(val: Any) -> bool:
    if isinstance(val, (int, float)):
        return True
    s = str(val or "").strip().replace(",", "").replace("%", "")
    return bool(re.match(r"^-?\d+(?:\.\d+)?$", s))


def _extract_cohort_entity(text: str) -> tuple[int, str] | None:
    nt = _norm_text(text)
    for c_idx, cohort in enumerate(EXCLUSIVE_COHORTS):
        for ent in cohort:
            if ent in nt:
                return c_idx, ent
    return None


def _parse_markdown_tables(text: str) -> list[tuple[list[str], list[list[str]]]]:
    """Extract (headers, data_rows) matrices from Markdown tables inside a chunk."""
    lines = [ln.strip() for ln in text.splitlines()]
    tables: list[tuple[list[str], list[list[str]]]] = []
    i = 0
    while i < len(lines) - 2:
        if lines[i].startswith("|") and re.match(r"^\|[\s:| -]+\|$", lines[i + 1]):
            headers = [c.strip() for c in lines[i].strip("|").split("|")]
            rows: list[list[str]] = []
            j = i + 2
            while j < len(lines) and lines[j].startswith("|"):
                rows.append([c.strip() for c in lines[j].strip("|").split("|")])
                j += 1
            if headers and rows:
                tables.append((headers, rows))
            i = j
        else:
            i += 1
    return tables


def audit_citations_strict(
    citations: list[dict[str, Any]],
    hits: list[RetrievedHit],
) -> dict[str, Any]:
    """
    Strictly separate:
      - quote_match_rate: whether the quote appears verbatim in ANY authorized retrieved evidence
      - attribution_accuracy: whether the model's ORIGINAL chunk_id actually contains that quote (never masked!)
    """
    if not citations:
        return {
            "entries": [],
            "quote_match_rate": 0.0,
            "attribution_accuracy": 0.0,
            "has_verified_citation": False,
        }

    hit_by_id = {h.chunk.chunk_id: h for h in hits}
    entries: list[dict[str, Any]] = []
    quote_ok = 0
    attr_ok = 0

    for c in citations:
        if not isinstance(c, dict):
            continue
        orig_id = str(c.get("chunk_id") or "").strip()
        quote = str(c.get("quote") or "").strip()
        norm_q = _norm_text(quote)

        orig_hit = hit_by_id.get(orig_id)
        in_orig = False
        if orig_hit and len(norm_q) >= 4:
            in_orig = norm_q in _norm_text(orig_hit.context_text + "\n" + orig_hit.chunk.content)

        resolved_id = orig_id if in_orig else ""
        resolved_hit = orig_hit if in_orig else None
        in_any = in_orig

        if not in_orig and len(norm_q) >= 4:
            for h in hits:
                if norm_q in _norm_text(h.context_text + "\n" + h.chunk.content):
                    in_any = True
                    resolved_id = h.chunk.chunk_id
                    resolved_hit = h
                    break

        if in_any:
            quote_ok += 1
        if in_orig:
            attr_ok += 1

        entries.append({
            "original_chunk_id": orig_id,
            "resolved_chunk_id": resolved_id,
            "doc_name": resolved_hit.chunk.doc_name if resolved_hit else str(c.get("doc_name") or ""),
            "location_label": resolved_hit.chunk.to_citation_meta()["location_label"] if resolved_hit else "",
            "quote": quote,
            "quote_found": in_any,
            "attribution_correct": in_orig,
            "verified": in_orig,
        })

    total = max(1, len(entries))
    return {
        "entries": entries,
        "quote_match_rate": round(quote_ok / total, 4),
        "attribution_accuracy": round(attr_ok / total, 4),
        "has_verified_citation": attr_ok > 0,
    }


def _verify_unit_compatibility(unit: str, context_text: str) -> bool:
    u = str(unit or "").strip().lower()
    if not u:
        return True
    low = context_text.lower()
    checks = {
        "cny/year": ("元/年", "每年", "年"),
        "cny/once": ("元/次", "一次性", "每个接口", "交付费"),
        "cny/night": ("元/晚", "住宿", "晚"),
        "cny/day": ("元/天", "每日", "单日", "伙食"),
        "cny": ("元", "人民币", "住宿", "补助", "费"),
        "qps": ("qps",),
        "rpm": ("rpm",),
        "days": ("天", "自然日", "工作日"),
        "hours": ("小时",),
        "seconds": ("秒",),
        "percent": ("%", "折"),
    }
    expected_tokens = checks.get(u)
    if not expected_tokens:
        return True
    return any(tok in low for tok in expected_tokens)


def _match_in_tables(
    subj: str,
    val_variants: list[str],
    unit: str,
    tables: list[tuple[list[str], list[list[str]]]],
) -> tuple[str, str]:
    """
    Matrix-aware table grounding check:
      - Column-oriented tables (e.g., headers=['能力维度', '标准 SaaS 版', '企业专享版', '私有化旗舰版']):
        bind subject to column index and verify value sits strictly in THAT column!
      - Row-oriented tables (e.g., row[0]='企业专享版', row[1]='120,000 元/年'):
        bind subject to row[0] and verify value sits strictly in THAT row!
    Returns (status, detail) where status in {'pass', 'subject_mismatch', 'unit_mismatch', 'none'}.
    """
    subj_norm = _norm_text(subj)
    subj_cohort = _extract_cohort_entity(subj)
    mismatch_detail = ""
    unit_mismatch = False

    for headers, rows in tables:
        header_line = " | ".join(headers)
        header_norms = [_norm_text(h) for h in headers]

        # 1) Check column-oriented match (subject matches a column header)
        matched_col_indices = [
            c_idx for c_idx, hn in enumerate(header_norms)
            if hn and (hn in subj_norm or (subj_cohort and subj_cohort[1] in hn))
        ]
        if matched_col_indices:
            for row in rows:
                for c_idx in matched_col_indices:
                    if c_idx < len(row):
                        cell_norm = _norm_text(row[c_idx])
                        if any(_norm_text(v) in cell_norm for v in val_variants):
                            if not _verify_unit_compatibility(unit, row[c_idx] + " " + header_line):
                                unit_mismatch = True
                                continue
                            return "pass", f"表列[{headers[c_idx]}] · {' | '.join(row)[:85]}"

        # 2) Check row-oriented match
        for row in rows:
            row_joined = " | ".join(row)
            row_norm = _norm_text(row_joined)
            has_val = any(_norm_text(v) in row_norm for v in val_variants)
            if not has_val:
                continue
            # Check exclusive entity conflict against row[0]
            row_cohort = _extract_cohort_entity(row[0] if row else row_joined)
            if subj_cohort and row_cohort and subj_cohort[0] == row_cohort[0] and subj_cohort[1] != row_cohort[1]:
                mismatch_detail = f"主体不匹配：声明「{subj} = {val_variants[0]}」，但原文归属行是「{row_joined[:80]}」"
                continue
            # Also check if value sits in a DIFFERENT exclusive cohort column!
            if subj_cohort and matched_col_indices:
                # Subject matched a column, value appeared in another column of this row -> cross-column mix-up!
                mismatch_detail = f"列主体不匹配：声明列「{subj} = {val_variants[0]}」，但该值不在对应列中（行：{row_joined[:80]}）"
                continue
            if not _verify_unit_compatibility(unit, row_joined + " " + header_line):
                unit_mismatch = True
                continue
            return "pass", row_joined[:95]

    if mismatch_detail:
        return "subject_mismatch", mismatch_detail
    if unit_mismatch:
        return "unit_mismatch", f"单位不匹配：声明单位 {unit} 与表格语境不符"
    return "none", ""


def audit_claims_and_derivations(
    claims: list[dict[str, Any]],
    derivations: list[dict[str, Any]],
    hits: list[RetrievedHit],
) -> dict[str, Any]:
    """
    Independent claim-level grounding verifier catching cross-row/cross-column entity mix-ups
    and arithmetic errors, without false-flagging valid Markdown formatting or column tables.
    """
    deriv_results: list[dict[str, Any]] = []
    passed_derivs = 0
    verified_derived_values: set[str] = set()
    for dv in derivations:
        if not isinstance(dv, dict):
            continue
        op = str(dv.get("operation") or "").lower()
        inputs = dv.get("inputs") or []
        claimed_res = dv.get("result")
        label = str(dv.get("label") or op)
        try:
            nums = [Decimal(str(x)) for x in inputs]
            expected_dec: Decimal | None = None
            if op == "sum":
                expected_dec = sum(nums, Decimal("0"))
            elif op == "mul" and nums:
                expected_dec = Decimal("1")
                for n in nums:
                    expected_dec *= n
            elif op == "sub" and len(nums) == 2:
                expected_dec = nums[0] - nums[1]
            ok = expected_dec is not None and abs(expected_dec - Decimal(str(claimed_res))) <= Decimal("0.01")
        except Exception:
            expected_dec = None
            ok = False

        if ok:
            passed_derivs += 1
            for v_str in _format_num_variants(claimed_res):
                verified_derived_values.add(_norm_text(v_str))
        deriv_results.append({
            "label": label,
            "operation": op,
            "inputs": inputs,
            "claimed": claimed_res,
            "recomputed": float(expected_dec) if expected_dec is not None else None,
            "status": "pass" if ok else "fail",
        })

    hit_by_id = {h.chunk.chunk_id: h for h in hits}
    claim_results: list[dict[str, Any]] = []
    passed_claims = 0

    for cl in claims:
        if not isinstance(cl, dict):
            continue
        subj = str(cl.get("subject") or "").strip()
        pred = str(cl.get("predicate") or "").strip()
        val = cl.get("value")
        unit = str(cl.get("unit") or "").strip()
        ev_id = str(cl.get("chunk_id") or cl.get("evidence_id") or "").strip()
        src_doc = str(cl.get("source_doc") or "").strip()

        if ev_id and ev_id not in hit_by_id:
            claim_results.append({
                "subject": subj,
                "predicate": pred,
                "value": val,
                "unit": unit,
                "status": "fail",
                "failure_code": "invalid_chunk_id",
                "detail": f"引用的 chunk_id ({ev_id}) 不在本次授权召回结果中",
                "evidence_loc": "",
            })
            continue

        val_variants = _format_num_variants(val)
        is_num = _is_numeric_val(val)
        subj_cohort = _extract_cohort_entity(subj)

        candidate_hits = [hit_by_id[ev_id]] if ev_id in hit_by_id else [
            h for h in hits if (not src_doc or h.chunk.doc_code == src_doc or src_doc in h.chunk.doc_name)
        ] or list(hits)

        status = "none"
        detail = ""
        matched_loc = ""

        # Step A: Check structured Markdown tables first (row & column matrix aware)
        for h in candidate_hits:
            full_text = h.context_text + "\n" + h.chunk.content
            tables = _parse_markdown_tables(full_text)
            if tables:
                t_status, t_detail = _match_in_tables(subj, val_variants, unit, tables)
                if t_status == "pass":
                    status, detail = "pass", t_detail
                    matched_loc = h.chunk.to_citation_meta()["location_label"]
                    break
                if t_status in ("subject_mismatch", "unit_mismatch") and status == "none":
                    status, detail = t_status, t_detail

        # Step B: Check narrative lines (strip markdown ** and `` before comparing!)
        if status != "pass":
            for h in candidate_hits:
                full_text = h.context_text + "\n" + h.chunk.content
                full_norm = _norm_text(full_text)
                lines = [ln.strip() for ln in full_text.splitlines() if ln.strip() and not ln.strip().startswith("|")]

                # Narrative line-level match
                for ln in lines:
                    ln_norm = _norm_text(ln)
                    has_val = any(_norm_text(v) in ln_norm for v in val_variants)
                    if not has_val:
                        continue
                    ln_cohort = _extract_cohort_entity(ln)
                    if subj_cohort and ln_cohort and subj_cohort[0] == ln_cohort[0] and subj_cohort[1] != ln_cohort[1]:
                        if status == "none":
                            status = "subject_mismatch"
                            detail = f"主体不匹配：声明「{subj} = {val}」，但原文该句属于「{ln[:80]}」"
                        continue
                    if is_num and not _verify_unit_compatibility(unit, ln + " " + h.chunk.section_path):
                        if status == "none":
                            status = "unit_mismatch"
                            detail = f"单位不匹配：声明单位 {unit} 与原文语境不符"
                        continue
                    status = "pass"
                    detail = ln[:100]
                    matched_loc = h.chunk.to_citation_meta()["location_label"]
                    break
                if status == "pass":
                    break

                # For non-numeric descriptive prose claims (e.g., "直属主管 → 部门总监 → 财务总监" or multi-term summaries),
                # verify that key tokens (numbers + 2-char phrases) are grounded in the chunk text.
                if not is_num and status == "none":
                    v_norm = _norm_text(val)
                    if v_norm and v_norm in full_norm:
                        status = "pass"
                        detail = str(val)[:95]
                        matched_loc = h.chunk.to_citation_meta()["location_label"]
                        break
                    key_toks = re.findall(r"[a-z0-9_.+-]{2,}|[\u4e00-\u9fff]{2,4}", str(val).lower())
                    if key_toks:
                        matched_toks = sum(1 for tk in key_toks if _norm_text(tk) in full_norm)
                        if matched_toks / len(key_toks) >= 0.65:
                            status = "pass"
                            detail = f"文本语义要素核验通过 ({matched_toks}/{len(key_toks)})"
                            matched_loc = h.chunk.to_citation_meta()["location_label"]
                            break

        # Step C: Fallback to verified derived arithmetic values (e.g., 552, 150000, 1656) or explicit zero rules
        if status != "pass" and any(_norm_text(v) in verified_derived_values for v in val_variants):
            status = "pass"
            detail = "经派生算式重算核验一致"
            matched_loc = "受控规则计算派生值"
        elif status != "pass" and str(val).strip() in ("0", "0.0") and any("不享受" in h.context_text or "免" in h.context_text or "0%" in h.context_text for h in candidate_hits):
            status = "pass"
            detail = "规则零值条款核验通过"
            matched_loc = candidate_hits[0].chunk.to_citation_meta()["location_label"] if candidate_hits else ""

        if status == "pass":
            passed_claims += 1
            claim_results.append({
                "subject": subj,
                "predicate": pred,
                "value": val,
                "unit": unit,
                "status": "pass",
                "failure_code": None,
                "detail": detail,
                "evidence_loc": matched_loc,
            })
        else:
            fcode = status if status in ("subject_mismatch", "unit_mismatch") else "value_ungrounded"
            claim_results.append({
                "subject": subj,
                "predicate": pred,
                "value": val,
                "unit": unit,
                "status": "fail",
                "failure_code": fcode,
                "detail": detail or f"在召回原文中未找到声明内容：{val}",
                "evidence_loc": "",
            })

    total_checks = len(claim_results) + len(deriv_results)
    passed_checks = passed_claims + passed_derivs
    return {
        "claims": claim_results,
        "derivations": deriv_results,
        "passed_count": passed_checks,
        "total_count": total_checks,
        "all_passed": (passed_checks == total_checks),
        "failed_items": [x for x in claim_results if x["status"] != "pass"] + [x for x in deriv_results if x["status"] != "pass"],
    }
