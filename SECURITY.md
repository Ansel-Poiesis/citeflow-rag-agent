# Security Policy

## Supported Versions

| Version | Supported |
| --- | --- |
| `3.0.x` | Yes |
| `< 3.0` | No |

## Built-in Zero-Trust Controls

CiteFlow is designed for fail-closed enterprise operation:
- **Authentication**: Set `CITEFLOW_AUTH_MODE=required` with a >= 32-byte random `CITEFLOW_JWT_SECRET` in production. Missing, malformed, expired, revoked, or duplicate `Authorization` headers are rejected with `401`.
- **Tenant & ACL Isolation**: Composite primary keys `(tenant_id, doc_id)` and `(tenant_id, chunk_id)` isolate documents, chunks, version history, diffs, traces, and HITL reviews. Empty role or security-level sets always fail closed.
- **Pre-Response Version Lock (Stage 8.5)**: Concurrent ACL revocation or document modification during request handling aborts response delivery with HTTP `409 Conflict`.
- **Upload & Parser Safety**: Streaming 1 MB chunk reads enforce a 15 MB upload cap (`413`), filenames are sanitized against path traversal, and Office/PDF parsers strictly cap sheets/rows and close handles on error (`400`).
- **PII & Prompt Injection Hygiene**: External LLM egress runs through PII redaction; access logs and persisted traces never store raw secrets or unredacted sensitive tokens; untrusted evidence is isolated inside `<evidence_data>` delimiters.

## Reporting a Vulnerability

Please do **not** open a public issue for security vulnerabilities. Report privately via GitHub Security Advisories on this repository with reproduction steps and impact scope; we will triage and patch promptly.
