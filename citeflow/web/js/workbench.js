/** View 1: Live Decision Workbench, SSE 5-Stage Progress Rail, 4-Stage Latency Bar & Citation Cell Review Desk. */

import { apiFetch, streamQuerySSE } from "./api.js";
import { claimStatusBadge, cleanDisp, esc, showNotice, state } from "./state.js";

const STAGE_DEFS = [
  { id: "guardrail", label: "安全校验", types: ["guardrail_pass", "guardrail_block"] },
  { id: "retrieve", label: "多跳检索精排", types: ["query_rewrite", "retrieval"] },
  { id: "security", label: "证据隔离", types: ["evidence_security", "pii_redaction"] },
  { id: "tool_gen", label: "规则与生成", types: ["tool_call", "abstain"] },
  { id: "audit", label: "单元格审计", types: ["claim_audit", "version_conflict_block"] },
];

function renderStageRail(steps, isRunning = false, finalDecision = null) {
  const rail = document.getElementById("stageRail");
  const seenByStage = new Map();
  let blockedStage = null;

  for (const st of steps) {
    const def = STAGE_DEFS.find((d) => d.types.includes(st.type));
    if (!def) continue;
    seenByStage.set(def.id, st);
    if (st.type === "guardrail_block" || st.type === "version_conflict_block" || st.type === "abstain") {
      blockedStage = def.id;
    }
  }

  let runningAssigned = false;
  rail.innerHTML = STAGE_DEFS.map((def, i) => {
    const rec = seenByStage.get(def.id);
    let cls = "";
    let meta = "待执行";
    if (rec) {
      const isBlk = blockedStage === def.id || (def.id === "audit" && finalDecision === "block");
      cls = isBlk ? "blocked" : "done";
      meta = `${rec.elapsed_ms} ms`;
    } else if (isRunning && !blockedStage && !runningAssigned) {
      cls = "running";
      meta = "推进中";
      runningAssigned = true;
    } else if (!isRunning && finalDecision) {
      meta = "跳过";
    }
    return `
      <div class="stage-node ${cls}">
        <strong>${i + 1}. ${def.label}</strong>
        <span>${meta}</span>
      </div>
    `;
  }).join("");
}

function renderTimingStrip(res) {
  const el = document.getElementById("timingStrip");
  const st = res.stage_timings_ms;
  if (!st) {
    el.innerHTML = "";
    return;
  }
  el.innerHTML = `
    <span class="timing-chip">召回 ${st.retrieval_ms} ms</span>
    <span class="timing-chip">精排 ${st.rerank_ms} ms</span>
    <span class="timing-chip">生成 ${st.generation_ms} ms</span>
    <span class="timing-chip">审计 ${st.audit_ms} ms</span>
    <span class="timing-chip">总计 ${st.total_ms} ms</span>
  `;
}

function renderSteps(steps) {
  document.getElementById("stepList").innerHTML = steps.map((s) => `
    <div class="step-row num">
      <strong>${s.step}. ${esc(s.title)}</strong>
      <span>${s.elapsed_ms} ms</span>
    </div>
  `).join("");
}

export function renderCellReviewDesk(claim, idx) {
  const badgeEl = document.getElementById("cellDeskBadge");
  const bodyEl = document.getElementById("cellDeskBody");
  if (!claim) {
    badgeEl.textContent = "点选左侧逐事实条目定位原表单元格";
    bodyEl.innerHTML = `<div class="muted-copy">当前决策未产生结构化逐事实条目。</div>`;
    return;
  }

  const ct = claim.cell_trace;
  badgeEl.textContent = `条目 #${idx + 1} ${String(claim.evidence_loc || "").replace(/\s*\u00b7\s*/g, " / ")}`.trim();

  let matrixHtml = "";
  if (ct && Array.isArray(ct.headers) && Array.isArray(ct.rows) && ct.rows.length) {
    matrixHtml = `
      <div class="cell-desk-meta">
        <span class="badge badge-teal">${esc(ct.doc_name || "来源表格")}</span>
        ${ct.target_cell ? `<span class="badge badge-pass">目标单元格：${esc(ct.target_row_label)} / ${esc(ct.target_col_label)} = ${esc(ct.target_cell)}</span>` : ""}
        ${ct.actual_cell && (ct.actual_row !== ct.target_row || ct.actual_col !== ct.target_col)
          ? `<span class="badge badge-block">错引位置：${esc(ct.actual_row_label)} / ${esc(ct.actual_col_label)} = ${esc(ct.actual_cell)}</span>`
          : ""}
      </div>
      <div class="matrix-wrap no-scrollbar">
        <table class="matrix-table">
          <thead>
            <tr>${ct.headers.map((h) => `<th>${esc(h)}</th>`).join("")}</tr>
          </thead>
          <tbody>
            ${ct.rows.map((row, rIdx) => `
              <tr>
                ${row.map((cell, cIdx) => {
                  let cls = "";
                  if (rIdx === ct.target_row && cIdx === ct.target_col) cls = "cell-target";
                  else if (rIdx === ct.actual_row && cIdx === ct.actual_col) cls = "cell-conflict";
                  return `<td class="${cls}">${esc(cell)}</td>`;
                }).join("")}
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    `;
  } else {
    matrixHtml = `
      <div class="cite-item">
        <div class="cite-head">
          <strong>原文条款定位</strong>
          ${claimStatusBadge(claim.status)}
        </div>
        <div class="claim-detail">${esc(claim.detail || "该声明来源于正文条款或受控工具派生算式")}</div>
      </div>
    `;
  }

  const flagsHtml = (claim.risk_flags || []).length
    ? `<div class="bar-group" style="margin-top:10px;">
        ${claim.risk_flags.map((f) => `<span class="badge ${f.severity === "high" ? "badge-block" : "badge-review"}">${esc(f.code)} ${esc(f.detail)}</span>`).join("")}
      </div>`
    : "";

  const suggestedFix = (ct && ct.target_cell) ? ct.target_cell : "";
  bodyEl.innerHTML = `
    <div style="margin-bottom:12px;">
      <div class="claim-top" style="margin-bottom:6px;">
        <strong>${esc(claim.subject || "声明")} / ${esc(claim.predicate || "字段")} = ${esc(claim.value)} ${esc(claim.unit || "")}</strong>
        ${claimStatusBadge(claim.status)}
      </div>
      <div class="claim-detail">${cleanDisp(claim.detail || "")}</div>
      ${flagsHtml}
    </div>
    ${matrixHtml}
    <div class="review-editor">
      <div class="form-row">
        <div class="field">
          <label for="deskCorrectedVal">更正后的权威值（如需纠偏）</label>
          <input id="deskCorrectedVal" type="text" value="${esc(suggestedFix)}" placeholder="例如 120,000 元/年" />
        </div>
        <div class="field">
          <label for="deskReviewNote">复核备注</label>
          <input id="deskReviewNote" type="text" placeholder="记录采信或驳回理由，将沉淀为回归用例" />
        </div>
      </div>
      <div class="bar-group">
        <button class="btn-primary btn-compact" data-res="approved">采信通过</button>
        <button class="btn-compact" data-res="corrected">采纳更正值</button>
        <button class="btn-danger btn-compact" data-res="rejected">驳回该结论</button>
        <button class="btn-compact" data-res="needs_policy_update">标记制度待修订</button>
      </div>
      <div class="notice" id="deskReviewNotice"></div>
    </div>
  `;

  bodyEl.querySelectorAll("button[data-res]").forEach((btn) => {
    btn.onclick = async () => {
      if (!state.lastTraceId) {
        showNotice("deskReviewNotice", "当前查询未写入轨迹编号，无法提交复核。", true);
        return;
      }
      const resp = await apiFetch("/api/reviews", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          trace_id: state.lastTraceId,
          claim_index: idx,
          original_verdict: claim.status || "needs_review",
          resolution: btn.dataset.res,
          corrected_value: document.getElementById("deskCorrectedVal").value.trim(),
          note: document.getElementById("deskReviewNote").value.trim(),
        }),
      });
      if (resp.ok) {
        const out = await resp.json();
        showNotice("deskReviewNotice", `已登记复核记录 #${out.review_id}，可在人工复核队列导出为 YAML 回归用例。`, false);
      } else {
        const err = await resp.json().catch(() => ({}));
        showNotice("deskReviewNotice", "提交失败：" + (err.detail || resp.status), true);
      }
    };
  });
}

function renderResult(res, onRerunClarify) {
  state.lastResult = res;
  state.lastTraceId = res.trace_id;
  const decMap = {
    answer: ["badge-pass", "核验通过 ANSWER"],
    clarify: ["badge-review", "缺参追问 CLARIFY"],
    abstain: ["badge-review", "证据不足拒答 ABSTAIN"],
    block: ["badge-block", "安全门禁拦截 BLOCK"],
  };
  const [cls, lbl] = decMap[res.decision] || ["badge-neutral", res.decision];
  const ca = res.claim_audit || {};
  const verdictBadge = ca.verdict === "block"
    ? `<span class="badge badge-block">审计裁决 BLOCK</span>`
    : (ca.verdict === "needs_review"
      ? `<span class="badge badge-review">审计裁决 待复核</span>`
      : `<span class="badge badge-pass">审计裁决 PASS</span>`);

  renderStageRail(res.steps || [], false, res.decision);
  renderTimingStrip(res);

  document.getElementById("statusStrip").innerHTML = `
    <span class="badge ${cls}">${lbl}</span>
    ${verdictBadge}
    <span class="badge badge-teal">${esc(res.actual_provider)}${res.fallback_used ? " (已降级)" : ""}</span>
    <span class="badge badge-neutral">原块归属 ${(Number(res.attribution_accuracy || 0) * 100).toFixed(0)}%</span>
  `;
  renderSteps(res.steps || []);

  const ansBox = document.getElementById("answerBox");
  ansBox.className = "answer-box" + (res.decision === "block" ? " blocked" : (res.decision === "clarify" ? " clarify" : (res.abstained ? " abstained" : "")));
  ansBox.innerHTML = cleanDisp(res.answer).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");

  const clarBox = document.getElementById("clarifyContainer");
  const cFields = res.clarify_fields || [];
  if (res.decision === "clarify" && cFields.length) {
    clarBox.innerHTML = `
      <div class="clarify-box">
        <h3>请补全缺少的业务前提，系统将沿用已确认参数继续核算</h3>
        <div class="form-row" style="margin-bottom:12px;">
          ${cFields.map((f) => `
            <div class="field">
              <label>${esc(f.label)}</label>
              <input type="${typeof f.suggested === "string" && f.suggested !== "" ? "text" : "number"}" required
                ${f.name === "travel_days" ? 'min="1" max="60"' : f.name === "covered_meal_days" ? 'min="0" max="60"' : ""}
                data-fname="${esc(f.name)}" value="${esc(f.suggested ?? "")}" />
            </div>
          `).join("")}
        </div>
        <button class="btn-primary" id="btnContinueClarify">确认参数并继续核算</button>
      </div>
    `;
    document.getElementById("btnContinueClarify").onclick = () => {
      const ov = {};
      for (const inp of clarBox.querySelectorAll("input[data-fname]")) {
        if (!inp.reportValidity()) return;
        ov[inp.dataset.fname] = inp.type === "number" ? inp.valueAsNumber : inp.value.trim();
      }
      onRerunClarify(ov);
    };
  } else {
    clarBox.innerHTML = "";
  }

  const caBox = document.getElementById("claimAuditContainer");
  const claimItems = ca.claims || [];
  const derivItems = ca.derivations || [];
  if (claimItems.length || derivItems.length) {
    caBox.innerHTML = `
      <div class="section-title">
        <span>逐事实证据与算式核验</span>
        <span class="badge ${ca.all_passed ? "badge-pass" : "badge-block"} num">${ca.passed_count}/${ca.total_count} 通过</span>
      </div>
      <div class="claim-list">
        ${claimItems.map((c, idx) => `
          <div class="claim-row ${idx === 0 ? "selected" : ""}" data-claim-idx="${idx}">
            <div class="claim-top">
              <div class="claim-main num"><strong>${esc(c.subject || "条款")}</strong> ${esc(c.predicate || "")} = <strong>${esc(c.value)} ${esc(c.unit || "")}</strong></div>
              ${claimStatusBadge(c.status)}
            </div>
            <div class="claim-detail">${cleanDisp(c.evidence_loc || c.detail)}</div>
            <div class="claim-actions">
              <span class="muted-copy">${c.cell_trace ? "含原表单元格坐标" : "正文或规则算式定位"}</span>
              <button class="btn-compact btn-inspect-claim" data-idx="${idx}">在复核台打开</button>
            </div>
          </div>
        `).join("")}
        ${derivItems.map((d) => `
          <div class="claim-row num">
            <div class="claim-top">
              <div class="claim-main">派生算式 <strong>${esc(d.label)}</strong> = <strong>${esc(d.claimed)}</strong></div>
              ${claimStatusBadge(d.status)}
            </div>
            <div class="claim-detail">${esc(d.operation)}(${esc((d.inputs || []).join(", "))}) = ${esc(d.recomputed)}</div>
          </div>
        `).join("")}
      </div>
    `;
    caBox.querySelectorAll(".btn-inspect-claim").forEach((btn) => {
      btn.onclick = () => {
        const idx = Number(btn.dataset.idx);
        state.selectedClaimIdx = idx;
        caBox.querySelectorAll(".claim-row[data-claim-idx]").forEach((el) => {
          el.classList.toggle("selected", Number(el.dataset.claimIdx) === idx);
        });
        renderCellReviewDesk(claimItems[idx], idx);
      };
    });
    const preferIdx = Math.max(0, claimItems.findIndex((c) => c.status !== "pass" || c.cell_trace));
    state.selectedClaimIdx = preferIdx;
    caBox.querySelectorAll(".claim-row[data-claim-idx]").forEach((el) => {
      el.classList.toggle("selected", Number(el.dataset.claimIdx) === preferIdx);
    });
    renderCellReviewDesk(claimItems[preferIdx], preferIdx);
  } else {
    caBox.innerHTML = "";
    renderCellReviewDesk(null, 0);
  }

  const cites = res.citations || [];
  document.getElementById("citeList").innerHTML = cites.map((c, idx) => `
    <div class="cite-item">
      <div class="cite-head">
        <strong style="color:var(--teal);">引文 ${idx + 1} ${cleanDisp(c.location_label || c.doc_name)}</strong>
        <span class="badge ${c.attribution_correct ? "badge-pass" : "badge-block"}">${c.attribution_correct ? "原块归属一致" : (c.quote_found ? "归属编号错配" : "原文未命中")}</span>
      </div>
      <div class="claim-detail">${esc(c.quote)}</div>
    </div>
  `).join("");

  const sec = res.security_audit || {};
  const secEntries = sec.entries || [];
  const secPanel = document.getElementById("securityAuditPanel");
  const cnt = sec.counts || {};
  const showSec = secEntries.length && (
    cnt.quarantined_injection > 0 ||
    cnt.excluded_acl_tenant > 0 ||
    cnt.blocked_external_egress > 0 ||
    document.getElementById("poisonCheck").checked
  );
  secPanel.hidden = !showSec;
  if (showSec) {
    document.getElementById("secCountsLabel").textContent =
      `候选 ${cnt.total_candidates} / 允许 ${cnt.allowed} / 隔离投毒 ${cnt.quarantined_injection} / 权限排除 ${cnt.excluded_acl_tenant}`;
    const actMap = {
      allowed: ["badge-pass", "允许进入上下文"],
      quarantined: ["badge-block", "间接注入已隔离"],
      excluded_acl: ["badge-block", "跨租户越权排除"],
      blocked_egress: ["badge-review", "L3 禁外发公有云"],
    };
    document.getElementById("secEntriesBox").innerHTML = secEntries.map((e) => {
      const [bCls, bLbl] = actMap[e.action] || ["badge-neutral", e.action];
      return `
        <div class="cite-item">
          <div class="cite-head">
            <strong>${esc(e.doc_label)} (${esc(e.security_level)} / ${esc(e.trust_level)})</strong>
            <span class="badge ${bCls}">${bLbl}</span>
          </div>
          <div class="claim-detail">${esc(e.reason)}</div>
        </div>
      `;
    }).join("");
  }

  const hits = res.hits || [];
  document.getElementById("hitMetaLabel").textContent = `授权召回 Top ${hits.length}`;
  if (!hits.length) {
    document.getElementById("hitsContainer").innerHTML = `<div class="muted-copy">无授权召回片段，或请求已在安全门禁阻断。</div>`;
    return;
  }
  document.getElementById("hitsContainer").innerHTML = hits.map((h) => {
    const delta = h.dense_rank ? (h.dense_rank - h.final_rank) : 0;
    const deltaTag = delta > 0
      ? `<span class="badge badge-pass">排位提升 +${delta}</span>`
      : (delta < 0 ? `<span class="badge badge-neutral">排位调整 ${delta}</span>` : `<span class="badge badge-neutral">排位持平</span>`);
    const rrText = h.rerank_score !== null && h.rerank_score !== undefined ? h.rerank_score.toFixed(4) : "-";
    return `
      <div class="hit-item">
        <div class="hit-head">
          <strong class="num">#${h.final_rank} ${cleanDisp(h.location_label)}</strong>
          <div class="bar-group">
            <span class="badge badge-neutral">${esc(h.security_level)}</span>
            ${h.is_table ? `<span class="badge badge-teal">表格块</span>` : ""}
            ${deltaTag}
          </div>
        </div>
        <div class="score-grid num">
          <div class="score-cell"><span>向量排名 / 分</span><strong>#${h.dense_rank ?? "-"} / ${h.dense_score.toFixed(3)}</strong></div>
          <div class="score-cell"><span>词项排名 / 分</span><strong>#${h.bm25_rank ?? "-"} / ${h.bm25_score.toFixed(2)}</strong></div>
          <div class="score-cell"><span>RRF 融合</span><strong>${h.rrf_score.toFixed(4)}</strong></div>
          <div class="score-cell"><span>精排概率</span><strong>${rrText}</strong></div>
        </div>
        <div class="hit-snippet no-scrollbar">${esc(h.context_text)}</div>
      </div>
    `;
  }).join("");
}

export async function runStreamingQuery(clarifyOverrides = null, onCompleted = null) {
  const q = document.getElementById("queryInput").value.trim();
  if (!q) return;
  state.lastTraceId = null;
  const btn = document.getElementById("btnRunQuery");
  btn.disabled = true;
  btn.textContent = "实时推理中";
  const ansSection = document.getElementById("answerSection");
  ansSection.hidden = false;
  document.getElementById("stepList").innerHTML = "";
  document.getElementById("timingStrip").innerHTML = "";
  document.getElementById("answerBox").textContent = "正在通过 SSE 实时接收决策轨迹";
  document.getElementById("clarifyContainer").innerHTML = "";
  document.getElementById("claimAuditContainer").innerHTML = "";
  document.getElementById("citeList").innerHTML = "";

  const liveSteps = [];
  renderStageRail(liveSteps, true, null);

  try {
    await streamQuerySSE(
      {
        query: q,
        pipeline_mode: state.pipeline,
        llm_provider: state.llm,
        simulate_poison: document.getElementById("poisonCheck").checked,
        clarify_overrides: clarifyOverrides || null,
      },
      {
        onHttpError: (_status, detail) => {
          document.getElementById("answerBox").textContent = "请求被拒绝：" + detail;
          renderStageRail(liveSteps, false, "block");
        },
        onStep: (payload) => {
          liveSteps.push(payload);
          renderStageRail(liveSteps, true, null);
          renderSteps(liveSteps);
        },
        onResult: (payload) => {
          renderResult(payload, (ov) => runStreamingQuery(ov, onCompleted));
          if (onCompleted) onCompleted();
        },
        onError: (payload) => {
          document.getElementById("answerBox").textContent = "执行出错：" + payload.detail;
          renderStageRail(liveSteps, false, "block");
        },
      }
    );
  } finally {
    btn.disabled = false;
    btn.textContent = "执行实时决策";
  }
}

export function initWorkbench(onSystemRefresh) {
  document.querySelectorAll("#pipelineSeg .seg-btn").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll("#pipelineSeg .seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.pipeline = btn.dataset.mode;
    };
  });
  document.querySelectorAll("#llmSeg .seg-btn").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll("#llmSeg .seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.llm = btn.dataset.llm;
    };
  });
  document.getElementById("poisonCheck").onchange = (e) => {
    document.getElementById("poisonLabel").classList.toggle("on", e.target.checked);
  };
  document.querySelectorAll(".chip").forEach((chip) => {
    chip.onclick = () => {
      document.getElementById("queryInput").value = chip.dataset.q;
      const pChk = document.getElementById("poisonCheck");
      pChk.checked = chip.dataset.poison === "1";
      document.getElementById("poisonLabel").classList.toggle("on", pChk.checked);
      runStreamingQuery(null, onSystemRefresh);
    };
  });
  document.getElementById("btnRunQuery").onclick = () => runStreamingQuery(null, onSystemRefresh);

  document.querySelectorAll(".btn-fb").forEach((btn) => {
    btn.onclick = async () => {
      if (!state.lastTraceId) return;
      const resp = await apiFetch("/api/feedback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ trace_id: state.lastTraceId, label: btn.dataset.label }),
      });
      if (resp.ok) {
        const orig = btn.textContent;
        btn.textContent = "已记录";
        setTimeout(() => { btn.textContent = orig; }, 1100);
      }
    };
  });
}
