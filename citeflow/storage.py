"""SQLite trace & Bad Case feedback store (Schema v2 check, real top_score, latest-feedback dedup)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 2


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

CREATE INDEX IF NOT EXISTS idx_traces_tenant_created ON query_traces(tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_feedback_trace ON bad_case_feedback(trace_id, id DESC);
"""


class TraceStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_and_verify_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_and_verify_schema(self) -> None:
        with self._connect() as conn:
            has_meta = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='meta'"
            ).fetchone()
            if has_meta:
                row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                if row:
                    ver = int(row["value"])
                    if ver > SCHEMA_VERSION:
                        raise SchemaVersionError(
                            f"数据库 schema_version={ver} 高于当前代码支持版本 {SCHEMA_VERSION}"
                        )
                    if ver < SCHEMA_VERSION:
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
                        conn.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(SCHEMA_VERSION),))
            conn.executescript(SCHEMA_SQL)
            row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if not row:
                conn.execute("INSERT INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))

    def log_trace(self, payload: dict[str, Any], tenant_id: str = "default") -> int:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        hits = payload.get("hits") or []
        top_score = payload.get("top_score")
        if top_score is None and hits:
            top_score = hits[0].get("rerank_score") if hits[0].get("rerank_score") is not None else hits[0].get("final_score")
        claim_audit = payload.get("claim_audit") or {}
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
                    payload["query"],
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
                    payload.get("answer", ""),
                    json.dumps(payload.get("steps", []), ensure_ascii=False),
                    json.dumps(payload.get("citations", []), ensure_ascii=False),
                    json.dumps(claim_audit, ensure_ascii=False),
                    json.dumps(payload.get("security_audit", {}), ensure_ascii=False),
                    json.dumps(hits, ensure_ascii=False),
                ),
            )
            return int(cur.lastrowid)

    def add_feedback(self, trace_id: int, label: str, note: str = "") -> int:
        allowed = {"good", "retrieval_miss", "hallucination", "wrong_abstain", "wrong_clarify", "formatting"}
        if label not in allowed:
            raise ValueError(f"Invalid feedback label: {label}")
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO bad_case_feedback (trace_id, created_at, label, note) VALUES (?, ?, ?, ?)",
                (trace_id, now, label, note.strip()),
            )
            return int(cur.lastrowid)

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
            return {
                "total_queries": int(total),
                "bad_case_breakdown": {r["label"]: int(r["cnt"]) for r in bad_cases},
            }
