# Contributing to CiteFlow

Thank you for your interest in improving CiteFlow!

## Local Development Setup

```bash
git clone https://github.com/Ansel-Poiesis/citeflow-rag-agent.git
cd citeflow-rag-agent
pip install -e ".[dev]"
```

Run the full 51-test suite (no GPU or paid API keys required):

```bash
python -m unittest discover -s tests -v
```

Start the local workbench without local neural weights:

```bash
citeflow serve --lexical-stub
```

## Engineering Guidelines

1. **Audit & Security Invariants**: Never weaken fail-closed ACL checks, Stage 8.5 version locks, or numeric boundary checks in `citeflow/audit/`. Add a targeted regression test under `tests/` for every bug fix.
2. **Zero-Build Frontend**: Keep `citeflow/web/` free of external CDNs, npm bundlers, and `transition: all`. Verify changes in a real browser at both desktop (`1440px`) and mobile (`390px`, `0px` horizontal overflow).
3. **MCP Tool Hygiene**: Any new list/scan MCP tool in `citeflow/mcp_server.py` must expose a bounded `limit` parameter with a `truncated` flag and maintain `mcp 1.x` + `mcp 2.x` compatibility.
4. **Docs Alignment**: Update the corresponding guide under `docs/` (`ARCHITECTURE.md`, `BACKEND_API.md`, `FRONTEND_GUIDE.md`, `DEPLOYMENT_AND_OPS.md`) when adding endpoints, env vars, or schema columns.
