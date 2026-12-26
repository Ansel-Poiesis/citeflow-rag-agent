"""Configurable & table-inferred mutually exclusive entity cohorts."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from citeflow.audit.numeric import _is_numeric_val, _norm_text

# Built-in fallback cohorts (augmented by data/exclusive_cohorts.yaml and live table-inferred cohorts)
_BUILTIN_COHORTS: list[list[str]] = [
    ["标准saas版", "企业专享版", "私有化旗舰版"],
    ["一类城市", "二类城市", "三类城市"],
    ["轻量单卡版", "标准双卡版", "高可用集群版"],
    ["l1", "l2", "l3", "l4"],
    ["p0", "p1", "p2", "p3", "p4"],
]

_NON_ENTITY_ROW_KEYS: frozenset[str] = frozenset({
    "合计", "总计", "小计", "说明", "备注", "默认", "其他", "其它", "总计上限", "序号", "编号",
})


def load_exclusive_cohorts(path: Path | str | None = None) -> list[list[str]]:
    """Load mutually exclusive entity cohorts from data/exclusive_cohorts.yaml (repo -> packaged -> fallback)."""
    if path is not None:
        cfg_path: Path | None = Path(path)
    else:
        pkg_dir = Path(__file__).resolve().parent.parent
        candidates = (
            pkg_dir.parent / "data" / "exclusive_cohorts.yaml",
            pkg_dir / "data" / "exclusive_cohorts.yaml",
        )
        cfg_path = next((p for p in candidates if p.exists()), None)
    if cfg_path is None or not cfg_path.exists():
        return [list(c) for c in _BUILTIN_COHORTS]
    try:
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        items = raw.get("cohorts") or []
        loaded: list[list[str]] = []
        for item in items:
            ents = item.get("entities") if isinstance(item, dict) else item
            if isinstance(ents, list):
                cleaned = [_norm_text(e) for e in ents if _norm_text(e)]
                if len(cleaned) >= 2:
                    loaded.append(list(dict.fromkeys(cleaned)))
        return loaded or [list(c) for c in _BUILTIN_COHORTS]
    except Exception:
        return [list(c) for c in _BUILTIN_COHORTS]


# Module-level default cohorts (preserved for backward compatibility)
EXCLUSIVE_COHORTS: list[list[str]] = load_exclusive_cohorts()


def infer_table_cohorts(
    tables: list[tuple[list[str], list[list[str]]]],
    *,
    base_cohorts: list[list[str]] | None = None,
) -> list[list[str]]:
    """
    Auto-infer mutually exclusive entity cohorts from first-column row keys of arbitrary
    Markdown/PDF tables (e.g. 'A级战略供应商 / B级合格供应商 / C级试用供应商'), merged with
    configured cohorts so unseen enterprise documents get zero-config subject_mismatch detection.
    """
    merged: list[list[str]] = [list(c) for c in (base_cohorts if base_cohorts is not None else EXCLUSIVE_COHORTS)]
    known_sets = [set(c) for c in merged]

    for _headers, rows in tables:
        if not (2 <= len(rows) <= 16):
            continue
        raw_keys = [str(r[0]).strip() if r else "" for r in rows]
        ents: list[str] = []
        for rk in raw_keys:
            if not rk:
                continue
            # Strip bracketed qualifier annotations like "A 级战略供应商（核心）" -> keep concise primary key
            primary = re.split(r"[（(]", rk, maxsplit=1)[0].strip() or rk
            nk = _norm_text(primary)
            if not nk or len(nk) < 2 or len(nk) > 20:
                continue
            if nk in _NON_ENTITY_ROW_KEYS or _is_numeric_val(primary):
                continue
            # Skip pure numeric ranges like "50,001元至200,000元" or "≤50,000元"
            if re.match(r"^[<>≤≥~～\-0-9,.万千元天年月%至到]+$", nk):
                continue
            if nk not in ents:
                ents.append(nk)
        if len(ents) < 2:
            continue
        ent_set = set(ents)
        if any(ent_set.issubset(ks) for ks in known_sets):
            continue
        merged.append(ents)
        known_sets.append(ent_set)

    return merged


def _extract_cohort_entity(
    text: str,
    cohorts: list[list[str]] | None = None,
) -> tuple[int, str] | None:
    """Return (cohort_idx, matched_entity) preferring longest entity match."""
    nt = _norm_text(text)
    if not nt:
        return None
    active = cohorts if cohorts is not None else EXCLUSIVE_COHORTS
    best: tuple[int, int, str] | None = None
    for c_idx, cohort in enumerate(active):
        for ent in cohort:
            if ent and ent in nt:
                if best is None or len(ent) > best[0]:
                    best = (len(ent), c_idx, ent)
    if best is None:
        return None
    return best[1], best[2]
