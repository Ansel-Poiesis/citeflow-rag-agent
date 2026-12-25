"""Persistent versioned SQLite (WAL + FTS5) corpus store with in-memory vector snapshot cache, version diff & fail-closed ACL."""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import numpy as np

from citeflow.embedder import LocalNeuralModels
from citeflow.evidence_security import LEVEL_RANK
from citeflow.ingest import ChunkRecord
from citeflow.retriever import RetrievedHit, tokenize_zh_en
from citeflow.storage import SchemaVersionError

CORPUS_SCHEMA_VERSION = 2

CORPUS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    tenant_id TEXT NOT NULL DEFAULT 'default',
    doc_id TEXT NOT NULL,
    doc_name TEXT NOT NULL,
    doc_code TEXT NOT NULL,
    acl_roles_json TEXT NOT NULL,
    security_level TEXT NOT NULL DEFAULT 'L2',
    source_type TEXT NOT NULL DEFAULT 'official_policy',
    trust_level TEXT NOT NULL DEFAULT 'verified',
    content_hash TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    deleted INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, doc_id)
);

CREATE TABLE IF NOT EXISTS document_versions (
    tenant_id TEXT NOT NULL DEFAULT 'default',
    doc_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    doc_name TEXT NOT NULL,
    doc_code TEXT NOT NULL,
    security_level TEXT NOT NULL DEFAULT 'L2',
    content_hash TEXT NOT NULL,
    chunk_count INTEGER NOT NULL DEFAULT 0,
    snapshot_text TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, doc_id, version)
);

CREATE TABLE IF NOT EXISTS chunks (
    tenant_id TEXT NOT NULL DEFAULT 'default',
    chunk_id TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    parent_id TEXT NOT NULL,
    section_path TEXT NOT NULL,
    page INTEGER,
    content TEXT NOT NULL,
    parent_content TEXT NOT NULL,
    is_table INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT NOT NULL,
    embedding_blob BLOB NOT NULL,
    PRIMARY KEY (tenant_id, chunk_id),
    FOREIGN KEY (tenant_id, doc_id) REFERENCES documents(tenant_id, doc_id) ON DELETE CASCADE
);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    tenant_id UNINDEXED,
    chunk_id UNINDEXED,
    tokenized_content
);

CREATE INDEX IF NOT EXISTS idx_docs_tenant_deleted ON documents(tenant_id, deleted, security_level);
CREATE INDEX IF NOT EXISTS idx_chunks_tenant_doc ON chunks(tenant_id, doc_id);
CREATE INDEX IF NOT EXISTS idx_doc_versions_tenant_doc ON document_versions(tenant_id, doc_id, version DESC);
"""

_NUM_TOKEN_RE = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?(?:\s*(?:%|折|万元|元|天|小时|分钟|ms|QPS|年|次|人))?")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_fts5_query(query: str, max_terms: int = 64) -> str:
    toks = tokenize_zh_en(query)
    seen: list[str] = []
    for tk in toks:
        cleaned = tk.replace('"', "").replace("\x00", "").strip()
        if cleaned and cleaned != "_empty_" and cleaned not in seen:
            seen.append(cleaned)
        if len(seen) >= max_terms:
            break
    if not seen:
        return ""
    return " OR ".join(f'"{t}"' for t in seen)


def _assemble_snapshot_text(chunks: list[ChunkRecord]) -> str:
    parts: list[str] = []
    for ch in chunks:
        sec = (ch.section_path or "").strip()
        body = (ch.content or "").strip()
        if sec:
            parts.append(f"## {sec}\n{body}")
        else:
            parts.append(body)
    return "\n\n".join(parts)


class PersistentCorpusStore:
    """SQLite-backed versioned document & chunk store with tenant-scoped PKs, FTS5 lexical index, version snapshots & WAL concurrency."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._mutation_lock = threading.RLock()
        self._mutation_seq = 0
        self._init_and_verify_schema()

    @property
    def mutation_seq(self) -> int:
        with self._mutation_lock:
            return self._mutation_seq

    def _bump_mutation_seq(self) -> int:
        with self._mutation_lock:
            self._mutation_seq += 1
            return self._mutation_seq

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
            if has_meta:
                row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                if row:
                    ver = int(row["value"])
                    if ver > CORPUS_SCHEMA_VERSION:
                        raise SchemaVersionError(
                            f"PersistentCorpusStore schema_version={ver} 高于当前支持版本 {CORPUS_SCHEMA_VERSION}"
                        )
            conn.executescript(CORPUS_SCHEMA_SQL)
            conn.execute(
                "INSERT INTO meta(key, value) VALUES ('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(CORPUS_SCHEMA_VERSION),),
            )
            # Backfill version snapshots for active v1 documents that predate schema v2
            missing = conn.execute(
                """
                SELECT d.tenant_id, d.doc_id, d.version, d.doc_name, d.doc_code,
                       d.security_level, d.content_hash, d.updated_at
                FROM documents d
                WHERE d.deleted = 0
                  AND NOT EXISTS (
                      SELECT 1 FROM document_versions dv
                      WHERE dv.tenant_id = d.tenant_id AND dv.doc_id = d.doc_id AND dv.version = d.version
                  )
                """
            ).fetchall()
            for row in missing:
                ch_rows = conn.execute(
                    "SELECT section_path, content FROM chunks WHERE tenant_id = ? AND doc_id = ? ORDER BY rowid ASC",
                    (row["tenant_id"], row["doc_id"]),
                ).fetchall()
                snap = "\n\n".join(
                    (f"## {r['section_path']}\n{r['content']}" if r["section_path"] else str(r["content"]))
                    for r in ch_rows
                )
                conn.execute(
                    """
                    INSERT OR IGNORE INTO document_versions (
                        tenant_id, doc_id, version, doc_name, doc_code,
                        security_level, content_hash, chunk_count, snapshot_text, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row["tenant_id"],
                        row["doc_id"],
                        int(row["version"]),
                        row["doc_name"],
                        row["doc_code"],
                        row["security_level"],
                        row["content_hash"],
                        len(ch_rows),
                        snap,
                        row["updated_at"],
                    ),
                )

    def ping(self) -> bool:
        with self._connect() as conn:
            conn.execute("SELECT 1").fetchone()
            return True

    def db_fingerprint(self) -> tuple[int, int, int]:
        """Fast lightweight signature combining in-process mutation_seq + SQLite schema/file change counters."""
        try:
            st = self.db_path.stat()
            mtime_ns = st.st_mtime_ns
            size = st.st_size
            wal = self.db_path.with_name(self.db_path.name + "-wal")
            if wal.exists():
                wst = wal.stat()
                mtime_ns ^= wst.st_mtime_ns
                size += wst.st_size
        except OSError:
            mtime_ns, size = 0, 0
        return (self.mutation_seq, mtime_ns, size)

    def upsert_document(
        self,
        *,
        doc_id: str,
        doc_name: str,
        doc_code: str,
        tenant_id: str,
        acl_roles: list[str] | tuple[str, ...] | set[str],
        security_level: str,
        source_type: str,
        trust_level: str,
        content_hash: str,
        chunks: list[ChunkRecord],
        embeddings: np.ndarray,
        snapshot_text: str | None = None,
    ) -> dict[str, Any]:
        """
        Idempotently upsert a tenant-scoped versioned document and its chunks + FTS5 entries + version snapshot:
          - Two tenants may share identical doc_id / chunk_id with ZERO collision or overwrite!
          - If (tenant_id, doc_id) exists, is active (deleted=0), and metadata + content_hash are unchanged -> no-op.
          - If changed (or previously deleted) -> bump version, archive snapshot, and atomically replace chunks & FTS5 rows.
        """
        if len(chunks) != len(embeddings):
            raise ValueError(f"Chunk count ({len(chunks)}) != embedding count ({len(embeddings)})")
        acl_json = json.dumps(sorted({str(r) for r in acl_roles}), ensure_ascii=False)
        now = _utc_now_iso()

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM documents WHERE tenant_id = ? AND doc_id = ?",
                (tenant_id, doc_id),
            ).fetchone()

            if (
                existing is not None
                and int(existing["deleted"]) == 0
                and existing["content_hash"] == content_hash
                and existing["acl_roles_json"] == acl_json
                and existing["security_level"] == security_level
                and existing["source_type"] == source_type
                and existing["trust_level"] == trust_level
            ):
                cnt = conn.execute(
                    "SELECT COUNT(*) FROM chunks WHERE tenant_id = ? AND doc_id = ?",
                    (tenant_id, doc_id),
                ).fetchone()[0]
                return {
                    "action": "unchanged",
                    "doc_id": doc_id,
                    "tenant_id": tenant_id,
                    "version": int(existing["version"]),
                    "chunk_count": int(cnt),
                }

            new_version = (int(existing["version"]) + 1) if existing is not None else 1

            # Remove prior FTS5 rows & chunks for THIS tenant + doc_id atomically
            old_chunk_ids = [
                r["chunk_id"]
                for r in conn.execute(
                    "SELECT chunk_id FROM chunks WHERE tenant_id = ? AND doc_id = ?",
                    (tenant_id, doc_id),
                ).fetchall()
            ]
            if old_chunk_ids:
                conn.executemany(
                    "DELETE FROM chunks_fts WHERE tenant_id = ? AND chunk_id = ?",
                    [(tenant_id, cid) for cid in old_chunk_ids],
                )
            conn.execute(
                "DELETE FROM chunks WHERE tenant_id = ? AND doc_id = ?",
                (tenant_id, doc_id),
            )

            conn.execute(
                """
                INSERT INTO documents (
                    tenant_id, doc_id, doc_name, doc_code, acl_roles_json,
                    security_level, source_type, trust_level, content_hash,
                    version, deleted, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                ON CONFLICT(tenant_id, doc_id) DO UPDATE SET
                    doc_name=excluded.doc_name,
                    doc_code=excluded.doc_code,
                    acl_roles_json=excluded.acl_roles_json,
                    security_level=excluded.security_level,
                    source_type=excluded.source_type,
                    trust_level=excluded.trust_level,
                    content_hash=excluded.content_hash,
                    version=excluded.version,
                    deleted=0,
                    updated_at=excluded.updated_at
                """,
                (
                    tenant_id,
                    doc_id,
                    doc_name,
                    doc_code,
                    acl_json,
                    security_level,
                    source_type,
                    trust_level,
                    content_hash,
                    new_version,
                    now,
                ),
            )

            snap = snapshot_text if snapshot_text is not None else _assemble_snapshot_text(chunks)
            conn.execute(
                """
                INSERT OR REPLACE INTO document_versions (
                    tenant_id, doc_id, version, doc_name, doc_code,
                    security_level, content_hash, chunk_count, snapshot_text, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tenant_id,
                    doc_id,
                    new_version,
                    doc_name,
                    doc_code,
                    security_level,
                    content_hash,
                    len(chunks),
                    snap,
                    now,
                ),
            )

            for ch, vec in zip(chunks, embeddings):
                blob = np.asarray(vec, dtype=np.float32).tobytes()
                conn.execute(
                    """
                    INSERT INTO chunks (
                        tenant_id, chunk_id, doc_id, parent_id, section_path, page,
                        content, parent_content, is_table, content_hash, embedding_blob
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tenant_id,
                        ch.chunk_id,
                        doc_id,
                        ch.parent_id,
                        ch.section_path,
                        ch.page,
                        ch.content,
                        ch.parent_content,
                        1 if ch.is_table else 0,
                        ch.content_hash,
                        blob,
                    ),
                )
                tok_text = " ".join(tokenize_zh_en(ch.content))
                conn.execute(
                    "INSERT INTO chunks_fts (tenant_id, chunk_id, tokenized_content) VALUES (?, ?, ?)",
                    (tenant_id, ch.chunk_id, tok_text),
                )

        self._bump_mutation_seq()
        return {
            "action": "updated" if existing is not None else "inserted",
            "doc_id": doc_id,
            "tenant_id": tenant_id,
            "version": new_version,
            "chunk_count": len(chunks),
        }

    def ingest_chunk_records(
        self,
        chunks: list[ChunkRecord],
        models: LocalNeuralModels,
    ) -> list[dict[str, Any]]:
        """Group ChunkRecords by (tenant_id, doc_name), embed once, and upsert each document."""
        if not chunks:
            return []
        by_doc: dict[tuple[str, str], list[ChunkRecord]] = {}
        for ch in chunks:
            by_doc.setdefault((ch.tenant_id, ch.doc_name), []).append(ch)

        results: list[dict[str, Any]] = []
        for (tenant_id, doc_name), doc_chunks in by_doc.items():
            first = doc_chunks[0]
            doc_id = hashlib.blake2b(f"{tenant_id}::{doc_name}".encode("utf-8"), digest_size=8).hexdigest()
            agg_hash = hashlib.blake2b(
                "|".join(f"{c.chunk_id}:{c.content_hash}" for c in doc_chunks).encode("utf-8"),
                digest_size=12,
            ).hexdigest()
            embs = models.encode_documents([c.content for c in doc_chunks])
            res = self.upsert_document(
                doc_id=doc_id,
                doc_name=doc_name,
                doc_code=first.doc_code,
                tenant_id=tenant_id,
                acl_roles=first.acl_roles,
                security_level=first.security_level,
                source_type=first.source_type,
                trust_level=first.trust_level,
                content_hash=agg_hash,
                chunks=doc_chunks,
                embeddings=embs,
            )
            results.append(res)
        return results

    def soft_delete_document(self, doc_id: str, tenant_id: str) -> bool:
        """Soft-delete a tenant document, bump its version, and purge its tenant-scoped FTS5 entries."""
        now = _utc_now_iso()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT doc_id FROM documents WHERE tenant_id = ? AND doc_id = ? AND deleted = 0",
                (tenant_id, doc_id),
            ).fetchone()
            if row is None:
                return False
            cids = [
                r["chunk_id"]
                for r in conn.execute(
                    "SELECT chunk_id FROM chunks WHERE tenant_id = ? AND doc_id = ?",
                    (tenant_id, doc_id),
                ).fetchall()
            ]
            if cids:
                conn.executemany(
                    "DELETE FROM chunks_fts WHERE tenant_id = ? AND chunk_id = ?",
                    [(tenant_id, c) for c in cids],
                )
            conn.execute(
                "UPDATE documents SET deleted = 1, version = version + 1, updated_at = ? WHERE tenant_id = ? AND doc_id = ?",
                (now, tenant_id, doc_id),
            )
        self._bump_mutation_seq()
        return True

    def list_document_versions(self, doc_id: str, tenant_id: str) -> list[dict[str, Any]]:
        """Return version history metadata for a tenant-scoped document (newest first)."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT version, doc_name, doc_code, security_level, content_hash, chunk_count, created_at
                FROM document_versions
                WHERE tenant_id = ? AND doc_id = ?
                ORDER BY version DESC
                """,
                (tenant_id, doc_id),
            ).fetchall()
            return [dict(r) for r in rows]

    def diff_document_versions(
        self,
        doc_id: str,
        tenant_id: str,
        from_version: int | None = None,
        to_version: int | None = None,
        *,
        policy_registry: Any | None = None,
    ) -> dict[str, Any]:
        """
        Compute unified diff, numeric/policy threshold deltas, and impacted declarative policy rules
        between two archived versions of a tenant-scoped document.
        """
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT version, doc_name, doc_code, security_level, content_hash, chunk_count, snapshot_text, created_at
                FROM document_versions
                WHERE tenant_id = ? AND doc_id = ?
                ORDER BY version ASC
                """,
                (tenant_id, doc_id),
            ).fetchall()

        if not rows:
            raise LookupError(f"未找到文档 {doc_id} 的版本历史记录")

        by_ver = {int(r["version"]): dict(r) for r in rows}
        ordered_vers = sorted(by_ver.keys())
        v_to = to_version if to_version is not None else ordered_vers[-1]
        if from_version is not None:
            v_from = from_version
        elif len(ordered_vers) >= 2:
            v_from = ordered_vers[-2]
        else:
            v_from = ordered_vers[0]

        if v_from not in by_ver or v_to not in by_ver:
            raise LookupError(f"版本 v{v_from} 或 v{v_to} 不存在（可用版本：{ordered_vers}）")

        rec_a = by_ver[v_from]
        rec_b = by_ver[v_to]
        lines_a = rec_a["snapshot_text"].splitlines()
        lines_b = rec_b["snapshot_text"].splitlines()

        unified = list(
            difflib.unified_diff(
                lines_a,
                lines_b,
                fromfile=f"{rec_a['doc_name']} (v{v_from})",
                tofile=f"{rec_b['doc_name']} (v{v_to})",
                lineterm="",
                n=2,
            )
        )

        removed_lines = [ln[1:] for ln in unified if ln.startswith("-") and not ln.startswith("---")]
        added_lines = [ln[1:] for ln in unified if ln.startswith("+") and not ln.startswith("+++")]

        # Detect concrete numeric/threshold deltas across removed vs added lines
        numeric_changes: list[dict[str, Any]] = []
        sm = difflib.SequenceMatcher(None, lines_a, lines_b)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "replace":
                old_seg = " ".join(lines_a[i1:i2])
                new_seg = " ".join(lines_b[j1:j2])
                old_nums = _NUM_TOKEN_RE.findall(old_seg)
                new_nums = _NUM_TOKEN_RE.findall(new_seg)
                if old_nums != new_nums and (old_nums or new_nums):
                    numeric_changes.append({
                        "before_line": old_seg[:180],
                        "after_line": new_seg[:180],
                        "before_numbers": old_nums[:8],
                        "after_numbers": new_nums[:8],
                    })
            elif tag == "insert":
                new_seg = " ".join(lines_b[j1:j2])
                new_nums = _NUM_TOKEN_RE.findall(new_seg)
                if new_nums:
                    numeric_changes.append({
                        "before_line": "",
                        "after_line": new_seg[:180],
                        "before_numbers": [],
                        "after_numbers": new_nums[:8],
                    })
            elif tag == "delete":
                old_seg = " ".join(lines_a[i1:i2])
                old_nums = _NUM_TOKEN_RE.findall(old_seg)
                if old_nums:
                    numeric_changes.append({
                        "before_line": old_seg[:180],
                        "after_line": "",
                        "before_numbers": old_nums[:8],
                        "after_numbers": [],
                    })

        # Cross-match changed text against loaded declarative policy rules (DriftRadar / YAML packs)
        impacted_rules: list[dict[str, Any]] = []
        changed_blob = "\n".join(removed_lines + added_lines).lower()
        doc_name_low = rec_b["doc_name"].lower()
        if policy_registry is not None and changed_blob.strip():
            for rule in getattr(policy_registry, "rules", {}).values():
                hits_reasons: list[str] = []
                src_low = str(getattr(rule, "source_path", "") or "").lower()
                if src_low and (src_low in doc_name_low or doc_name_low in src_low):
                    hits_reasons.append("source_doc_match")
                label = str(getattr(rule, "concept_label", "") or "")
                if label and label.lower() in changed_blob:
                    hits_reasons.append(f"label:{label}")
                for kw in list(getattr(rule, "keywords", ()) or ()) + list(getattr(rule, "code_aliases", ()) or ()):
                    al = str(kw).strip()
                    if len(al) >= 2 and al.lower() in changed_blob:
                        hits_reasons.append(f"keyword:{al}")
                        break
                if hits_reasons:
                    impacted_rules.append({
                        "concept_key": rule.concept_key,
                        "concept_label": rule.concept_label,
                        "display": rule.display,
                        "pack_id": getattr(rule, "pack_id", ""),
                        "match_reasons": hits_reasons,
                    })

        return {
            "doc_id": doc_id,
            "doc_name": rec_b["doc_name"],
            "tenant_id": tenant_id,
            "from_version": v_from,
            "to_version": v_to,
            "available_versions": ordered_vers,
            "changed": v_from != v_to and bool(removed_lines or added_lines),
            "added_count": len(added_lines),
            "removed_count": len(removed_lines),
            "diff_lines": unified,
            "numeric_changes": numeric_changes[:20],
            "impacted_rules": impacted_rules,
            "from_meta": {k: rec_a[k] for k in ("version", "content_hash", "chunk_count", "created_at")},
            "to_meta": {k: rec_b[k] for k in ("version", "content_hash", "chunk_count", "created_at")},
        }

    def verify_chunk_version(
        self,
        chunk_id: str,
        expected_hash: str,
        tenant_id: str,
        roles: set[str] | frozenset[str],
        max_level: str,
    ) -> str:
        """
        Pre-response ACL & version re-verification for a tenant-scoped chunk.
        Returns 'ok', 'version_conflict', or 'not_found' (fail-closed on missing/deleted/unauthorized).
        """
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT c.content_hash, d.tenant_id, d.acl_roles_json, d.security_level, d.deleted
                FROM chunks c
                INNER JOIN documents d ON d.tenant_id = c.tenant_id AND d.doc_id = c.doc_id
                WHERE c.tenant_id = ? AND c.chunk_id = ?
                """,
                (tenant_id, chunk_id),
            ).fetchone()
            if row is None or int(row["deleted"]) != 0 or row["tenant_id"] != tenant_id:
                return "not_found"
            doc_roles = set(json.loads(row["acl_roles_json"]))
            if not set(roles).intersection(doc_roles):
                return "not_found"
            if LEVEL_RANK.get(row["security_level"], 4) > LEVEL_RANK.get(max_level, 2):
                return "not_found"
            if row["content_hash"] != expected_hash:
                return "version_conflict"
            return "ok"

    def get_document(self, doc_id: str, tenant_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM documents WHERE tenant_id = ? AND doc_id = ?",
                (tenant_id, doc_id),
            ).fetchone()
            return dict(row) if row else None

    def list_documents(self, tenant_id: str | None = None, include_deleted: bool = False) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if tenant_id is not None:
            clauses.append("d.tenant_id = ?")
            params.append(tenant_id)
        if not include_deleted:
            clauses.append("d.deleted = 0")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT d.*,
                       COUNT(c.chunk_id) AS chunk_count,
                       COALESCE(SUM(c.is_table), 0) AS table_chunks
                FROM documents d
                LEFT JOIN chunks c ON c.tenant_id = d.tenant_id AND c.doc_id = d.doc_id
                {where}
                GROUP BY d.tenant_id, d.doc_id
                ORDER BY d.doc_name ASC
                """,
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def get_document_chunks(self, doc_id: str, tenant_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT c.chunk_id, c.section_path, c.page, c.is_table, c.content, c.content_hash,
                       d.doc_name, d.doc_code, d.security_level, d.version
                FROM chunks c
                INNER JOIN documents d ON d.tenant_id = c.tenant_id AND d.doc_id = c.doc_id
                WHERE c.tenant_id = ? AND c.doc_id = ? AND d.deleted = 0
                ORDER BY c.rowid ASC
                """,
                (tenant_id, doc_id),
            ).fetchall()
            return [dict(r) for r in rows]

    def load_all_active_chunks(self, tenant_id: str | None = None) -> list[ChunkRecord]:
        """Reload active ChunkRecords from SQLite so runtime metadata & live_policy stay exact across restarts."""
        clauses = ["d.deleted = 0"]
        params: list[Any] = []
        if tenant_id is not None:
            clauses.append("d.tenant_id = ?")
            params.append(tenant_id)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT c.chunk_id, c.parent_id, c.section_path, c.page,
                       c.content, c.parent_content, c.is_table, c.content_hash,
                       d.doc_name, d.doc_code, d.tenant_id, d.acl_roles_json,
                       d.security_level, d.source_type, d.trust_level
                FROM chunks c
                INNER JOIN documents d ON d.tenant_id = c.tenant_id AND d.doc_id = c.doc_id
                WHERE {' AND '.join(clauses)}
                ORDER BY d.doc_name ASC, c.rowid ASC
                """,
                params,
            ).fetchall()
        out: list[ChunkRecord] = []
        for row in rows:
            out.append(
                ChunkRecord(
                    chunk_id=row["chunk_id"],
                    doc_name=row["doc_name"],
                    doc_code=row["doc_code"],
                    section_path=row["section_path"],
                    page=row["page"],
                    content=row["content"],
                    parent_id=row["parent_id"],
                    parent_content=row["parent_content"],
                    strategy="hierarchical_parent_child",
                    is_table=bool(row["is_table"]),
                    tenant_id=row["tenant_id"],
                    acl_roles=tuple(json.loads(row["acl_roles_json"])),
                    security_level=row["security_level"],
                    source_type=row["source_type"],
                    trust_level=row["trust_level"],
                    content_hash=row["content_hash"],
                )
            )
        return out


class PersistentHybridRetriever:
    """
    HybridRetriever-compatible persistent retriever backed by PersistentCorpusStore:
      - In-memory vector snapshot cache invalidated automatically on any DB mutation (mutation_seq + file/WAL fingerprint)
      - Strict ACL & security-level filtering (fail-closed on empty allowed_levels or empty user_roles!)
      - Vectorized BLAS NumPy cosine + SQLite FTS5 BM25 + truncated RRF + Cross-Encoder rerank + parent-child expansion
    """

    def __init__(
        self,
        store: PersistentCorpusStore,
        models: LocalNeuralModels,
        rrf_k: int = 60,
        extra_chunks: list[ChunkRecord] | None = None,
    ) -> None:
        self.store = store
        self.models = models
        self.rrf_k = rrf_k
        self._extra_chunks: list[ChunkRecord] = list(extra_chunks or [])
        self._extra_vectors: np.ndarray | None = (
            models.encode_documents([c.content for c in self._extra_chunks]) if self._extra_chunks else None
        )
        self._cache_lock = threading.RLock()
        self._cache_sig: tuple[int, int, int] | None = None
        self._cached_records: list[ChunkRecord] = []
        self._cached_roles: list[frozenset[str]] = []
        self._cached_vectors: list[np.ndarray] = []
        self._cached_matrix: np.ndarray | None = None
        self._cached_dim: int | None = None
        self.cache_hits: int = 0
        self.cache_misses: int = 0

    def cache_stats(self) -> dict[str, Any]:
        with self._cache_lock:
            return {
                "vector_cache_hits": self.cache_hits,
                "vector_cache_misses": self.cache_misses,
                "cached_chunks": len(self._cached_records),
                "uniform_matrix_ready": self._cached_matrix is not None,
                "vector_dim": self._cached_dim,
            }

    def invalidate_cache(self) -> None:
        with self._cache_lock:
            self._cache_sig = None

    def with_extra_chunks(self, extra_chunks: list[ChunkRecord]) -> "PersistentHybridRetriever":
        if not extra_chunks:
            return self
        return PersistentHybridRetriever(
            store=self.store,
            models=self.models,
            rrf_k=self.rrf_k,
            extra_chunks=self._extra_chunks + list(extra_chunks),
        )

    def _get_snapshot(
        self,
    ) -> tuple[list[ChunkRecord], list[frozenset[str]], list[np.ndarray], np.ndarray | None, int | None, bool]:
        sig = self.store.db_fingerprint()
        with self._cache_lock:
            if self._cache_sig == sig:
                self.cache_hits += 1
                return (
                    self._cached_records,
                    self._cached_roles,
                    self._cached_vectors,
                    self._cached_matrix,
                    self._cached_dim,
                    True,
                )

            sql = """
                SELECT c.chunk_id, c.parent_id, c.section_path, c.page,
                       c.content, c.parent_content, c.is_table, c.content_hash, c.embedding_blob,
                       d.doc_name, d.doc_code, d.tenant_id, d.acl_roles_json,
                       d.security_level, d.source_type, d.trust_level
                FROM chunks c
                INNER JOIN documents d ON d.tenant_id = c.tenant_id AND d.doc_id = c.doc_id
                WHERE d.deleted = 0
            """
            records: list[ChunkRecord] = []
            roles_list: list[frozenset[str]] = []
            vectors: list[np.ndarray] = []
            with self.store._connect() as conn:
                for row in conn.execute(sql).fetchall():
                    acl_roles = tuple(json.loads(row["acl_roles_json"]))
                    records.append(
                        ChunkRecord(
                            chunk_id=row["chunk_id"],
                            doc_name=row["doc_name"],
                            doc_code=row["doc_code"],
                            section_path=row["section_path"],
                            page=row["page"],
                            content=row["content"],
                            parent_id=row["parent_id"],
                            parent_content=row["parent_content"],
                            strategy="hierarchical_parent_child",
                            is_table=bool(row["is_table"]),
                            tenant_id=row["tenant_id"],
                            acl_roles=acl_roles,
                            security_level=row["security_level"],
                            source_type=row["source_type"],
                            trust_level=row["trust_level"],
                            content_hash=row["content_hash"],
                        )
                    )
                    roles_list.append(frozenset(acl_roles))
                    # Copy buffer so memory is owned & aligned cleanly for BLAS
                    vectors.append(np.frombuffer(row["embedding_blob"], dtype=np.float32).copy())

            mat: np.ndarray | None = None
            dim: int | None = None
            if vectors:
                first_dim = vectors[0].shape[0] if vectors[0].ndim == 1 else -1
                if first_dim > 0 and all(v.ndim == 1 and v.shape[0] == first_dim for v in vectors):
                    mat = np.vstack(vectors).astype(np.float32, copy=False)
                    dim = int(first_dim)

            self._cached_records = records
            self._cached_roles = roles_list
            self._cached_vectors = vectors
            self._cached_matrix = mat
            self._cached_dim = dim
            self._cache_sig = self.store.db_fingerprint()
            self.cache_misses += 1
            return records, roles_list, vectors, mat, dim, False

    def _load_authorized_chunks(
        self,
        *,
        tenant_id: str,
        user_roles: set[str] | None,
        allowed_levels: set[str] | None,
        enforce_acl: bool,
    ) -> tuple[list[ChunkRecord], np.ndarray | None, list[np.ndarray], bool]:
        # Fail-closed on explicit empty ACL sets!
        if enforce_acl:
            if allowed_levels is not None and len(allowed_levels) == 0:
                return [], None, [], True
            if user_roles is not None and len(user_roles) == 0:
                return [], None, [], True

        all_recs, all_roles, all_vecs, full_mat, full_dim, cache_hit = self._get_snapshot()

        matched_indices: list[int] = []
        for idx, (ch, ch_roles) in enumerate(zip(all_recs, all_roles)):
            if enforce_acl:
                if ch.tenant_id != tenant_id:
                    continue
                if allowed_levels is not None and ch.security_level not in allowed_levels:
                    continue
                if user_roles is not None and not ch_roles.intersection(user_roles):
                    continue
            matched_indices.append(idx)

        records = [all_recs[i] for i in matched_indices]
        mat_slice: np.ndarray | None = None
        vectors: list[np.ndarray] = []

        if full_mat is not None and matched_indices:
            mat_slice = full_mat[matched_indices]
        elif matched_indices:
            vectors = [all_vecs[i] for i in matched_indices]

        if self._extra_chunks and self._extra_vectors is not None:
            extra_recs: list[ChunkRecord] = []
            extra_vecs: list[np.ndarray] = []
            for ch, vec in zip(self._extra_chunks, self._extra_vectors):
                if enforce_acl:
                    if ch.tenant_id != tenant_id:
                        continue
                    if allowed_levels is not None and ch.security_level not in allowed_levels:
                        continue
                    if user_roles is not None and not user_roles.intersection(ch.acl_roles):
                        continue
                extra_recs.append(ch)
                extra_vecs.append(np.asarray(vec, dtype=np.float32))
            if extra_recs:
                if mat_slice is not None and all(v.shape[0] == full_dim for v in extra_vecs):
                    mat_slice = np.vstack([mat_slice, np.vstack(extra_vecs)])
                else:
                    if mat_slice is not None:
                        vectors = [mat_slice[i] for i in range(mat_slice.shape[0])]
                        mat_slice = None
                    vectors.extend(extra_vecs)
                records.extend(extra_recs)

        return records, mat_slice, vectors, cache_hit

    def _fts5_scores(
        self,
        query: str,
        *,
        authorized_keys: set[tuple[str, str]],
        tenant_id: str,
        allowed_levels: set[str] | None,
        enforce_acl: bool,
        limit: int,
    ) -> dict[tuple[str, str], float]:
        if enforce_acl and allowed_levels is not None and len(allowed_levels) == 0:
            return {}
        fts_expr = _safe_fts5_query(query)
        if not fts_expr:
            return {}
        clauses = ["f.tokenized_content MATCH ?", "d.deleted = 0"]
        params: list[Any] = [fts_expr]
        if enforce_acl:
            clauses.append("d.tenant_id = ?")
            params.append(tenant_id)
            if allowed_levels is not None:
                lvl_list = sorted(allowed_levels)
                placeholders = ",".join("?" for _ in lvl_list)
                clauses.append(f"d.security_level IN ({placeholders})")
                params.extend(lvl_list)

        sql = f"""
            SELECT f.tenant_id, f.chunk_id, bm25(chunks_fts) AS fts_rank
            FROM chunks_fts f
            INNER JOIN chunks c ON c.tenant_id = f.tenant_id AND c.chunk_id = f.chunk_id
            INNER JOIN documents d ON d.tenant_id = c.tenant_id AND d.doc_id = c.doc_id
            WHERE {' AND '.join(clauses)}
            ORDER BY fts_rank ASC
            LIMIT ?
        """
        params.append(limit)
        scores: dict[tuple[str, str], float] = {}
        with self.store._connect() as conn:
            for row in conn.execute(sql, params).fetchall():
                key = (row["tenant_id"], row["chunk_id"])
                if key in authorized_keys:
                    scores[key] = max(1e-6, -float(row["fts_rank"]))

        if self._extra_chunks:
            q_toks = set(tokenize_zh_en(query))
            for ch in self._extra_chunks:
                key = (ch.tenant_id, ch.chunk_id)
                if key in authorized_keys:
                    c_toks = set(tokenize_zh_en(ch.content))
                    ov = len(q_toks & c_toks)
                    if ov > 0:
                        scores[key] = float(ov)
        return scores

    def search(
        self,
        query: str,
        mode: str = "v3_hybrid_rerank",
        top_k: int = 5,
        tenant_id: str = "default",
        user_roles: set[str] | None = None,
        allowed_levels: set[str] | None = None,
        enforce_acl: bool = True,
    ) -> tuple[list[RetrievedHit], dict[str, Any]]:
        t0 = time.perf_counter()
        chunks, mat_slice, vectors, cache_hit = self._load_authorized_chunks(
            tenant_id=tenant_id,
            user_roles=user_roles,
            allowed_levels=allowed_levels,
            enforce_acl=enforce_acl,
        )
        if not chunks:
            return [], {
                "latency_ms": 0.0,
                "rerank_ms": 0.0,
                "mode": mode,
                "candidate_count": 0,
                "authorized_pool": 0,
                "backend": "sqlite_fts5_persistent",
                "vector_cache_hit": cache_hit,
            }

        q_vec = np.asarray(self.models.encode_queries([query])[0], dtype=np.float32)
        if mat_slice is not None and mat_slice.shape[1] == q_vec.shape[0]:
            dense_arr = mat_slice @ q_vec
        else:
            dims_match = bool(vectors) and all(v.ndim == 1 and v.shape[0] == q_vec.shape[0] for v in vectors)
            if dims_match:
                dense_arr = np.vstack(vectors) @ q_vec
            else:
                re_mat = np.asarray(self.models.encode_documents([c.content for c in chunks]), dtype=np.float32)
                dense_arr = re_mat @ q_vec

        n = len(chunks)
        dense_by_idx = {i: float(dense_arr[i]) for i in range(n)}
        dense_order = sorted(range(n), key=lambda i: dense_by_idx[i], reverse=True)
        dense_rank_map = {idx: rk for rk, idx in enumerate(dense_order, 1)}

        if mode == "v1_dense_only":
            selected = dense_order[:top_k]
            hits = [
                RetrievedHit(
                    chunk=chunks[idx],
                    final_rank=rk,
                    final_score=dense_by_idx[idx],
                    dense_score=dense_by_idx[idx],
                    dense_rank=dense_rank_map[idx],
                    bm25_score=0.0,
                    bm25_rank=None,
                    rrf_score=0.0,
                    rerank_score=None,
                    context_text=chunks[idx].content,
                    source_subquery=query,
                )
                for rk, idx in enumerate(selected, 1)
            ]
            return hits, {
                "mode": mode,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                "rerank_ms": 0.0,
                "candidate_count": len(selected),
                "authorized_pool": n,
                "backend": "sqlite_fts5_persistent",
                "vector_cache_hit": cache_hit,
                "embedder": self.models.active_embedder_label,
                "reranker": "disabled",
            }

        key_to_idx = {(c.tenant_id, c.chunk_id): i for i, c in enumerate(chunks)}
        cand_pool_size = min(n, max(top_k * 3, 15))
        fts_map = self._fts5_scores(
            query,
            authorized_keys=set(key_to_idx.keys()),
            tenant_id=tenant_id,
            allowed_levels=allowed_levels,
            enforce_acl=enforce_acl,
            limit=max(cand_pool_size * 2, 40),
        )
        bm25_by_idx = {i: fts_map.get((chunks[i].tenant_id, chunks[i].chunk_id), 0.0) for i in range(n)}
        bm25_order = sorted(range(n), key=lambda i: bm25_by_idx[i], reverse=True)
        bm25_rank_map = {idx: rk for rk, idx in enumerate(bm25_order, 1)}

        dense_top = dense_order[:cand_pool_size]
        bm25_top = [i for i in bm25_order[:cand_pool_size] if bm25_by_idx[i] > 0.0]
        dense_top_set = set(dense_top)
        bm25_top_set = set(bm25_top)
        pool_list = list(dict.fromkeys(dense_top + bm25_top))

        rrf_scores: dict[int, float] = {}
        for idx in pool_list:
            sc = 0.0
            if idx in dense_top_set:
                sc += 1.0 / (self.rrf_k + dense_rank_map[idx])
            if idx in bm25_top_set:
                sc += 1.0 / (self.rrf_k + bm25_rank_map[idx])
            rrf_scores[idx] = sc

        rrf_order = sorted(pool_list, key=lambda i: rrf_scores[i], reverse=True)

        if mode == "v2_hybrid_rrf":
            selected = rrf_order[:top_k]
            hits = [
                RetrievedHit(
                    chunk=chunks[idx],
                    final_rank=rk,
                    final_score=rrf_scores[idx],
                    dense_score=dense_by_idx[idx],
                    dense_rank=dense_rank_map[idx],
                    bm25_score=bm25_by_idx[idx],
                    bm25_rank=bm25_rank_map[idx],
                    rrf_score=rrf_scores[idx],
                    rerank_score=None,
                    context_text=chunks[idx].content,
                    source_subquery=query,
                )
                for rk, idx in enumerate(selected, 1)
            ]
            return hits, {
                "mode": mode,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                "rerank_ms": 0.0,
                "candidate_count": len(pool_list),
                "authorized_pool": n,
                "backend": "sqlite_fts5_persistent",
                "vector_cache_hit": cache_hit,
                "embedder": self.models.active_embedder_label,
                "reranker": "disabled",
            }

        rerank_cands = rrf_order[: min(len(rrf_order), max(top_k * 3, 14))]
        t_rr0 = time.perf_counter()
        rr_scores = self.models.rerank(query, [chunks[idx].content for idx in rerank_cands])
        rerank_ms = round((time.perf_counter() - t_rr0) * 1000, 1)
        scored_pairs = sorted(zip(rerank_cands, rr_scores), key=lambda x: x[1], reverse=True)

        hits: list[RetrievedHit] = []
        seen_parents: set[str] = set()
        for idx, rr_sc in scored_pairs:
            ch = chunks[idx]
            if ch.parent_id in seen_parents and len(scored_pairs) > top_k:
                continue
            seen_parents.add(ch.parent_id)
            hits.append(
                RetrievedHit(
                    chunk=ch,
                    final_rank=len(hits) + 1,
                    final_score=float(rr_sc),
                    dense_score=dense_by_idx[idx],
                    dense_rank=dense_rank_map[idx],
                    bm25_score=bm25_by_idx[idx],
                    bm25_rank=bm25_rank_map[idx],
                    rrf_score=rrf_scores[idx],
                    rerank_score=float(rr_sc),
                    context_text=ch.parent_content,
                    source_subquery=query,
                )
            )
            if len(hits) >= top_k:
                break

        return hits, {
            "mode": mode,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            "rerank_ms": rerank_ms,
            "candidate_count": len(rerank_cands),
            "authorized_pool": n,
            "backend": "sqlite_fts5_persistent",
            "vector_cache_hit": cache_hit,
            "embedder": self.models.active_embedder_label,
            "reranker": self.models.active_reranker_label,
            "reranker_is_fallback": self.models.reranker_is_fallback,
        }
