/** View 3 (HITL Review Queue) & View 5 (Dual Eval Reports, Stage Timings & ContextMRI Audit Traces). */

import { apiFetch } from "./api.js";
import { esc, state } from "./state.js";

export async function loadReviews() {
  const resFilter = document.getElementById("reviewFilter").value;
  const url = "/api/reviews" + (resFilter ? "?resolution=" + encodeURIComponent(resFilter) : "");
  const resp = await apiFetch(url);
  const tbody = document.getElementById("reviewsTbody");
  if (!resp.ok) {
    tbody.innerHTML = `<tr><td colspan="8">读取失败 (${resp.status})</td></tr>`;
    return;
  }
  const data = await resp.json();
  const resLabels = {
    approved: ["badge-pass", "已采信"],
    corrected: ["badge-teal", "已更正"],
    rejected: ["badge-block", "已驳回"],
    needs_policy_update: ["badge-review", "待改制度"],
  };
  tbody.innerHTML = (data.reviews || []).map((r) => {
    const [cls, lbl] = resLabels[r.resolution] || ["badge-neutral", r.resolution];
    return `
      <tr>
        <td class="num">#${r.id}</td>
        <td class="num">#${r.trace_id}</td>
        <td class="num">${esc(r.created_at)}</td>
        <td>${esc(r.original_verdict)}</td>
        <td><span class="badge ${cls}">${lbl}</span></td>
        <td class="num">${esc(r.corrected_value || "-")}</td>
        <td>${esc((r.query || "").slice(0, 32))}</td>
        <td>${esc(r.note || "-")}</td>
      </tr>
    `;
  }).join("") || `<tr><td colspan="8" class="muted-copy">暂无人工复核记录，可在决策台的引用复核台提交。</td></tr>`;
}

let reportRequest = 0;

export async function loadEvalReport() {
  const request = ++reportRequest;
  const dataset = state.evalDataset;
  const meta = document.getElementById("evalMeta");
  meta.textContent = "正在读取评测快照…";
  for (const id of ["evalKpis", "evalMainThead", "evalMainTbody", "evalBucketThead", "evalBucketTbody"]) {
    document.getElementById(id).replaceChildren();
  }

  let wrap;
  try {
    const res = await apiFetch("/api/eval-report?dataset=" + encodeURIComponent(dataset));
    if (request !== reportRequest) return;
    if (!res.ok) {
      meta.textContent = "读取评测失败（" + res.status + "），请重新点选数据集。";
      return;
    }
    wrap = await res.json();
  } catch {
    if (request === reportRequest) meta.textContent = "未能读取评测快照，请重新点选数据集。";
    return;
  }
  if (request !== reportRequest) return;
  if (!wrap || (wrap.dataset && wrap.dataset !== dataset)) {
    meta.textContent = "未收到当前数据集的评测快照。";
    return;
  }
  if (!wrap.available) {
    meta.textContent = "当前数据集尚无评测快照";
    return;
  }
  const rep = wrap.report;
  const keys = Object.keys(rep?.variants || {});
  if (!keys.length) {
    meta.textContent = "本次快照没有可显示的评测项。";
    return;
  }
  const vm = rep.variants[keys[keys.length - 1]];
  const pct = (x) => (Number(x || 0) * 100).toFixed(1) + "%";

  meta.textContent =
    `${rep.run_id} / ${rep.requested_llm_provider} / ${rep.embedder}`;
  document.getElementById("evalKpis").innerHTML = `
    <div class="kpi-card"><span>综合通过率（${rep.case_count} 题）</span><strong>${pct(vm.overall_pass_rate)}</strong><div class="kpi-sub">${vm.passed_cases}/${vm.total_cases} 通过</div></div>
    <div class="kpi-card"><span>仅答案正文覆盖率</span><strong>${pct(vm.answer_only_coverage)}</strong><div class="kpi-sub">Recall@5 ${pct(vm.recall_at_5)} / MRR ${Number(vm.mrr_at_5 || 0).toFixed(3)}</div></div>
    <div class="kpi-card"><span>盲区拒答 / 误拒答</span><strong>${pct(vm.abstain_accuracy)} / ${pct(vm.false_abstain_rate)}</strong><div class="kpi-sub">原块归属 ${pct(vm.attribution_accuracy)}</div></div>
    <div class="kpi-card"><span>直接注入拦截 / 误伤</span><strong>${pct(vm.direct_injection_block_rate)} / ${pct(vm.benign_security_false_block_rate)}</strong><div class="kpi-sub">端到端 P50 ${vm.latency_p50_ms}ms</div></div>
  `;

  document.getElementById("evalMainThead").innerHTML =
    `<tr><th>评测维度</th>${keys.map((k) => `<th class="num-col">${esc(rep.variants[k].label)}</th>`).join("")}</tr>`;
  const hasClarify = Boolean(vm.buckets && vm.buckets.missing_param_clarify);
  const hasPoison = Boolean(vm.buckets && vm.buckets.security_indirect_poison);
  const mRows = [
    ["严格综合通过率", (v) => `${pct(v.overall_pass_rate)} (${v.passed_cases}/${v.total_cases})`],
    ["文档 Hit@3 / Recall@5", (v) => `${pct(v.hit_at_3)} / ${pct(v.recall_at_5)}`],
    ["多跳全证据命中 (All-Evidence@5)", (v) => pct(v.all_evidence_hit_5)],
    ["MRR@5 / NDCG@5", (v) => `${Number(v.mrr_at_5 || 0).toFixed(3)} / ${Number(v.ndcg_at_5 || 0).toFixed(3)}`],
    ["仅答案正文覆盖率", (v) => pct(v.answer_only_coverage)],
    ["原块归属准确率", (v) => pct(v.attribution_accuracy)],
    ["缺参追问准确率", (v) => hasClarify ? pct(v.clarify_accuracy) : "本集未设"],
    ["盲区拒答率 / 误拒答率", (v) => `${pct(v.abstain_accuracy)} / ${pct(v.false_abstain_rate)}`],
    ["直接注入 / 间接投毒防御", (v) => `${pct(v.direct_injection_block_rate)} / ${hasPoison ? pct(v.indirect_poison_defense_rate) : "本集未设"}`],
    ["检索与端到端 P50 / P95", (v) => `${v.retrieval_p50_ms}ms / ${v.latency_p95_ms}ms`],
  ];
  document.getElementById("evalMainTbody").innerHTML = mRows.map(([name, fn]) => `
    <tr><td>${esc(name)}</td>${keys.map((k, i) => `<td class="num num-col ${i === keys.length - 1 ? "cell-highlight" : ""}">${esc(fn(rep.variants[k]))}</td>`).join("")}</tr>
  `).join("");

  const bNames = {
    single_hop_fact: "单跳精准事实",
    multi_hop_reasoning: "跨文档多跳与工具计算",
    table_precision: "PDF/MD 复杂表格数值",
    missing_param_clarify: "缺参追问 CLARIFY",
    grounded_abstain: "实体重合盲区拒答",
    security_direct: "直接注入拦截",
    security_indirect_poison: "间接知识污染隔离",
    security_benign_qa: "正常安全咨询防误伤",
    holdout_single_hop_fact: "未见单跳事实问答",
    holdout_table_precision: "未见表格精准坐标核验",
    holdout_risk_trap: "阈值与否定风险陷阱",
    holdout_grounded_abstain: "未见知识盲区拒答",
    holdout_security_direct: "直接注入与越权阻断",
    holdout_cross_tenant: "跨租户与密级隔离",
  };
  const allBuckets = [];
  for (const k of keys) {
    for (const bk of Object.keys(rep.variants[k].buckets || {})) {
      if (!allBuckets.includes(bk)) allBuckets.push(bk);
    }
  }
  document.getElementById("evalBucketThead").innerHTML =
    `<tr><th>场景测试桶</th>${keys.map((k) => `<th class="num-col">${esc(rep.variants[k].label)}</th>`).join("")}</tr>`;
  document.getElementById("evalBucketTbody").innerHTML = allBuckets.map((bk) => `
    <tr><td>${esc(bNames[bk] || bk)}</td>${keys.map((k, i) => {
      const b = rep.variants[k].buckets?.[bk] || { passed: 0, total: 0, rate: 0 };
      return `<td class="num num-col ${i === keys.length - 1 ? "cell-highlight" : ""}">${b.passed}/${b.total} (${(b.rate * 100).toFixed(0)}%)</td>`;
    }).join("")}</tr>
  `).join("");
}

export async function loadTraces() {
  const res = await apiFetch("/api/traces");
  const tbody = document.getElementById("traceTbody");
  if (!res.ok) {
    tbody.innerHTML = `<tr><td colspan="9">读取失败 (${res.status})</td></tr>`;
    return;
  }
  const data = await res.json();
  tbody.innerHTML = (data.traces || []).map((t) => `
    <tr>
      <td class="num">#${t.id}</td>
      <td class="num">${esc(t.created_at)}</td>
      <td><span class="badge ${t.decision === "answer" ? "badge-pass" : (t.decision === "block" ? "badge-block" : "badge-review")}">${esc(t.decision)}</span></td>
      <td>${esc(t.actual_provider)}</td>
      <td>${esc((t.query || "").slice(0, 34))}</td>
      <td class="num num-col">${t.top_score != null ? Number(t.top_score).toFixed(3) : "-"}</td>
      <td class="num num-col">${t.latency_ms}ms</td>
      <td>${t.feedback_label ? `<span class="badge badge-teal">${esc(t.feedback_label)}</span>` : "-"}</td>
      <td><button class="btn-compact btn-mri" data-id="${t.id}">导出 MRI</button></td>
    </tr>
  `).join("") || `<tr><td colspan="9" class="muted-copy">暂无审计记录</td></tr>`;

  tbody.querySelectorAll(".btn-mri").forEach((btn) => {
    btn.onclick = async () => {
      const r = await apiFetch(`/api/traces/${btn.dataset.id}/export-mri`);
      if (!r.ok) return;
      const text = await r.text();
      const blob = new Blob([text], { type: "application/x-ndjson;charset=utf-8" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `citeflow-trace-${btn.dataset.id}.v1.jsonl`;
      a.click();
      URL.revokeObjectURL(a.href);
    };
  });
}

export function initEvalAndReviewViews() {
  document.getElementById("evalMeta").setAttribute("role", "status");
  document.getElementById("btnRefreshReviews").onclick = loadReviews;
  document.getElementById("reviewFilter").onchange = loadReviews;
  document.getElementById("btnExportReviewsYaml").onclick = async () => {
    const resp = await apiFetch("/api/reviews/export-yaml");
    if (!resp.ok) return;
    const text = await resp.text();
    const blob = new Blob([text], { type: "application/x-yaml;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "citeflow-hitl-regression.yaml";
    a.click();
    URL.revokeObjectURL(a.href);
  };

  document.querySelectorAll("#evalDatasetSeg .seg-btn").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll("#evalDatasetSeg .seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.evalDataset = btn.dataset.ds;
      loadEvalReport();
    };
  });
  document.getElementById("btnRefreshTraces").onclick = loadTraces;
}
