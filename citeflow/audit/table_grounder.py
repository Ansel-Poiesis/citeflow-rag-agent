"""Matrix-aware Markdown/PDF table parser, tiered Row x Column cell binding & visual cell trace."""

from __future__ import annotations

import re
from typing import Any

from citeflow.audit.cohorts import _extract_cohort_entity, infer_table_cohorts
from citeflow.audit.numeric import (
    _match_value_in_cell,
    _nfkc,
    _norm_text,
    _parse_numeric_claim_full,
    _verify_unit_compatibility,
)

# Generic header/attribute stop-tokens ignored during fuzzy token-overlap matching
_GENERIC_ATTR_TOKENS: frozenset[str] = frozenset({
    "标准", "常规", "默认", "上限", "下限", "费用", "价格", "说明", "备注",
    "类型", "级别", "等级", "名称", "情况", "规则", "方式", "项目", "内容",
    "信息", "范围", "附加", "要求", "条件", "数据", "指标", "周期",
})

# Notes/remarks column header cues whose text may carry qualifiers for row cells
_REMARKS_HEADER_CUES: tuple[str, ...] = ("说明", "备注", "适用", "附加", "条件", "限制", "范围")

# Semantic billing-cadence / attribute families to prevent Mode 3B silent cross-column widening
_RECURRING_PRED_CUES: tuple[str, ...] = (
    "订阅", "年费", "年度", "包年", "月费", "续费", "续约", "软件费", "按年",
    "租金", "授权", "许可", "license", "套餐费", "版本费", "报价",
)
_ONETIME_PRED_CUES: tuple[str, ...] = ("实施", "交付", "一次性", "开户", "初装", "定制开发", "接口开发")
_ONETIME_CELL_CUES: tuple[str, ...] = ("元/次", "/次", "一次性", "实施", "交付", "定制", "开户费", "初装费")
_RECURRING_CELL_CUES: tuple[str, ...] = ("元/年", "/年", "每年", "年度", "年费", "订阅")
_QUOTA_CELL_CUES: tuple[str, ...] = ("qps", "rpm", "并发", "显存", "内存", "tokens")

_FAILURE_PRIORITY: dict[str, int] = {
    "numeric_boundary_mismatch": 5,
    "column_mismatch": 4,
    "unit_mismatch": 3,
    "subject_mismatch": 2,
    "value_ungrounded": 1,
    "none": 0,
}


def _meaningful_tokens(label: str) -> set[str]:
    """Extract meaningful domain tokens (ASCII terms >=2 chars & Chinese 2-grams) excluding generic filler words."""
    s = _nfkc(label).lower()
    toks: set[str] = set()
    for w in re.findall(r"[a-z0-9_.+-]{2,}", s):
        if w not in _GENERIC_ATTR_TOKENS:
            toks.add(w)
    for zh in re.findall(r"[\u4e00-\u9fff]{2,}", s):
        if len(zh) == 2:
            if zh not in _GENERIC_ATTR_TOKENS:
                toks.add(zh)
        else:
            for i in range(len(zh) - 1):
                bg = zh[i : i + 2]
                if bg not in _GENERIC_ATTR_TOKENS:
                    toks.add(bg)
    return toks


def _match_label_indices_tiered(
    label: str,
    candidates: list[str],
    *,
    allow_cohort: bool = True,
    start_idx: int = 0,
    cohorts: list[list[str]] | None = None,
) -> tuple[list[int], int]:
    """
    General label-to-header / label-to-row-key matcher returning (matched_indices, match_tier):
      Tier 1: Exact normalized match
      Tier 2: Mutually exclusive cohort entity match (if allow_cohort)
      Tier 3: Direct containment (length >= 2)
      Tier 4: Meaningful domain token overlap
      Tier 99: No match
    """
    ln = _norm_text(label)
    if not ln:
        return [], 99
    indexed = [(i, candidates[i], _norm_text(candidates[i])) for i in range(start_idx, len(candidates))]

    # Tier 1: Exact normalized match
    exact = [i for i, _raw, cn in indexed if cn and cn == ln]
    if exact:
        return exact, 1

    # Tier 2: Cohort entity match
    if allow_cohort:
        l_coh = _extract_cohort_entity(label, cohorts=cohorts)
        if l_coh is not None:
            coh_hits = [i for i, raw, _cn in indexed if _extract_cohort_entity(raw, cohorts=cohorts) == l_coh]
            if coh_hits:
                return coh_hits, 2

    # Tier 3: Direct containment (both sides >= 2 chars)
    if len(ln) >= 2:
        contain = [i for i, _raw, cn in indexed if len(cn) >= 2 and (ln in cn or cn in ln)]
        if contain:
            return contain, 3

    # Tier 4: Meaningful token overlap
    l_toks = _meaningful_tokens(label)
    if l_toks:
        scored: list[tuple[int, int]] = []
        for i, raw, _cn in indexed:
            c_toks = _meaningful_tokens(raw)
            overlap = len(l_toks & c_toks)
            if overlap > 0:
                scored.append((overlap, i))
        if scored:
            max_ov = max(s[0] for s in scored)
            return [i for ov, i in scored if ov == max_ov], 4

    return [], 99


def _match_label_indices(
    label: str,
    candidates: list[str],
    *,
    allow_cohort: bool = True,
    start_idx: int = 0,
    cohorts: list[list[str]] | None = None,
) -> list[int]:
    idxs, _tier = _match_label_indices_tiered(
        label, candidates, allow_cohort=allow_cohort, start_idx=start_idx, cohorts=cohorts
    )
    return idxs


def _narrow_rows_by_subject_qualifiers(
    subj: str,
    row_indices: list[int],
    rows: list[list[str]],
    *,
    cohorts: list[list[str]] | None = None,
) -> list[int]:
    """
    When multiple rows share the same row[0] key or cohort (e.g. '一类城市 | 常规' vs '一类城市 | 旺季')
    and subject carries a distinguishing qualifier like '一类城市（常规）', narrow to matching rows.
    """
    if len(row_indices) <= 1:
        return row_indices
    subj_norm = _norm_text(subj)
    remainder = subj_norm
    coh = _extract_cohort_entity(subj, cohorts=cohorts)
    if coh is not None:
        remainder = remainder.replace(coh[1], "")
    first_key = _norm_text(rows[row_indices[0]][0] if rows[row_indices[0]] else "")
    if first_key and first_key in remainder:
        remainder = remainder.replace(first_key, "")
    remainder = remainder.strip()
    if len(remainder) < 1:
        return row_indices

    q_terms = re.findall(r"[a-z0-9_.+-]{2,}|[\u4e00-\u9fff]{2,}", remainder)
    if not q_terms and len(remainder) >= 1:
        q_terms = [remainder]

    matched = [
        r_idx
        for r_idx in row_indices
        if all(qt in _norm_text(" ".join(rows[r_idx])) for qt in q_terms)
    ]
    return matched if matched else row_indices


def _predicate_compatible_with_cell(
    pred: str,
    col_hdr: str,
    cell: str,
    *,
    row: list[str] | None = None,
    headers: list[str] | None = None,
    col_idx: int = -1,
) -> bool:
    """
    Check semantic compatibility between a predicate and a candidate column+cell during
    Mode 3B single-axis lookup so recurring/base-price predicates (e.g. '订阅费', '授权费', '报价')
    cannot silently match one-time fee columns (e.g. '实施交付费 | 30,000 元/次') or QPS quota columns.
    """
    p_low = _nfkc(pred).strip().lower()
    if not p_low:
        return True
    ctx_low = re.sub(r"\s*/\s*", "/", _nfkc(f"{col_hdr} {cell}").lower())
    is_pred_recurring = any(c in p_low for c in _RECURRING_PRED_CUES)
    is_pred_onetime = any(c in p_low for c in _ONETIME_PRED_CUES)
    is_cell_onetime = any(c in ctx_low for c in _ONETIME_CELL_CUES)
    is_cell_recurring = any(c in ctx_low for c in _RECURRING_CELL_CUES)
    is_cell_quota = any(c in ctx_low for c in _QUOTA_CELL_CUES) and ("元" not in ctx_low)

    if is_pred_recurring and (is_cell_onetime or is_cell_quota) and not is_cell_recurring:
        return False
    if is_pred_onetime and (is_cell_recurring or is_cell_quota) and not is_cell_onetime:
        return False

    if is_cell_onetime and not is_pred_onetime and row is not None and headers is not None:
        has_separate_recurring = any(
            oc != col_idx
            and oc < len(row)
            and any(
                cue in re.sub(r"\s*/\s*", "/", _nfkc(f"{headers[oc]} {row[oc]}").lower())
                for cue in _RECURRING_CELL_CUES
            )
            for oc in range(1, len(headers))
        )
        if has_separate_recurring and not any(k in p_low for k in ("单价", "接口", "定制")):
            return False

    return True


def _table_cells(line: str) -> list[str]:
    """Undo the ingestion layer's escaped pipes without dropping empty edge cells."""
    parts = re.split(r"(?<!\\)\|", line.removeprefix("|"))
    if len(parts) > 1 and parts[-1] == "":
        parts.pop()
    return [part.strip().replace(r"\|", "|") for part in parts]


def _parse_markdown_tables(text: str) -> list[tuple[list[str], list[list[str]]]]:
    """Extract (headers, data_rows) matrices from Markdown tables inside a chunk."""
    lines = [ln.strip() for ln in text.splitlines()]
    tables: list[tuple[list[str], list[list[str]]]] = []
    i = 0
    while i < len(lines) - 2:
        if lines[i].startswith("|") and re.match(r"^\|[\s:| -]+\|$", lines[i + 1]):
            headers = _table_cells(lines[i])
            rows: list[list[str]] = []
            j = i + 2
            while j < len(lines) and lines[j].startswith("|"):
                rows.append(_table_cells(lines[j]))
                j += 1
            if headers and rows:
                tables.append((headers, rows))
            i = j
        else:
            i += 1
    return tables


def _row_remarks_text(headers: list[str], row: list[str], exclude_col: int) -> str:
    parts: list[str] = []
    for idx, hdr in enumerate(headers):
        if idx == exclude_col or idx >= len(row):
            continue
        if any(cue in hdr for cue in _REMARKS_HEADER_CUES):
            parts.append(row[idx])
    return " ".join(parts)


def _build_cell_trace(
    headers: list[str],
    rows: list[list[str]],
    *,
    table_index: int,
    target_row: int | None = None,
    target_col: int | None = None,
    actual_row: int | None = None,
    actual_col: int | None = None,
) -> dict[str, Any]:
    """Compact cell coordinate + table snapshot for UI Citation Review Desk highlighting."""
    max_rows = 12
    # Pin both cited rows. Preserve their original coordinates after clipping.
    selected = {i for i in (target_row, actual_row) if i is not None and 0 <= i < len(rows)}
    for i in range(min(max_rows, len(rows))):
        if len(selected) == max_rows:
            break
        selected.add(i)
    row_indices = sorted(selected)
    target_cell = (
        rows[target_row][target_col]
        if target_row is not None
        and target_col is not None
        and 0 <= target_row < len(rows)
        and 0 <= target_col < len(rows[target_row])
        else ""
    )
    actual_cell = (
        rows[actual_row][actual_col]
        if actual_row is not None
        and actual_col is not None
        and 0 <= actual_row < len(rows)
        and 0 <= actual_col < len(rows[actual_row])
        else ""
    )
    return {
        "table_index": table_index,
        "headers": list(headers),
        "rows": [list(rows[i]) for i in row_indices],
        "row_indices": row_indices,
        "total_rows": len(rows),
        "target_row": target_row,
        "target_col": target_col,
        "target_row_label": rows[target_row][0] if target_row is not None and 0 <= target_row < len(rows) else "",
        "target_col_label": headers[target_col] if target_col is not None and 0 <= target_col < len(headers) else "",
        "target_cell": target_cell,
        "actual_row": actual_row,
        "actual_col": actual_col,
        "actual_row_label": rows[actual_row][0] if actual_row is not None and 0 <= actual_row < len(rows) else "",
        "actual_col_label": headers[actual_col] if actual_col is not None and 0 <= actual_col < len(headers) else "",
        "actual_cell": actual_cell,
    }


def _match_in_tables(
    subj: str,
    pred: str,
    val: Any,
    val_variants: list[str],
    unit: str,
    tables: list[tuple[list[str], list[list[str]]]],
    *,
    cohorts: list[list[str]] | None = None,
) -> dict[str, Any]:
    """
    General matrix-aware table grounding check with tiered Row x Column exact cell binding
    and auto-inferred table cohorts + structured cell_trace coordinates.
    """
    active_cohorts = infer_table_cohorts(tables, base_cohorts=cohorts)
    val_disp = val_variants[0] if val_variants else str(val)
    subj_cohort = _extract_cohort_entity(subj, cohorts=active_cohorts)
    parsed_full = _parse_numeric_claim_full(val)
    eff_unit = unit or (parsed_full[2] if parsed_full else "")

    best_fail: dict[str, Any] = {
        "status": "none",
        "detail": "",
        "evidence_core": "",
        "evidence_notes": "",
        "exact_cell_bound": False,
        "cell_trace": None,
    }

    def _record_fail(
        status: str,
        detail: str,
        *,
        exact_cell_bound: bool = False,
        evidence_core: str = "",
        evidence_notes: str = "",
        cell_trace: dict[str, Any] | None = None,
    ) -> None:
        nonlocal best_fail
        if _FAILURE_PRIORITY.get(status, 0) > _FAILURE_PRIORITY.get(best_fail["status"], 0):
            best_fail = {
                "status": status,
                "detail": detail,
                "evidence_core": evidence_core,
                "evidence_notes": evidence_notes,
                "exact_cell_bound": exact_cell_bound,
                "cell_trace": cell_trace,
            }

    for tbl_idx, (headers, rows) in enumerate(tables):
        row_keys = [r[0] if r else "" for r in rows]
        subj_rows, subj_row_tier = _match_label_indices_tiered(
            subj, row_keys, allow_cohort=True, start_idx=0, cohorts=active_cohorts
        )
        subj_cols, subj_col_tier = _match_label_indices_tiered(
            subj, headers, allow_cohort=True, start_idx=1, cohorts=active_cohorts
        )
        pred_cols, pred_col_tier = _match_label_indices_tiered(
            pred, headers, allow_cohort=False, start_idx=1, cohorts=active_cohorts
        )
        pred_rows, pred_row_tier = _match_label_indices_tiered(
            pred, row_keys, allow_cohort=False, start_idx=0, cohorts=active_cohorts
        )

        if len(subj_rows) > 1:
            subj_rows = _narrow_rows_by_subject_qualifiers(subj, subj_rows, rows, cohorts=active_cohorts)

        if subj_row_tier <= 3 and subj_col_tier == 4:
            subj_cols, subj_col_tier = [], 99
        elif subj_col_tier <= 3 and subj_row_tier == 4:
            subj_rows, subj_row_tier = [], 99

        if pred_col_tier <= 3 and pred_row_tier == 4:
            pred_rows, pred_row_tier = [], 99
        elif pred_row_tier <= 3 and pred_col_tier == 4:
            pred_cols, pred_col_tier = [], 99

        mode1_ready = len(subj_rows) == 1 and len(pred_cols) == 1
        mode2_ready = len(subj_cols) == 1 and len(pred_rows) == 1

        if mode1_ready and (not mode2_ready or (subj_row_tier, pred_col_tier) <= (subj_col_tier, pred_row_tier)):
            r_idx = subj_rows[0]
            c_idx = pred_cols[0]
            row = rows[r_idx]
            if c_idx < len(row):
                cell = row[c_idx]
                col_hdr = headers[c_idx]
                ev_core = f"{cell} {col_hdr}"
                ev_notes = f"{ev_core} {_row_remarks_text(headers, row, c_idx)}".strip()
                m_cell = _match_value_in_cell(val, cell, unit=eff_unit)

                if m_cell in ("exact", "zero_clause"):
                    ct = _build_cell_trace(
                        headers, rows, table_index=tbl_idx, target_row=r_idx, target_col=c_idx
                    )
                    if not _verify_unit_compatibility(eff_unit, ev_core):
                        _record_fail(
                            "unit_mismatch",
                            f"单位不匹配：单元格「{row[0]} × {col_hdr} = {cell}」与声明单位 {eff_unit} 不符",
                            exact_cell_bound=True,
                            evidence_core=ev_core,
                            evidence_notes=ev_notes,
                            cell_trace=ct,
                        )
                        continue
                    return {
                        "status": "pass",
                        "detail": f"精确单元格[{row[0]} × {col_hdr}] · {cell}",
                        "evidence_core": ev_core,
                        "evidence_notes": ev_notes,
                        "exact_cell_bound": True,
                        "cell_trace": ct,
                    }

                # 1) Same-row cross-column exact match -> column_mismatch
                found_other_col = None
                for oc in range(1, len(row)):
                    if oc == c_idx:
                        continue
                    if _match_value_in_cell(val, row[oc], unit="") == "exact":
                        found_other_col = oc
                        break
                if found_other_col is not None:
                    ohdr = headers[found_other_col] if found_other_col < len(headers) else f"列{found_other_col}"
                    _record_fail(
                        "column_mismatch",
                        f"列不匹配：声明「{subj} · {pred} = {val_disp}」，目标列「{col_hdr}」为「{cell}」，该值实际位于同行「{ohdr} = {row[found_other_col]}」",
                        exact_cell_bound=True,
                        evidence_core=ev_core,
                        evidence_notes=ev_notes,
                        cell_trace=_build_cell_trace(
                            headers,
                            rows,
                            table_index=tbl_idx,
                            target_row=r_idx,
                            target_col=c_idx,
                            actual_row=r_idx,
                            actual_col=found_other_col,
                        ),
                    )
                    continue

                # 2) Same-column cross-row exact match -> subject_mismatch
                found_same_col_other_row = None
                for or_idx, orow in enumerate(rows):
                    if or_idx == r_idx:
                        continue
                    if c_idx < len(orow) and _match_value_in_cell(val, orow[c_idx], unit="") == "exact":
                        found_same_col_other_row = (or_idx, c_idx)
                        break
                if found_same_col_other_row is not None:
                    or_idx, oc = found_same_col_other_row
                    ohdr = headers[oc] if oc < len(headers) else f"列{oc}"
                    _record_fail(
                        "subject_mismatch",
                        f"主体不匹配：声明「{subj} · {pred} = {val_disp}」，该值实际归属「{rows[or_idx][0]} × {ohdr} = {rows[or_idx][oc]}」（本行目标单元格为「{cell}」）",
                        exact_cell_bound=True,
                        evidence_core=ev_core,
                        evidence_notes=ev_notes,
                        cell_trace=_build_cell_trace(
                            headers,
                            rows,
                            table_index=tbl_idx,
                            target_row=r_idx,
                            target_col=c_idx,
                            actual_row=or_idx,
                            actual_col=oc,
                        ),
                    )
                    continue

                # 3) Numeric substring truncation in target cell -> numeric_boundary_mismatch
                if m_cell == "boundary_mismatch":
                    _record_fail(
                        "numeric_boundary_mismatch",
                        f"数值边界不匹配：声明「{subj} · {pred} = {val_disp}」，目标单元格「{col_hdr}」实际为「{cell}」（禁止数字子串截断匹配）",
                        exact_cell_bound=True,
                        evidence_core=ev_core,
                        evidence_notes=ev_notes,
                        cell_trace=_build_cell_trace(
                            headers, rows, table_index=tbl_idx, target_row=r_idx, target_col=c_idx
                        ),
                    )
                    continue

                # 4) Other-row other-column exact match -> subject_mismatch
                found_other_row = None
                for or_idx, orow in enumerate(rows):
                    if or_idx == r_idx:
                        continue
                    for oc in range(1, len(orow)):
                        if _match_value_in_cell(val, orow[oc], unit="") == "exact":
                            found_other_row = (or_idx, oc)
                            break
                    if found_other_row is not None:
                        break
                if found_other_row is not None:
                    or_idx, oc = found_other_row
                    ohdr = headers[oc] if oc < len(headers) else f"列{oc}"
                    _record_fail(
                        "subject_mismatch",
                        f"主体不匹配：声明「{subj} · {pred} = {val_disp}」，该值实际归属「{rows[or_idx][0]} × {ohdr} = {rows[or_idx][oc]}」（本行目标单元格为「{cell}」）",
                        exact_cell_bound=True,
                        evidence_core=ev_core,
                        evidence_notes=ev_notes,
                        cell_trace=_build_cell_trace(
                            headers,
                            rows,
                            table_index=tbl_idx,
                            target_row=r_idx,
                            target_col=c_idx,
                            actual_row=or_idx,
                            actual_col=oc,
                        ),
                    )
                    continue

                _record_fail(
                    "value_ungrounded",
                    f"单元格值不符：目标单元格「{row[0]} × {col_hdr}」为「{cell}」，未找到声明值 {val_disp}",
                    exact_cell_bound=True,
                    evidence_core=ev_core,
                    evidence_notes=ev_notes,
                    cell_trace=_build_cell_trace(
                        headers, rows, table_index=tbl_idx, target_row=r_idx, target_col=c_idx
                    ),
                )
                continue

        if mode2_ready:
            c_idx = subj_cols[0]
            r_idx = pred_rows[0]
            row = rows[r_idx]
            if c_idx < len(row):
                cell = row[c_idx]
                col_hdr = headers[c_idx]
                row_lbl = row[0]
                ev_core = f"{cell} {row_lbl} {col_hdr}"
                m_cell = _match_value_in_cell(val, cell, unit=eff_unit)

                if m_cell in ("exact", "zero_clause"):
                    ct = _build_cell_trace(
                        headers, rows, table_index=tbl_idx, target_row=r_idx, target_col=c_idx
                    )
                    if not _verify_unit_compatibility(eff_unit, ev_core):
                        _record_fail(
                            "unit_mismatch",
                            f"单位不匹配：单元格「{col_hdr} × {row_lbl} = {cell}」与声明单位 {eff_unit} 不符",
                            exact_cell_bound=True,
                            evidence_core=ev_core,
                            evidence_notes=ev_core,
                            cell_trace=ct,
                        )
                        continue
                    return {
                        "status": "pass",
                        "detail": f"精确单元格[{col_hdr} × {row_lbl}] · {cell}",
                        "evidence_core": ev_core,
                        "evidence_notes": ev_core,
                        "exact_cell_bound": True,
                        "cell_trace": ct,
                    }

                for oc in range(1, len(row)):
                    if oc != c_idx and _match_value_in_cell(val, row[oc], unit="") == "exact":
                        ohdr = headers[oc] if oc < len(headers) else f"列{oc}"
                        _record_fail(
                            "subject_mismatch",
                            f"列主体不匹配：声明「{subj} · {pred} = {val_disp}」，该值实际归属同表「{ohdr} × {row_lbl} = {row[oc]}」",
                            exact_cell_bound=True,
                            evidence_core=ev_core,
                            evidence_notes=ev_core,
                            cell_trace=_build_cell_trace(
                                headers,
                                rows,
                                table_index=tbl_idx,
                                target_row=r_idx,
                                target_col=c_idx,
                                actual_row=r_idx,
                                actual_col=oc,
                            ),
                        )
                        break
                else:
                    found_other_attr = None
                    for or_idx, orow in enumerate(rows):
                        if or_idx != r_idx and c_idx < len(orow):
                            if _match_value_in_cell(val, orow[c_idx], unit="") == "exact":
                                found_other_attr = or_idx
                                break
                    if found_other_attr is not None:
                        _record_fail(
                            "column_mismatch",
                            f"属性不匹配：声明「{subj} · {pred} = {val_disp}」，该值位于同主体其他维度「{rows[found_other_attr][0]} = {rows[found_other_attr][c_idx]}」",
                            exact_cell_bound=True,
                            evidence_core=ev_core,
                            evidence_notes=ev_core,
                            cell_trace=_build_cell_trace(
                                headers,
                                rows,
                                table_index=tbl_idx,
                                target_row=r_idx,
                                target_col=c_idx,
                                actual_row=found_other_attr,
                                actual_col=c_idx,
                            ),
                        )
                    elif m_cell == "boundary_mismatch":
                        _record_fail(
                            "numeric_boundary_mismatch",
                            f"数值边界不匹配：声明「{subj} · {pred} = {val_disp}」，目标单元格实际为「{cell}」",
                            exact_cell_bound=True,
                            evidence_core=ev_core,
                            evidence_notes=ev_core,
                            cell_trace=_build_cell_trace(
                                headers, rows, table_index=tbl_idx, target_row=r_idx, target_col=c_idx
                            ),
                        )
                    else:
                        _record_fail(
                            "value_ungrounded",
                            f"单元格值不符：目标单元格「{col_hdr} × {row_lbl}」为「{cell}」，未找到声明值 {val_disp}",
                            exact_cell_bound=True,
                            evidence_core=ev_core,
                            evidence_notes=ev_core,
                            cell_trace=_build_cell_trace(
                                headers, rows, table_index=tbl_idx, target_row=r_idx, target_col=c_idx
                            ),
                        )
                continue

        # --- Mode 3: Single-Axis Scoped Match ---
        prefer_row_axis = bool(subj_rows) and (not subj_cols or subj_row_tier <= subj_col_tier)
        axis_order: list[str] = []
        if prefer_row_axis:
            axis_order.append("row")
            if subj_cols:
                axis_order.append("col")
        else:
            if subj_cols:
                axis_order.append("col")
            if subj_rows:
                axis_order.append("row")

        handled_single_axis = False
        for axis in axis_order:
            if axis == "row":
                handled_single_axis = True
                candidate_cols = pred_cols if pred_cols else list(range(1, len(headers)))
                matched_in_subj_row = False
                for r_idx in subj_rows:
                    row = rows[r_idx]
                    for c_idx in candidate_cols:
                        if c_idx >= len(row):
                            continue
                        cell = row[c_idx]
                        col_hdr = headers[c_idx] if c_idx < len(headers) else ""
                        ev_core = f"{cell} {col_hdr}"
                        ev_notes = f"{ev_core} {_row_remarks_text(headers, row, c_idx)}".strip()
                        m_cell = _match_value_in_cell(val, cell, unit=eff_unit)
                        if m_cell in ("exact", "zero_clause"):
                            ct = _build_cell_trace(
                                headers, rows, table_index=tbl_idx, target_row=r_idx, target_col=c_idx
                            )
                            if not _predicate_compatible_with_cell(
                                pred, col_hdr, cell, row=row, headers=headers, col_idx=c_idx
                            ):
                                _record_fail(
                                    "column_mismatch",
                                    f"列语义不匹配：声明「{subj} · {pred} = {val_disp}」与目标列「{col_hdr}: {cell}」计费/属性语义冲突",
                                    exact_cell_bound=True,
                                    evidence_core=ev_core,
                                    evidence_notes=ev_notes,
                                    cell_trace=ct,
                                )
                                continue
                            matched_in_subj_row = True
                            if not _verify_unit_compatibility(eff_unit, ev_core):
                                _record_fail(
                                    "unit_mismatch",
                                    f"单位不匹配：单元格「{row[0]} × {col_hdr} = {cell}」与声明单位 {eff_unit} 不符",
                                    evidence_core=ev_core,
                                    evidence_notes=ev_notes,
                                    cell_trace=ct,
                                )
                                continue
                            return {
                                "status": "pass",
                                "detail": f"表行[{row[0]} × {col_hdr}] · {cell}",
                                "evidence_core": ev_core,
                                "evidence_notes": ev_notes,
                                "exact_cell_bound": False,
                                "cell_trace": ct,
                            }
                        if m_cell == "boundary_mismatch":
                            _record_fail(
                                "numeric_boundary_mismatch",
                                f"数值边界不匹配：声明「{subj} = {val_disp}」，单元格「{row[0]} × {col_hdr}」实际为「{cell}」",
                                evidence_core=ev_core,
                                evidence_notes=ev_notes,
                                cell_trace=_build_cell_trace(
                                    headers, rows, table_index=tbl_idx, target_row=r_idx, target_col=c_idx
                                ),
                            )
                    if not matched_in_subj_row and pred_cols:
                        for oc in range(1, len(row)):
                            if oc not in pred_cols and _match_value_in_cell(val, row[oc], unit="") == "exact":
                                ohdr = headers[oc] if oc < len(headers) else f"列{oc}"
                                _record_fail(
                                    "column_mismatch",
                                    f"列不匹配：声明「{subj} · {pred} = {val_disp}」，该值位于同行其他列「{ohdr} = {row[oc]}」",
                                    cell_trace=_build_cell_trace(
                                        headers,
                                        rows,
                                        table_index=tbl_idx,
                                        target_row=r_idx,
                                        target_col=pred_cols[0],
                                        actual_row=r_idx,
                                        actual_col=oc,
                                    ),
                                )
                                break
                if not matched_in_subj_row:
                    for or_idx, orow in enumerate(rows):
                        if or_idx in subj_rows:
                            continue
                        for oc in candidate_cols:
                            if oc < len(orow) and _match_value_in_cell(val, orow[oc], unit="") == "exact":
                                ohdr = headers[oc] if oc < len(headers) else f"列{oc}"
                                _record_fail(
                                    "subject_mismatch",
                                    f"主体不匹配：声明「{subj} = {val_disp}」，但该值实际归属「{orow[0]} × {ohdr} = {orow[oc]}」",
                                    cell_trace=_build_cell_trace(
                                        headers,
                                        rows,
                                        table_index=tbl_idx,
                                        target_row=subj_rows[0],
                                        target_col=oc,
                                        actual_row=or_idx,
                                        actual_col=oc,
                                    ),
                                )
                                break
                break

            if axis == "col":
                handled_single_axis = True
                candidate_rows = pred_rows if pred_rows else list(range(len(rows)))
                matched_in_subj_col = False
                for r_idx in candidate_rows:
                    row = rows[r_idx]
                    for c_idx in subj_cols:
                        if c_idx >= len(row):
                            continue
                        cell = row[c_idx]
                        ev_core = f"{cell} {row[0]} {headers[c_idx]}"
                        m_cell = _match_value_in_cell(val, cell, unit=eff_unit)
                        if m_cell in ("exact", "zero_clause"):
                            ct = _build_cell_trace(
                                headers, rows, table_index=tbl_idx, target_row=r_idx, target_col=c_idx
                            )
                            matched_in_subj_col = True
                            if not _verify_unit_compatibility(eff_unit, ev_core):
                                _record_fail(
                                    "unit_mismatch",
                                    f"单位不匹配：表列[{headers[c_idx]}] 单元格「{cell}」与声明单位 {eff_unit} 不符",
                                    evidence_core=ev_core,
                                    evidence_notes=ev_core,
                                    cell_trace=ct,
                                )
                                continue
                            return {
                                "status": "pass",
                                "detail": f"表列[{headers[c_idx]}] · {' | '.join(row)[:85]}",
                                "evidence_core": ev_core,
                                "evidence_notes": ev_core,
                                "exact_cell_bound": False,
                                "cell_trace": ct,
                            }
                        if m_cell == "boundary_mismatch":
                            _record_fail(
                                "numeric_boundary_mismatch",
                                f"数值边界不匹配：声明「{subj} = {val_disp}」，表列[{headers[c_idx]}]单元格为「{cell}」",
                                evidence_core=ev_core,
                                evidence_notes=ev_core,
                                cell_trace=_build_cell_trace(
                                    headers, rows, table_index=tbl_idx, target_row=r_idx, target_col=c_idx
                                ),
                            )
                if not matched_in_subj_col:
                    for r_idx in candidate_rows:
                        row = rows[r_idx]
                        for oc in range(1, len(row)):
                            if oc in subj_cols:
                                continue
                            if _match_value_in_cell(val, row[oc], unit="") == "exact":
                                ohdr = headers[oc] if oc < len(headers) else f"列{oc}"
                                _record_fail(
                                    "subject_mismatch",
                                    f"列主体不匹配：声明列「{subj} = {val_disp}」，该值实际位于「{ohdr}」列（行：{' | '.join(row)[:80]}）",
                                    cell_trace=_build_cell_trace(
                                        headers,
                                        rows,
                                        table_index=tbl_idx,
                                        target_row=r_idx,
                                        target_col=subj_cols[0],
                                        actual_row=r_idx,
                                        actual_col=oc,
                                    ),
                                )
                                break
                break

        if handled_single_axis:
            continue

        # --- Mode 3C: Subject did not match any row key or header in this table ---
        if not subj.strip():
            candidate_cols = pred_cols if pred_cols else list(range(len(headers)))
            for r_idx, row in enumerate(rows):
                for c_idx in candidate_cols:
                    if c_idx >= len(row):
                        continue
                    cell = row[c_idx]
                    col_hdr = headers[c_idx] if c_idx < len(headers) else ""
                    ev_core = f"{cell} {col_hdr}"
                    ev_notes = f"{ev_core} {_row_remarks_text(headers, row, c_idx)}".strip()
                    m_cell = _match_value_in_cell(val, cell, unit=eff_unit)
                    if m_cell in ("exact", "zero_clause"):
                        ct = _build_cell_trace(
                            headers, rows, table_index=tbl_idx, target_row=r_idx, target_col=c_idx
                        )
                        if not _verify_unit_compatibility(eff_unit, ev_core):
                            _record_fail(
                                "unit_mismatch",
                                f"单位不匹配：单元格「{col_hdr} = {cell}」与声明单位 {eff_unit} 不符",
                                evidence_core=ev_core,
                                evidence_notes=ev_notes,
                                cell_trace=ct,
                            )
                            continue
                        return {
                            "status": "pass",
                            "detail": f"表单元格[{col_hdr}] · {cell}",
                            "evidence_core": ev_core,
                            "evidence_notes": ev_notes,
                            "exact_cell_bound": False,
                            "cell_trace": ct,
                        }
                    if m_cell == "boundary_mismatch":
                        _record_fail(
                            "numeric_boundary_mismatch",
                            f"数值边界不匹配：声明值 {val_disp} 为单元格「{cell}」的数字子串",
                            cell_trace=_build_cell_trace(
                                headers, rows, table_index=tbl_idx, target_row=r_idx, target_col=c_idx
                            ),
                        )
        elif subj_cohort is not None:
            for r_idx, row in enumerate(rows):
                row_cohort = _extract_cohort_entity(row[0] if row else "", cohorts=active_cohorts)
                if row_cohort and row_cohort[0] == subj_cohort[0] and row_cohort[1] != subj_cohort[1]:
                    for oc in range(1, len(row)):
                        if _match_value_in_cell(val, row[oc], unit="") == "exact":
                            _record_fail(
                                "subject_mismatch",
                                f"主体不匹配：声明「{subj} = {val_disp}」，但原文归属行是「{' | '.join(row)[:80]}」",
                                cell_trace=_build_cell_trace(
                                    headers, rows, table_index=tbl_idx, actual_row=r_idx, actual_col=oc
                                ),
                            )
                            break

    return best_fail
