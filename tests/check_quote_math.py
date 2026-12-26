"""Check sandbox totals against Python calculators. Run with Node.js installed."""
import itertools
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from citeflow.ingest import build_corpus_chunks, extract_live_policy_params
from citeflow.policy_tools import execute_registered_tool


def main():
    policy = extract_live_policy_params(build_corpus_chunks(ROOT / "data" / "corpus"), strict=True)
    prices = policy["pricing"]
    editions = ["标准 SaaS 版", "企业专享版", "私有化旗舰版"]
    samples = []
    expected = []
    for edition, qps, years, count, install, listed in itertools.product(
        editions, [1, 10, 11, 50, 51, 70, 71, 80, 90, 200, 201, 2000],
        [1, 2, 3, 4, 10], [0, 1, 2, 50], [False, True], [True, False]
    ):
        samples.append(dict(edition=edition, qps=qps, years=years, count=count, install=install, listed=listed))
        contract = execute_registered_tool("calc_multiyear_mcp_quote", dict(
            edition=edition, contract_years=years, custom_mcp_connectors=count, include_implementation=install,
            require_mcp_mount=bool(count), mcp_whitelisted=listed
        ), policy)
        if contract["status"] == "unsupported":
            expected.append(None)
            continue
        added = packs = 0
        if qps > prices[edition]["qps"]:
            extra = execute_registered_tool("calc_qps_expansion", dict(edition=edition, target_qps=qps), policy)
            if extra["status"] == "unsupported":
                expected.append(None)
                continue
            added = extra["result"]["annual_extra_cny"]
            packs = extra["result"]["packs_needed"]
        expected.append([contract["result"]["grand_total_cny"] + added * years, added, packs])

    js = """
      import {readFileSync} from 'node:fs';
      import assert from 'node:assert/strict';
      const {prices, samples} = JSON.parse(readFileSync(0,'utf8'));
      const code = readFileSync('citeflow/web/js/quote_math.js');
      const {project, reprice, validPolicy} = await import('data:text/javascript;base64,' + code.toString('base64'));
      assert.ok(validPolicy(prices));
      assert.ok(!validPolicy({...prices,qps_pack_unit:0}));
      assert.throws(()=>project(prices,{...samples[0],years:1.5}));
      const row = {packs:3,unit_price:13000,annual_extra_cny:39000};
      assert.equal(reprice(row,18000).change,15000);
      assert.equal(reprice(row,10000).change,-9000);
      assert.equal(reprice(row,13000).change,0);
      assert.throws(()=>reprice({...row,annual_extra_cny:40000},18000));
      assert.equal(row.annual_extra_cny,39000);
      console.log(JSON.stringify(samples.map(x=>{
        const r=project(prices,x);
        return r.reason ? null : [r.total,r.added,r.packs];
      })));
    """
    out = subprocess.run(
        ["node", "--input-type=module", "-e", js], cwd=ROOT, check=True,
        input=json.dumps(dict(prices=prices, samples=samples)), text=True, capture_output=True,
    )
    actual = json.loads(out.stdout)
    assert len(actual) == len(expected)
    for sample, want, got in zip(samples, expected, actual):
        assert want == got, (sample, want, got)
    print(f"{len(samples)} cases matched: {len(samples)-expected.count(None)} totals, {expected.count(None)} unavailable")


if __name__ == "__main__":
    main()
