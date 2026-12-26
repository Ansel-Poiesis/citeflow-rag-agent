"""Top-level citation attribution & claim/derivation audit orchestration."""

from __future__ import annotations

import re
from decimal import Decimal, DecimalException, ROUND_HALF_UP
from typing import Any

from citeflow.audit.cohorts import _extract_cohort_entity, infer_table_cohorts
from citeflow.audit.numeric import (
    _format_num_variants,
    _match_value_in_cell,
    _nfkc,
    _norm_text,
    _parse_numeric_claim_full,
    _units_conflict,
    _verify_embedded_numbers_in_prose,
    _verify_unit_compatibility,
)
from citeflow.audit.risk import _audit_risk_flags
from citeflow.audit.table_grounder import (
    _FAILURE_PRIORITY,
    _match_in_tables,
    _parse_markdown_tables,
)
from citeflow.retriever import RetrievedHit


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


def audit_claims_and_derivations(
    claims: list[dict[str, Any]],
    derivations: list[dict[str, Any]],
    hits: list[RetrievedHit],
    *,
    extra_cohorts: list[list[str]] | None = None,
) -> dict[str, Any]:
    """
    Independent claim-level grounding verifier catching:
      - cross-row subject mix-ups (subject_mismatch) — including auto-inferred table cohorts!
      - same-row cross-column mix-ups (column_mismatch)
      - numeric substring truncation (numeric_boundary_mismatch)
      - cell-scoped unit swaps (unit_mismatch)
      - arithmetic errors in derivations (with exact ROUND_HALF_UP for monetary integer caps)
      - tri-state risk flags (threshold_mismatch, negation_mismatch, condition_omitted)
      - structured cell_trace coordinates for interactive Citation Review Desk highlighting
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
        dv_unit = str(dv.get("unit") or "").strip().lower()
        try:
            nums = [Decimal(str(x)) for x in inputs] if isinstance(inputs, list) else []
            expected_dec: Decimal | None = None
            if op == "sum" and nums:
                expected_dec = sum(nums, Decimal("0"))
            elif op == "mul" and nums:
                expected_dec = Decimal("1")
                for n in nums:
                    expected_dec *= n
            elif op == "sub" and len(nums) == 2:
                expected_dec = nums[0] - nums[1]

            claimed_dec = Decimal(str(claimed_res))
            if not claimed_dec.is_finite() or (expected_dec is not None and not expected_dec.is_finite()):
                raise ValueError("Non-finite derivation")
            ok = False
            if expected_dec is not None:
                if expected_dec == claimed_dec:
                    ok = True
                else:
                    is_monetary_or_cap = dv_unit.startswith("cny") or any(
                        k in label for k in ("上限", "总额", "总计", "合计", "费用", "报价", "补助", "补贴", "单价", "金额", "价")
                    )
                    if is_monetary_or_cap:
                        # Whole-yuan caps (e.g. a peak lodging allowance) are
                        # explicitly rounded. Ordinary sums retain cents.
                        integer_cap = ("上限" in label or "取整" in label) and claimed_dec == claimed_dec.to_integral_value()
                        scale = Decimal("1") if integer_cap else Decimal("0.01")
                        ok = claimed_dec == expected_dec.quantize(scale, rounding=ROUND_HALF_UP)
        except (DecimalException, ValueError):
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

    # Pre-parse tables across all hits so dynamic table cohorts also guard narrative-line checks
    hit_tables: dict[str, list[tuple[list[str], list[list[str]]]]] = {}
    all_tables: list[tuple[list[str], list[list[str]]]] = []
    for h in hits:
        # Parent context commonly already includes the child. Joining two table
        # fragments as adjacent rows duplicates keys and defeats exact binding.
        tbls = _parse_markdown_tables(h.context_text)
        if h.chunk.content not in h.context_text:
            tbls.extend(_parse_markdown_tables(h.chunk.content))
        hit_tables[h.chunk.chunk_id] = tbls
        all_tables.extend(tbls)
    dynamic_cohorts = infer_table_cohorts(all_tables, base_cohorts=extra_cohorts)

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
                "risk_flags": [],
                "detail": f"引用的 chunk_id ({ev_id}) 不在本次授权召回结果中",
                "evidence_loc": "",
                "cell_trace": None,
            })
            continue

        val_variants = _format_num_variants(val)
        parsed_full = _parse_numeric_claim_full(val)
        is_num = parsed_full is not None
        embedded_unit = parsed_full[2] if parsed_full else ""

        if unit and embedded_unit and _units_conflict(unit, embedded_unit):
            claim_results.append({
                "subject": subj,
                "predicate": pred,
                "value": val,
                "unit": unit,
                "status": "fail",
                "failure_code": "unit_mismatch",
                "risk_flags": [],
                "detail": f"声明单位冲突：显式 unit={unit} 与数值内嵌单位 {embedded_unit}（{val}）矛盾",
                "evidence_loc": "",
                "cell_trace": None,
            })
            continue

        eff_unit = unit or embedded_unit
        subj_cohort = _extract_cohort_entity(subj, cohorts=dynamic_cohorts)
        subj_norm = _norm_text(subj)

        candidate_hits = [hit_by_id[ev_id]] if ev_id in hit_by_id else [
            h for h in hits if (not src_doc or h.chunk.doc_code == src_doc or src_doc in h.chunk.doc_name)
        ] or list(hits)

        status = "none"
        detail = ""
        matched_loc = ""
        matched_ev_core = ""
        matched_ev_notes = ""
        matched_cell_trace: dict[str, Any] | None = None
        exact_cell_contradicted = False

        # Step A: Check structured Markdown tables first (tiered exact Row x Column cell binding)
        for h in candidate_hits:
            tables = hit_tables.get(h.chunk.chunk_id) or []
            if not tables:
                continue
            t_res = _match_in_tables(subj, pred, val, val_variants, eff_unit, tables, cohorts=dynamic_cohorts)
            t_status = t_res["status"]
            ct = t_res.get("cell_trace")
            if isinstance(ct, dict):
                ct = {
                    **ct,
                    "chunk_id": h.chunk.chunk_id,
                    "doc_name": h.chunk.doc_name,
                    "location_label": h.chunk.to_citation_meta()["location_label"],
                }
            if t_status == "pass":
                status = "pass"
                detail = t_res["detail"]
                matched_loc = h.chunk.to_citation_meta()["location_label"]
                matched_ev_core = t_res["evidence_core"]
                matched_ev_notes = t_res["evidence_notes"]
                matched_cell_trace = ct
                break
            if t_res.get("exact_cell_bound"):
                exact_cell_contradicted = True
            if _FAILURE_PRIORITY.get(t_status, 0) > _FAILURE_PRIORITY.get(status, 0):
                status = t_status
                detail = t_res["detail"]
                matched_loc = h.chunk.to_citation_meta()["location_label"]
                matched_cell_trace = ct

        # Step B: Check narrative lines (NEVER overrides an exact table-cell contradiction!)
        if status != "pass" and not exact_cell_contradicted:
            for h in candidate_hits:
                full_text = h.context_text + "\n" + h.chunk.content
                full_norm = _norm_text(full_text)
                lines = [ln.strip() for ln in full_text.splitlines() if ln.strip() and not ln.strip().startswith("|")]

                for ln in lines:
                    m_ln = _match_value_in_cell(val, ln, unit=eff_unit)
                    if m_ln == "none":
                        continue
                    if m_ln == "boundary_mismatch":
                        if _FAILURE_PRIORITY["numeric_boundary_mismatch"] > _FAILURE_PRIORITY.get(status, 0):
                            status = "numeric_boundary_mismatch"
                            detail = f"数值边界不匹配：声明「{subj} = {val}」，但原文该句为「{ln[:85]}」（禁止数字子串截断匹配）"
                            matched_loc = h.chunk.to_citation_meta()["location_label"]
                        continue

                    ln_cohort = _extract_cohort_entity(ln, cohorts=dynamic_cohorts)
                    if subj_cohort and ln_cohort and subj_cohort[0] == ln_cohort[0] and subj_cohort[1] != ln_cohort[1]:
                        if _FAILURE_PRIORITY["subject_mismatch"] > _FAILURE_PRIORITY.get(status, 0):
                            status = "subject_mismatch"
                            detail = f"主体不匹配：声明「{subj} = {val}」，但原文该句属于「{ln[:80]}」"
                            matched_loc = h.chunk.to_citation_meta()["location_label"]
                        continue
                    if is_num and not _verify_unit_compatibility(eff_unit, ln + " " + h.chunk.section_path):
                        if _FAILURE_PRIORITY["unit_mismatch"] > _FAILURE_PRIORITY.get(status, 0):
                            status = "unit_mismatch"
                            detail = f"单位不匹配：声明单位 {eff_unit} 与原文语境不符（{ln[:70]}）"
                            matched_loc = h.chunk.to_citation_meta()["location_label"]
                        continue
                    status = "pass"
                    detail = ln[:100]
                    matched_loc = h.chunk.to_citation_meta()["location_label"]
                    matched_ev_core = ln
                    matched_ev_notes = ln
                    break
                if status == "pass":
                    break

                if not is_num and status == "none":
                    prose_num_status = _verify_embedded_numbers_in_prose(str(val or ""), full_text, unit=eff_unit)
                    if prose_num_status == "boundary_mismatch":
                        status = "numeric_boundary_mismatch"
                        detail = f"数值边界不匹配：文本声明「{val}」包含被截断的数字子串"
                        matched_loc = h.chunk.to_citation_meta()["location_label"]
                        continue
                    if prose_num_status == "ungrounded":
                        continue

                    v_norm = _norm_text(val)
                    if v_norm and v_norm in full_norm:
                        status = "pass"
                        detail = str(val)[:95]
                        matched_loc = h.chunk.to_citation_meta()["location_label"]
                        matched_ev_core = full_text
                        matched_ev_notes = full_text
                        break
                    key_toks = re.findall(r"[a-z0-9_.+-]{2,}|[\u4e00-\u9fff]{2,4}", _nfkc(val).lower())
                    if key_toks:
                        matched_toks = sum(1 for tk in key_toks if _norm_text(tk) in full_norm)
                        if matched_toks / len(key_toks) >= 0.65:
                            status = "pass"
                            detail = f"文本语义要素核验通过 ({matched_toks}/{len(key_toks)})"
                            matched_loc = h.chunk.to_citation_meta()["location_label"]
                            matched_ev_core = full_text
                            matched_ev_notes = full_text
                            break

        # Step C: Fallback to verified derived arithmetic values or explicit zero-value clauses
        if status != "pass" and not exact_cell_contradicted:
            if any(_norm_text(v) in verified_derived_values for v in val_variants):
                status = "pass"
                detail = "经派生算式重算核验一致"
                matched_loc = "受控规则计算派生值"
            elif parsed_full and parsed_full[0] == 0 and subj_norm and pred and (
                not eff_unit or eff_unit.lower().startswith("cny")
            ):
                # The policy may deny a named allowance without printing a zero.
                # Only accept that exact benefit on the same subject's prose line.
                denial = "不享受" + _norm_text(pred)
                for h in candidate_hits:
                    for ln in (h.context_text + "\n" + h.chunk.content).splitlines():
                        ln_s = ln.strip()
                        if ln_s.startswith("|"):
                            continue
                        norm = _norm_text(ln_s)
                        if subj_norm in norm and denial in norm:
                            status = "pass"
                            detail = "规则零值条款核验通过"
                            matched_loc = h.chunk.to_citation_meta()["location_label"]
                            matched_ev_core = ln_s
                            matched_ev_notes = ln_s
                            break
                    if status == "pass":
                        break

        # Step D: Tri-State Risk Audit on grounded claims
        if status == "pass":
            risk_flags: list[dict[str, Any]] = []
            tri_status = "pass"
            if matched_ev_core:
                risk_flags, tri_status = _audit_risk_flags(cl, matched_ev_core, matched_ev_notes or matched_ev_core)

            if tri_status == "pass":
                passed_claims += 1
                claim_results.append({
                    "subject": subj,
                    "predicate": pred,
                    "value": val,
                    "unit": unit,
                    "status": "pass",
                    "failure_code": None,
                    "risk_flags": risk_flags,
                    "detail": detail,
                    "evidence_loc": matched_loc,
                    "cell_trace": matched_cell_trace,
                })
            elif tri_status == "needs_review":
                flag_summary = "；".join(f["detail"] for f in risk_flags)
                claim_results.append({
                    "subject": subj,
                    "predicate": pred,
                    "value": val,
                    "unit": unit,
                    "status": "needs_review",
                    "failure_code": risk_flags[0]["code"] if risk_flags else None,
                    "risk_flags": risk_flags,
                    "detail": f"{detail}（风险提示：{flag_summary}）",
                    "evidence_loc": matched_loc,
                    "cell_trace": matched_cell_trace,
                })
            else:
                high_flags = [f for f in risk_flags if f.get("severity") == "high"] or risk_flags
                flag_summary = "；".join(f["detail"] for f in high_flags)
                claim_results.append({
                    "subject": subj,
                    "predicate": pred,
                    "value": val,
                    "unit": unit,
                    "status": "fail",
                    "failure_code": high_flags[0]["code"] if high_flags else "risk_conflict",
                    "risk_flags": risk_flags,
                    "detail": flag_summary or detail,
                    "evidence_loc": matched_loc,
                    "cell_trace": matched_cell_trace,
                })
        else:
            known_codes = (
                "subject_mismatch",
                "column_mismatch",
                "numeric_boundary_mismatch",
                "unit_mismatch",
            )
            fcode = status if status in known_codes else "value_ungrounded"
            claim_results.append({
                "subject": subj,
                "predicate": pred,
                "value": val,
                "unit": unit,
                "status": "fail",
                "failure_code": fcode,
                "risk_flags": [],
                "detail": detail or f"在召回原文中未找到声明内容：{val}",
                "evidence_loc": matched_loc,
                "cell_trace": matched_cell_trace,
            })

    total_checks = len(claim_results) + len(deriv_results)
    passed_checks = passed_claims + passed_derivs
    failed_items = [x for x in claim_results if x["status"] == "fail"] + [
        x for x in deriv_results if x["status"] == "fail"
    ]
    review_items = [x for x in claim_results if x["status"] == "needs_review"]
    verdict = "block" if failed_items else ("needs_review" if review_items else "pass")

    return {
        "claims": claim_results,
        "derivations": deriv_results,
        "passed_count": passed_checks,
        "total_count": total_checks,
        "all_passed": (passed_checks == total_checks),
        "failed_items": failed_items,
        "review_items": review_items,
        "verdict": verdict,
    }
