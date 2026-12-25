# Changelog

All notable changes to CiteFlow are documented in this file.

## [3.0.0] - 2026-12-25

### Added
- **Modular Audit Engine (`citeflow/audit/`)**: Split monolithic claim audit into `numeric`, `cohorts`, `table_grounder`, `risk`, and `engine` modules while keeping `citeflow/claim_audit.py` as a 100% backward-compatible facade. Added automatic first-column cohort inference for unseen tables, structured `cell_trace` coordinates, and directional antonym risk detection.
- **Multi-Format Document CRUD & Version Diff**: Added native `.pdf`, `.docx` (horizontal merged-cell deduplication), `.xlsx`, `.csv`, `.md`, `.txt` ingestion with 1 MB streaming upload limits (`413` on >15 MB, `400` on corrupted files). Upgraded SQLite corpus store to Schema v2 with `document_versions` snapshots, `GET /api/documents/{id}/versions`, `GET /api/documents/{id}/diff`, numeric delta summaries, and automatic impacted policy rule alerts.
- **Performance & Four-Track Embeddings**: Added write-versioned in-memory vector snapshot cache in `PersistentHybridRetriever`, thread-safe Query/Rerank LRU caches, `torch.inference_mode()` + bounded concurrency semaphore, OpenAI-compatible remote `/v1/embeddings` & `/v1/rerank` adapters, optional FastEmbed ONNX backend, and 4-stage timing breakdown (`stage_timings_ms`).
- **Zero-Build Native ESM Console (`citeflow/web/`)**: Refactored into 9 native ES Modules (`index.html`, `styles.css`, `js/*.js`) with real-time SSE 5-stage progress rail, stage timing strip, Citation Cell Review Desk, HITL queue + YAML export, Version Diff dialog, and 0px mobile overflow at 390px across all 5 views.
- **Declarative Policy Packs & 5-Suite Interop**: Native `DriftRadar invariants.v1.json` hot-import + online Stage 8 `invariant_violation` blocking; `ContextMRI` PII-scrubbed JSONL trace export; 6-tool stdio MCP Server compatible with both `mcp 1.x` and `mcp 2.x` with bounded `limit` caps (100/100 `ContextMRI audit-mcp` score).
- **Slim Packaging, Unified CLI & Engineering Manuals**: Split `pyproject.toml` into slim core (~50 MB, zero PyTorch) + `[office]` / `[onnx]` / `[neural]` / `[all]` extras; added multi-stage slim Dockerfile (~300 MB), unified `citeflow` CLI (`serve`, `ingest`, `diff`, `eval`, `mcp`, `status`), and 4 engineering manuals under `docs/`.

### Verified Benchmarks
- **51/51** unit, adversarial, red-team, and engineering tests passing on Python 3.11 & 3.12 CI.
- **20/20 (100.0%)** on unseen Holdout dataset with persistent SQLite FTS5 + CUDA BGE.
- **52/57 (91.2%)** on main regression ablation (+59.6 pts over v1 baseline; 100% on tables, CLARIFY, and security).

## [2.0.0] - 2026-12-13

### Added
- Enterprise Hybrid RAG with BM25 + dense RRF + Cross-Encoder rerank, claim-level grounding, controlled CLARIFY tool calling, Zero-Trust HS256 JWT authentication, SQLite WAL+FTS5 persistent store, and indirect knowledge poisoning isolation.
