"""CiteFlow v3.0 modular claim-level auditing engine."""

from citeflow.audit.cohorts import (
    EXCLUSIVE_COHORTS,
    _extract_cohort_entity,
    infer_table_cohorts,
    load_exclusive_cohorts,
)
from citeflow.audit.engine import audit_citations_strict, audit_claims_and_derivations
from citeflow.audit.numeric import (
    _decimal_to_plain_str,
    _extract_numeric_tokens,
    _format_num_variants,
    _infer_unit_from_suffix,
    _is_numeric_val,
    _match_numeric_in_text,
    _match_value_in_cell,
    _nfkc,
    _norm_text,
    _numeric_tokens_equal,
    _parse_numeric_claim,
    _parse_numeric_claim_full,
    _units_conflict,
    _verify_embedded_numbers_in_prose,
    _verify_unit_compatibility,
)
from citeflow.audit.risk import (
    _audit_risk_flags,
    _extract_polarity,
    _extract_threshold_ops,
)
from citeflow.audit.table_grounder import (
    _FAILURE_PRIORITY,
    _build_cell_trace,
    _match_in_tables,
    _match_label_indices,
    _match_label_indices_tiered,
    _meaningful_tokens,
    _narrow_rows_by_subject_qualifiers,
    _parse_markdown_tables,
    _predicate_compatible_with_cell,
    _row_remarks_text,
)

__all__ = [
    "EXCLUSIVE_COHORTS",
    "load_exclusive_cohorts",
    "infer_table_cohorts",
    "audit_citations_strict",
    "audit_claims_and_derivations",
    "_build_cell_trace",
    "_match_in_tables",
    "_parse_markdown_tables",
    "_audit_risk_flags",
]
