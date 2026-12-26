# Changelog

All notable changes to CiteFlow are documented in this file.

## [Unreleased] - 2026-12-26

### Added
- **Quote Sandbox & Repricing Impact (`citeflow/web/js/quotes.js`, `quote_math.js`, `quotes.css`, `GET /api/quote-history`)**: Added the 6th console view with interactive SVG step-pricing chart, 3-edition contract comparison, up to 4 pinned scenarios, read-only tenant-scoped QPS expansion receipt history (SQLite `LIKE` pre-filtered, zero raw query/doc leakage, admin + pricing-visibility gated), what-if pack repricing, and UTF-8 BOM CSV export. Verified 2,880 Python↔JS cross-check cases via `tests/check_quote_math.py`.
- **Workbench Receipt & Clarification UX (`citeflow/web/js/worksheet.js`, `workbench.js`)**: Added structured cost receipts with previous-target delta comparison, guided clarification forms, stale-input warning badge (preserving current verified results while editing), SSE early-close detection, and `eval_view.js` request-sequence race protection (`tests/check_eval_switch.py`).
- **Deterministic Business Calculators & Strict Scorer**: Expanded `policy_tools.py` to support Chinese numerals, comma-formatted decimals, same-city taxi outlays with special-client checks, actual hotel nightly outlays, and MCP mount/whitelist constraints; tightened `eval_runner.py` with numeric token boundaries, original un-repaired citation verification, and tool-status gating.

### Fixed
- **Cell Audit Precision & Table Coordinates**: Fixed escaped pipes (`\|`) and empty edge cells in Markdown table parsing, preserved original row coordinates via `cell_trace.row_indices` for clipped long tables, hardened zero-clause matching against nonzero percentage suffixes and partial fee waivers, and separated actual paid lodging derivations from integer cap rounding.
- **Retrieval Recall & Guardrail Precision**: Added context-gated `with_any` domain synonym expansions (removing redundant unconditional overrides), refined specification abstain checks to avoid false abstains on capacity/precision tokens (`128G`, `fp16`), and retained commitment prose in single-chunk SLA clauses when observed availability meets targets.
- **Console Craft & Responsive Layout**: Unified typography to `>= 1rem`, aligned `quotes.css` with main design tokens, scoped hover rules under `@media (hover: hover)`, consolidated descending responsive breakpoints, and updated official 1440×920 screenshots and engineering manuals.

### Verified
- **126/126** unit, boundary, recall, audit, and red-team tests passing (`python -m unittest discover -s tests -v`).
- **2,880/2,880** Python↔JS quote sandbox scenarios matched; Edge Playwright regression & 0px overflow verified across all 6 views at 1440 / 1024 / 390px.
- **57/57 (100.0%)** main regression and **20/20 (100.0%)** holdout under strict scorer with offline lexical stub.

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
