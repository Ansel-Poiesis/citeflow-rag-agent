/** View 4: Declarative Policy Packs, DriftRadar invariants.v1 Import & Zero-Hardcode Playground. */

import { apiFetch } from "./api.js";
import { cleanDisp, esc, showNotice, state } from "./state.js";

export async function loadPolicyPacks() {
  const resp = await apiFetch("/api/policy-packs");
  const tbody = document.getElementById("policyRulesTbody");
  if (!resp.ok) {
    tbody.innerHTML = `<tr><td colspan="4">读取失败 (${resp.status})</td></tr>`;
    return;
  }
  const data = await resp.json();
  state.policyRules = data.rules || [];
  document.getElementById("policySummaryMeta").textContent =
    `${(data.packs || []).length} 个规则包 / ${data.total_rules} 条权威规则`;
  tbody.innerHTML = state.policyRules.map((r) => `
    <tr>
      <td>
        <strong>${esc(r.concept_label)}</strong>
        <div class="mono-sub">${esc(r.concept_key)}</div>
      </td>
      <td class="num" style="white-space:nowrap;"><strong>${esc(r.display || `${r.operator} ${r.comparable_value ?? ""}`)}</strong></td>
      <td>${esc(r.source_path || "-")}</td>
      <td><button class="btn-compact btn-pick-rule" data-key="${esc(r.concept_key)}">演练</button></td>
    </tr>
  `).join("") || `<tr><td colspan="4" class="muted-copy">暂无已加载规则</td></tr>`;

  tbody.querySelectorAll(".btn-pick-rule").forEach((btn) => {
    btn.onclick = () => {
      const rule = state.policyRules.find((x) => x.concept_key === btn.dataset.key);
      document.getElementById("evalRuleKey").value = btn.dataset.key;
      if (rule && rule.required_inputs && rule.required_inputs.length) {
        const sample = {};
        rule.required_inputs.forEach((f) => { sample[f.name] = f.suggested || 0; });
        document.getElementById("evalRuleInputs").value = JSON.stringify(sample, null, 2);
      } else {
        document.getElementById("evalRuleInputs").value = JSON.stringify({ input_value: rule?.comparable_value ?? 1000 }, null, 2);
      }
    };
  });
}

export function initPoliciesView(onSystemRefresh) {
  document.getElementById("btnEvalClarifyReset").onclick = () => {
    document.getElementById("evalRuleInputs").value = "{}";
  };

  document.getElementById("btnEvalPolicy").onclick = async () => {
    const key = document.getElementById("evalRuleKey").value.trim();
    const box = document.getElementById("policyEvalOutput");
    if (!key) return;
    let inputs = {};
    try {
      inputs = JSON.parse(document.getElementById("evalRuleInputs").value || "{}");
    } catch (e) {
      box.hidden = false;
      box.className = "answer-box blocked";
      box.textContent = "参数 JSON 格式错误：" + e.message;
      return;
    }
    const resp = await apiFetch("/api/policy-packs/evaluate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ concept_key_or_query: key, inputs }),
    });
    const out = await resp.json();
    box.hidden = false;
    box.className = "answer-box " + (out.status === "clarify" ? "clarify" : (out.status === "invalid_args" ? "blocked" : ""));
    const stBadge = out.status === "clarify"
      ? `<span class="badge badge-review">缺参追问 CLARIFY</span>`
      : (out.status === "invalid_args"
        ? `<span class="badge badge-block">参数无效拦截</span>`
        : (out.result && out.result.compliant === false
          ? `<span class="badge badge-block">超出权威阈值</span>`
          : `<span class="badge badge-pass">符合权威阈值</span>`));
    const missingHtml = (out.missing_fields || []).length
      ? `<div style="margin-top:8px;font-size:14px;">待补前提：${out.missing_fields.map((f) => `<strong>${esc(f.label)}</strong> (<code>${esc(f.name)}</code>)`).join(" / ")}</div>`
      : "";
    box.innerHTML = `
      <div class="claim-top" style="margin-bottom:8px;">
        <strong>${esc(out.concept_label || out.concept_key || "规则评估结果")}</strong>
        ${stBadge}
      </div>
      <div>${cleanDisp(out.summary || out.reason || "").replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")}</div>
      ${missingHtml}
      <details style="margin-top:10px;font-size:13px;">
        <summary style="cursor:pointer;color:var(--ink-muted);">查看原始结构化回执 JSON</summary>
        <pre style="margin:8px 0 0;white-space:pre-wrap;font-family:ui-monospace,Consolas,monospace;">${esc(JSON.stringify(out, null, 2))}</pre>
      </details>
    `;
  };

  document.getElementById("btnImportManifest").onclick = async () => {
    const raw = document.getElementById("importManifestText").value.trim();
    if (!raw) return;
    try {
      const parsed = JSON.parse(raw);
      const resp = await apiFetch("/api/policy-packs/import", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ manifest: parsed }),
      });
      const out = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showNotice("importManifestNotice", "导入失败：" + (out.detail || resp.status), true);
      } else {
        showNotice("importManifestNotice", `已导入 ${out.pack.pack_id}（${out.pack.rule_count} 条权威规则）`);
        await loadPolicyPacks();
        if (onSystemRefresh) onSystemRefresh();
      }
    } catch (e) {
      showNotice("importManifestNotice", "JSON 解析失败：" + e.message, true);
    }
  };
}
