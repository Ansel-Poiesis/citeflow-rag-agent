"""Read-only, tenant-scoped history of audited enterprise QPS expansions."""

import shutil
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from fastapi.testclient import TestClient

from citeflow.auth import BearerAuthConfig, issue_token
from citeflow.server import create_app


class QuoteHistoryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        shutil.copytree(Path(__file__).resolve().parents[1] / "data" / "corpus", root / "data" / "corpus")
        self.root = root
        self.app = create_app(root, use_lexical_stub=True)
        self.store = self.app.state.runtime["store"]
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        response = self.client.post("/api/query", json={
            "query": "云枢企业专享版扩容至80 QPS，每年需要新增多少费用？",
        })
        self.assertEqual(response.status_code, 200)
        self.audit = response.json()["claim_audit"]
        self.assertEqual(self.audit["verdict"], "pass")

    def log(self, audit, tenant="default", **kwargs):
        return self.store.log_trace({
            "pipeline_mode": "v3_agent_rerank", "query": "confidential",
            "claim_audit": audit, **kwargs,
        }, tenant_id=tenant)

    def test_all_history_original_prices_no_raw_text_or_writes(self):
        historical = deepcopy(self.audit)
        historical["claims"][1]["value"] = 12000
        historical["derivations"][0].update(inputs=[2, 12000], claimed=24000, recomputed=24000.0)
        last = self.log(historical)
        self.log(self.audit, tenant="other")
        self.log({"claims": [], "derivations": []})
        for _ in range(51):
            self.log({})
        with self.store._connect() as watcher:
            before = watcher.execute("PRAGMA data_version").fetchone()[0]
            response = self.client.get("/api/quote-history")
            self.assertEqual(before, watcher.execute("PRAGMA data_version").fetchone()[0])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"skipped": 0, "rows": [
            {"id": last, "created_at": self.store.get_trace(last, "default")["created_at"],
             "packs": 2, "unit_price": 12000, "annual_extra_cny": 24000},
            {"id": 1, "created_at": self.store.get_trace(1, "default")["created_at"],
             "packs": 3, "unit_price": 15000, "annual_extra_cny": 45000},
        ]})

    def test_skip_only_unverified_expansion_receipts(self):
        mutations = (
            lambda a: a.update(verdict="needs_review"),
            lambda a: a.update(all_passed=False),
            lambda a: a.update(passed_count=1),
            lambda a: a["claims"][0].update(subject="标准 SaaS 版"),
            lambda a: a["claims"][1].update(unit="CNY/once"),
            lambda a: a["claims"][1].update(status="fail"),
            lambda a: a["claims"][1].update(value=8000),
            lambda a: a["derivations"].clear(),
            lambda a: a["derivations"].append(a["derivations"][0]),
            lambda a: a["derivations"][0].update(inputs=[True, 15000], claimed=15000, recomputed=15000),
            lambda a: a["derivations"][0].update(recomputed=45001),
            lambda a: a["derivations"][0].update(claimed=45100, recomputed=45100),
            lambda a: a["derivations"][0].update(operation="sum"),
            lambda a: a["derivations"][0].update(unit="CNY/once"),
        )
        for mutate in mutations:
            audit = deepcopy(self.audit)
            mutate(audit)
            self.log(audit)
        self.log(self.audit, blocked=True)
        self.log(self.audit, decision="clarify")
        self.log(self.audit, abstained=True)
        self.log({"claims": [{"subject": "其他模块", "predicate": "单价"}]})
        self.log(self.audit, tenant="other", blocked=True)
        malformed = self.log({})
        with self.store._connect() as conn:
            conn.execute("UPDATE query_traces SET claims_json = ? WHERE id = ?", ('{"missing":', malformed))
        result = self.client.get("/api/quote-history").json()
        self.assertEqual(result["skipped"], len(mutations) + 3)
        self.assertEqual([row["id"] for row in result["rows"]], [1])

    def test_zero_pack_receipt_is_a_valid_quote(self):
        self.audit["derivations"][0].update(inputs=[0, 15000], claimed=0, recomputed=0.0)
        trace_id = self.log(self.audit)
        result = self.client.get("/api/quote-history").json()
        self.assertEqual(result["skipped"], 0)
        row = result["rows"][0]
        self.assertEqual((row["id"], row["packs"], row["annual_extra_cny"]), (trace_id, 0, 0))

    def test_ascii_escaped_json_in_sqlite_is_still_indexed(self):
        import json

        trace_id = self.log({})
        escaped = json.dumps(self.audit, ensure_ascii=True)
        with self.store._connect() as conn:
            conn.execute("UPDATE query_traces SET claims_json = ? WHERE id = ?", (escaped, trace_id))
        result = self.client.get("/api/quote-history").json()
        self.assertIn(trace_id, [row["id"] for row in result["rows"]])

    def test_requires_visible_pricing_and_admin_in_authenticated_mode(self):
        config = BearerAuthConfig(secret_keys={"test": b"test-quote-history-fixture-key-32"})
        app = create_app(self.root, use_lexical_stub=True, auth_mode="required", auth_config=config)
        with TestClient(app) as client:
            def get(roles, tenant="default"):
                token = issue_token(config, subject="tester", tenant_id=tenant, roles=roles)
                return client.get("/api/quote-history", headers={"Authorization": f"Bearer {token}"})

            admin = ["admin", "employee", "public"]
            self.assertEqual(client.get("/api/quote-history").status_code, 401)
            self.assertEqual(get(["employee", "public"]).status_code, 403)
            self.assertEqual(get(admin, "other").status_code, 403)
            self.assertEqual(len(get(admin).json()["rows"]), 1)
            app.state.runtime["live_policy"]["pricing"]["source_doc"] = "INACCESSIBLE"
            self.assertEqual(get(admin).status_code, 403)

        self.app.state.runtime["live_policy"].pop("pricing")
        self.assertEqual(self.client.get("/api/quote-history").status_code, 403)
