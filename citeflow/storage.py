"""SQLite trace, Bad Case feedback & HITL Claim Review store (Schema v3 with v1->v2->v3 auto-migration)."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

import yaml

from citeflow.evidence_security import redact_pii_for_external_llm

SCHEMA_VERSION = 3

VALID_REVIEW_RESOLUTIONS: frozenset[str] = frozenset({
    "approved",
    "corrected",
    "rejected",
    "needs_policy_update",
})


class SchemaVersionError(RuntimeError):
    """Raised when the SQLite database schema version is newer or incompatible."""


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS query_traces (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    query TEXT NOT NULL,
    pipeline_mode TEXT NOT NULL,
    decision TEXT NOT NULL DEFAULT 'answer',
    requested_provider TEXT NOT NULL DEFAULT 'extractive',
    actual_provider TEXT NOT NULL DEFAULT 'extractive',
    llm_provider TEXT NOT NULL DEFAULT 'extractive',
    fallback_used INTEGER NOT NULL DEFAULT 0,
    abstained INTEGER NOT NULL DEFAULT 0,
    blocked INTEGER NOT NULL DEFAULT 0,
    top_score REAL,
    citation_precision REAL,
    attribution_accuracy REAL,
    claim_audit_passed INTEGER NOT NULL DEFAULT 1,
    latency_ms REAL NOT NULL,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    answer TEXT NOT NULL,
    steps_json TEXT NOT NULL,
    citations_json TEXT NOT NULL,
    claims_json TEXT NOT NULL DEFAULT '{}',
    security_json TEXT NOT NULL DEFAULT '{}',
    hits_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bad_case_feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    label TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (trace_id) REFERENCES query_traces(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS claim_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id INTEGER NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    created_at TEXT NOT NULL,
    reviewer TEXT NOT NULL DEFAULT 'anonymous',
    claim_index INTEGER NOT NULL DEFAULT 0,
    original_verdict TEXT NOT NULL DEFAULT 'needs_review',
    resolution TEXT NOT NULL,
    corrected_value TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (trace_id) REFERENCES query_traces(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_traces_tenant_created ON query_traces(tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_feedback_trace ON bad_case_feedback(trace_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_reviews_tenant_created ON claim_reviews(tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_reviews_trace ON claim_reviews(trace_id, id DESC);
"""


class TraceStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_and_verify_schema()

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        with contextlib.closing(conn):
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA foreign_keys=ON")
            with conn:
                yield conn

    def _init_and_verify_schema(self) -> None:
        with self._connect() as conn:
            has_meta = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='meta'"
            ).fetchone()
            existing_ver: int | None = None
            if has_meta:
                row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                if row:
                    existing_ver = int(row["value"])
                    if existing_ver > SCHEMA_VERSION:
                        raise SchemaVersionError(
                            f"数据库 schema_version={existing_ver} 高于当前代码支持版本 {SCHEMA_VERSION}"
                        )
                    if existing_ver < 2:
                        # Clean migration from v1 -> v2 adding audit columns
                        existing_cols = {
                            r["name"] for r in conn.execute("PRAGMA table_info(query_traces)").fetchall()
                        }
                        additions = [
                            ("tenant_id", "TEXT NOT NULL DEFAULT 'default'"),
                            ("decision", "TEXT NOT NULL DEFAULT 'answer'"),
                            ("requested_provider", "TEXT NOT NULL DEFAULT 'extractive'"),
                            ("actual_provider", "TEXT NOT NULL DEFAULT 'extractive'"),
                            ("fallback_used", "INTEGER NOT NULL DEFAULT 0"),
                            ("attribution_accuracy", "REAL"),
                            ("claim_audit_passed", "INTEGER NOT NULL DEFAULT 1"),
                            ("claims_json", "TEXT NOT NULL DEFAULT '{}'"),
                            ("security_json", "TEXT NOT NULL DEFAULT '{}'"),
                        ]
                        for col, ddl in additions:
                            if col not in existing_cols:
                                conn.execute(f"ALTER TABLE query_traces ADD COLUMN {col} {ddl}")
            # Creates any new tables/indexes (including v2 -> v3 claim_reviews)
            conn.executescript(SCHEMA_SQL)
            if existing_ver is None:
                conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
                    (str(SCHEMA_VERSION),),
                )
            elif existing_ver < SCHEMA_VERSION:
                conn.execute(
                    "UPDATE meta SET value=? WHERE key='schema_version'",
                    (str(SCHEMA_VERSION),),
                )

    def ping(self) -> bool:
        with self._connect() as conn:
            conn.execute("SELECT 1").fetchone()
            return True

    def schema_version(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            return int(row["value"]) if row else 0

    def log_trace(self, payload: dict[str, Any], tenant_id: str = "default") -> int:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        hits = payload.get("hits") or []
        top_score = payload.get("top_score")
        if top_score is None and hits:
            top_score = hits[0].get("rerank_score") if hits[0].get("rerank_score") is not None else hits[0].get("final_score")
        claim_audit = payload.get("claim_audit") or {}

        # Scrub PII/credentials before persisting traces to disk (ZERO raw phones/IDs/API keys in query_traces!)
        safe_query, _ = redact_pii_for_external_llm(str(payload.get("query") or ""))
        safe_answer, _ = redact_pii_for_external_llm(str(payload.get("answer") or ""))
        raw_steps_json = json.dumps(payload.get("steps", []), ensure_ascii=False)
        safe_steps_json, _ = redact_pii_for_external_llm(raw_steps_json)

        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO query_traces (
                    created_at, tenant_id, query, pipeline_mode, decision,
                    requested_provider, actual_provider, llm_provider, fallback_used,
                    abstained, blocked, top_score, citation_precision, attribution_accuracy,
                    claim_audit_passed, latency_ms, total_tokens, answer,
                    steps_json, citations_json, claims_json, security_json, hits_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    tenant_id,
                    safe_query,
                    payload["pipeline_mode"],
                    payload.get("decision", "answer"),
                    payload.get("requested_provider", "extractive"),
                    payload.get("actual_provider", payload.get("llm_provider", "extractive")),
                    payload.get("actual_provider", payload.get("llm_provider", "extractive")),
                    1 if payload.get("fallback_used") else 0,
                    1 if payload.get("abstained") else 0,
                    1 if payload.get("blocked") else 0,
                    top_score,
                    payload.get("citation_precision"),
                    payload.get("attribution_accuracy"),
                    1 if claim_audit.get("all_passed", True) else 0,
                    float(payload.get("latency_ms", 0.0)),
                    int(payload.get("total_tokens", 0)),
                    safe_answer,
                    safe_steps_json,
                    json.dumps(payload.get("citations", []), ensure_ascii=False),
                    json.dumps(claim_audit, ensure_ascii=False),
                    json.dumps(payload.get("security_audit", {}), ensure_ascii=False),
                    json.dumps(hits, ensure_ascii=False),
                ),
            )
            return int(cur.lastrowid)

    def get_trace(self, trace_id: int, tenant_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM query_traces WHERE id = ? AND tenant_id = ?",
                (trace_id, tenant_id),
            ).fetchone()
            return dict(row) if row else None

    def add_feedback(
        self,
        trace_id: int,
        label: str,
        note: str = "",
        tenant_id: str | None = None,
    ) -> int:
        allowed = {"good", "retrieval_miss", "hallucination", "wrong_abstain", "wrong_clarify", "formatting"}
        if label not in allowed:
            raise ValueError(f"Invalid feedback label: {label}")
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._connect() as conn:
            if tenant_id is not None:
                owner = conn.execute(
                    "SELECT id FROM query_traces WHERE id = ? AND tenant_id = ?",
                    (trace_id, tenant_id),
                ).fetchone()
                if owner is None:
                    raise LookupError(f"Trace {trace_id} not found for tenant")
            cur = conn.execute(
                "INSERT INTO bad_case_feedback (trace_id, created_at, label, note) VALUES (?, ?, ?, ?)",
                (trace_id, now, label, note.strip()),
            )
            return int(cur.lastrowid)

    def add_claim_review(
        self,
        *,
        trace_id: int,
        tenant_id: str,
        reviewer: str,
        claim_index: int = 0,
        original_verdict: str = "needs_review",
        resolution: str,
        corrected_value: str = "",
        note: str = "",
    ) -> int:
        if resolution not in VALID_REVIEW_RESOLUTIONS:
            raise ValueError(
                f"Invalid review resolution: {resolution}. Allowed: {sorted(VALID_REVIEW_RESOLUTIONS)}"
            )
        if claim_index < 0:
            raise ValueError("claim_index must be >= 0")
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._connect() as conn:
            owner = conn.execute(
                "SELECT id FROM query_traces WHERE id = ? AND tenant_id = ?",
                (trace_id, tenant_id),
            ).fetchone()
            if owner is None:
                raise LookupError(f"Trace {trace_id} not found for tenant")
            cur = conn.execute(
                """
                INSERT INTO claim_reviews (
                    trace_id, tenant_id, created_at, reviewer, claim_index,
                    original_verdict, resolution, corrected_value, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trace_id,
                    tenant_id,
                    now,
                    reviewer.strip() or "anonymous",
                    int(claim_index),
                    original_verdict.strip() or "needs_review",
                    resolution,
                    str(corrected_value or "").strip(),
                    str(note or "").strip(),
                ),
            )
            return int(cur.lastrowid)

    def list_claim_reviews(
        self,
        tenant_id: str = "default",
        limit: int = 50,
        resolution: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["r.tenant_id = ?"]
        params: list[Any] = [tenant_id]
        if resolution:
            clauses.append("r.resolution = ?")
            params.append(resolution)
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT r.id, r.trace_id, r.tenant_id, r.created_at, r.reviewer,
                       r.claim_index, r.original_verdict, r.resolution,
                       r.corrected_value, r.note,
                       t.query, t.decision
                FROM claim_reviews r
                INNER JOIN query_traces t ON t.id = r.trace_id
                WHERE {' AND '.join(clauses)}
                ORDER BY r.id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def export_reviews_yaml(self, tenant_id: str = "default") -> str:
        """Export tenant's reviewed bad cases into structured YAML regression cases."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT r.id, r.trace_id, r.created_at, r.reviewer, r.claim_index,
                       r.original_verdict, r.resolution, r.corrected_value, r.note,
                       t.query, t.decision, t.answer, t.claims_json
                FROM claim_reviews r
                INNER JOIN query_traces t ON t.id = r.trace_id
                WHERE r.tenant_id = ?
                  AND r.resolution IN ('corrected', 'rejected', 'needs_policy_update')
                ORDER BY r.id ASC
                """,
                (tenant_id,),
            ).fetchall()

        cases: list[dict[str, Any]] = []
        for idx, row in enumerate(rows, 1):
            case: dict[str, Any] = {
                "id": f"HITL-{row['id']:04d}",
                "bucket": f"hitl_{row['resolution']}",
                "trace_id": int(row["trace_id"]),
                "query": row["query"],
                "expected_decision": "abstain" if row["resolution"] == "rejected" else "answer",
                "original_verdict": row["original_verdict"],
                "claim_index": int(row["claim_index"]),
                "resolution": row["resolution"],
                "reviewer": row["reviewer"],
                "reviewed_at": row["created_at"],
            }
            if row["corrected_value"]:
                case["expected_keywords"] = [row["corrected_value"]]
                case["corrected_value"] = row["corrected_value"]
            if row["note"]:
                case["review_note"] = row["note"]
            cases.append(case)

        doc = {
            "schema_version": 2,
            "dataset_name": f"CiteFlow HITL 人工复核回归用例集 (tenant={tenant_id})",
            "tenant_id": tenant_id,
            "case_count": len(cases),
            "cases": cases,
        }
        return yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)

    def list_recent_traces(self, limit: int = 20, tenant_id: str = "default") -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT t.id, t.created_at, t.query, t.pipeline_mode, t.decision,
                       t.actual_provider, t.fallback_used,
                       t.abstained, t.blocked, t.top_score, t.citation_precision,
                       t.attribution_accuracy, t.claim_audit_passed,
                       t.latency_ms, t.total_tokens,
                       (SELECT label FROM bad_case_feedback f WHERE f.trace_id = t.id ORDER BY f.id DESC LIMIT 1) AS feedback_label
                FROM query_traces t
                WHERE t.tenant_id = ?
                ORDER BY t.id DESC
                LIMIT ?
                """,
                (tenant_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def summary_stats(self, tenant_id: str = "default") -> dict[str, Any]:
        """Count only the LATEST feedback label per trace so re-labeling never double-counts."""
        with self._connect() as conn:
            total = conn.execute(
                "SELECT COUNT(*) FROM query_traces WHERE tenant_id = ?", (tenant_id,)
            ).fetchone()[0]
            bad_cases = conn.execute(
                """
                WITH latest AS (
                    SELECT f.trace_id, f.label
                    FROM bad_case_feedback f
                    INNER JOIN (
                        SELECT trace_id, MAX(id) AS max_id FROM bad_case_feedback GROUP BY trace_id
                    ) m ON f.id = m.max_id
                    INNER JOIN query_traces t ON t.id = f.trace_id
                    WHERE t.tenant_id = ?
                )
                SELECT label, COUNT(*) AS cnt FROM latest WHERE label != 'good' GROUP BY label
                """,
                (tenant_id,),
            ).fetchall()
            review_counts = conn.execute(
                "SELECT resolution, COUNT(*) AS cnt FROM claim_reviews WHERE tenant_id = ? GROUP BY resolution",
                (tenant_id,),
            ).fetchall()
            return {
                "total_queries": int(total),
                "bad_case_breakdown": {r["label"]: int(r["cnt"]) for r in bad_cases},
                "review_breakdown": {r["resolution"]: int(r["cnt"]) for r in review_counts},
            }
