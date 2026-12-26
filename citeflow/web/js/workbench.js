/** View 1: Live Decision Workbench, SSE 5-Stage Progress Rail, 4-Stage Latency Bar & Citation Cell Review Desk. */

import { askForInputs, showWorksheet, renderAnswer } from "./worksheet.js";
import { apiFetch, streamQuerySSE } from "./api.js";
import { claimStatusBadge, cleanDisp, esc, showNotice, state } from "./state.js";

const STAGE_DEFS = [
  { id: "guardrail", label: "安全校验", types: ["guardrail_pass", "guardrail_block"] },
  { id: "retrieve", label: "检索精排", types: ["query_rewrite", "retrieval"] },
  { id: "security", label: "证据隔离", types: ["evidence_security", "pii_redaction"] },
  { id: "tool_gen", label: "规则与生成", types: ["tool_call", "abstain"] },
  { id: "audit", label: "逐项核验", types: ["claim_audit", "version_conflict_block"] },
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
      meta = "无记录";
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
  document.getElementById("cellDeskPanel").hidden = !claim;
  if (!claim) {
    badgeEl.textContent = "";
    bodyEl.innerHTML = `<div class="muted-copy">当前决策未产生结构化逐事实条目。</div>`;
    return;
  }

  const ct = claim.cell_trace;
  badgeEl.textContent = `第 ${idx + 1} 项 ${String(claim.evidence_loc || "").replace(/\s*\u00b7\s*/g, " / ")}`.trim();

  let matrixHtml = "";
  if (ct && Array.isArray(ct.headers) && Array.isArray(ct.rows) && ct.rows.length) {
    const contextColumn = col => ct.target_col != null && col !== 0 &&
      col !== ct.target_col && col !== ct.actual_col;
    matrixHtml = `
      <div class="cell-desk-meta">
        ${ct.target_cell ? `<span class="badge badge-pass">原表　${esc(ct.target_row_label)} / ${esc(ct.target_col_label)}　${esc(ct.target_cell)}</span>` : ""}
        ${ct.actual_cell && (ct.actual_row !== ct.target_row || ct.actual_col !== ct.target_col)
          ? `<span class="badge badge-block">错引　${esc(ct.actual_row_label)} / ${esc(ct.actual_col_label)}　${esc(ct.actual_cell)}</span>`
          : ""}
      </div>
      <div class="matrix-wrap no-scrollbar" tabindex="0" role="region" aria-label="原表摘录，可用方向键横向阅读">
        <table class="matrix-table">
          <thead>
            <tr>${ct.headers.map((h, i) => `<th scope="col" class="${contextColumn(i) ? "context-col" : ""}">${esc(h)}</th>`).join("")}</tr>
          </thead>
          <tbody>
            ${ct.rows.map((row, rIdx) => `
              <tr>
                ${row.map((cell, cIdx) => {
                  let cls = contextColumn(cIdx) ? "context-col" : "";
                  if ((ct.row_indices?.[rIdx] ?? rIdx) === ct.target_row && cIdx === ct.target_col) cls = "cell-target";
                  else if ((ct.row_indices?.[rIdx] ?? rIdx) === ct.actual_row && cIdx === ct.actual_col) cls = "cell-conflict";
                  return `<td class="${cls}">${esc(cell)}</td>`;
                }).join("")}
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
      ${ct.headers.some((_, i) => contextColumn(i)) ? '<button id="showColumns" type="button" aria-expanded="false">展开其他列</button>' : ""}
    `;
  } else {
    matrixHtml = `<p class="claim-detail">${cleanDisp(claim.detail || "该项来自正文或规则计算")}</p>`;
  }

  const flagsHtml = (claim.risk_flags || []).length
    ? `<div class="bar-group" style="margin-top:10px;">
        ${claim.risk_flags.map((f) => `<span class="badge ${f.severity === "high" ? "badge-block" : "badge-review"}">${esc(f.code)} ${esc(f.detail)}</span>`).join("")}
      </div>`
    : "";

  const suggestedFix = claim.status !== "pass" && ct?.target_cell ? ct.target_cell : "";
  const traceId = state.lastTraceId;
  bodyEl.innerHTML = `
    <div style="margin-bottom:12px;">
      <div class="claim-top">
        <strong>${claimText(claim)}</strong>
        ${claimStatusBadge(claim.status)}
      </div>

      ${flagsHtml}
    </div>
    ${matrixHtml}
    <div class="bar-group" id="reviewNav">
      <button type="button" id="returnClaim">回到核验项</button>
      <button type="button" id="adjacentClaim">下一项 →</button>
    </div>
    <div class="review-editor">
      <div class="form-row">
        <div class="field">
          <label for="deskCorrectedVal">更正值</label>
          <input id="deskCorrectedVal" type="text" value="${esc(suggestedFix)}" placeholder="例如 120,000 元/年" />
        </div>
        <div class="field">
          <label for="deskReviewNote">复核备注</label>
          <input id="deskReviewNote" type="text" placeholder="填写采信或驳回的理由" />
        </div>
      </div>
      <div class="bar-group">
        <button class="btn-primary btn-compact" data-res="approved">采信</button>
        <button class="btn-compact" data-res="corrected">提交更正</button>
        <button class="btn-danger btn-compact" data-res="rejected">驳回</button>
        <button class="btn-compact" data-res="needs_policy_update">制度待修订</button>
      </div>
      <div class="notice" id="deskReviewNotice" role="status"></div>
    </div>
  `;

  const table = bodyEl.querySelector(".matrix-wrap");
  const expand = bodyEl.querySelector("#showColumns");
  if (expand) expand.onclick = () => {
    const full = table.classList.toggle("expanded");
    expand.setAttribute("aria-expanded", String(full));
    expand.textContent = full ? "只看核验列" : "展开其他列";
    table.scrollLeft = 0;
  };
  const marked = table?.querySelector(".cell-target");
  if (marked) {
    table.scrollLeft = Math.max(0, marked.getBoundingClientRect().left - table.getBoundingClientRect().left
      - (table.clientWidth - marked.offsetWidth) / 2);
  }
  const rows = document.querySelectorAll(".btn-inspect-claim");
  document.getElementById("returnClaim").onclick = () => {
    rows[idx].focus({preventScroll: true});
    rows[idx].scrollIntoView({block: "center"});
  };
  const next = document.getElementById("adjacentClaim");
  next.hidden = rows.length < 2;
  if (idx === rows.length - 1) next.textContent = "回到第一项";
  next.onclick = () => rows[(idx + 1) % rows.length].click();

  const buttons = bodyEl.querySelectorAll("button[data-res]");
  const field = document.getElementById("deskCorrectedVal");
  const note = document.getElementById("deskReviewNote");
  const notify = (msg, failed) => {
    if (field.isConnected && traceId === state.lastTraceId) showNotice("deskReviewNotice", msg, failed);
  };
  buttons.forEach(btn => {
    btn.onclick = async () => {
      if (!traceId || state.lastTraceId !== traceId) return notify("当前回答没有可关联的记录。", true);
      const corrected = btn.dataset.res === "corrected";
      if (corrected && !field.value.trim()) {
        field.focus();
        return notify("请填写更正值。", true);
      }
      const controls = [...buttons, field, note, next, ...rows];
      controls.forEach(el => el.disabled = true);
      try {
        const resp = await apiFetch("/api/reviews", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            trace_id: traceId, claim_index: idx, original_verdict: claim.status || "needs_review",
            resolution: btn.dataset.res, corrected_value: corrected ? field.value.trim() : "", note: note.value.trim(),
          }),
        });
        const out = await resp.json();
        if (!resp.ok) return notify("提交失败，" + (out.detail || resp.status), true);
        notify(`已保存复核记录 #${out.review_id}`, false);
      } catch {
        notify("未收到保存回执，请先查看复核记录。", true);
      } finally {
        controls.forEach(el => el.disabled = false);
      }
    };
  });
}

function claimText(c) {
  const units = {"CNY/year":"元/年", "CNY/night":"元/晚", "CNY/day":"元/天", "CNY/once":"元/次", CNY:"元"};
  const value = typeof c.value === "number" ? c.value.toLocaleString("zh-CN", {maximumFractionDigits: 12}) : c.value;
  const unit = c.unit === "percent" ? "%" : units[c.unit] || c.unit || "";
  const suffix = unit && !String(value).trimEnd().endsWith(unit) ? (unit === "%" ? "%" : " " + unit) : "";
  const label = cleanDisp(`${c.subject || "条款"} / ${c.predicate || "数值"}`);
  const amount = cleanDisp(`${value ?? "待核对"}${suffix}`);
  return `${label} <span class="claim-value">${amount}</span>`;
}

function renderResult(res, onRerunClarify, previous, compare) {
  state.lastResult = res;
  state.lastTraceId = res.trace_id;
  const decMap = {
    answer: ["badge-teal", "已回答"], clarify: ["badge-review", "需补充条件"],
    abstain: ["badge-review", "依据不足"], block: ["badge-block", "已拦截"],
  };
  const [cls, lbl] = decMap[res.decision] || ["badge-neutral", "未确认"];
  const ca = res.claim_audit || {};
  let verdictBadge = "";
  if (ca.verdict === "block") verdictBadge = '<span class="badge badge-block">核验冲突</span>';
  else if (ca.verdict === "needs_review") verdictBadge = '<span class="badge badge-review">需人工复核</span>';
  else if (ca.total_count && ca.all_passed) verdictBadge = `<span class="badge badge-pass">${ca.total_count} 项核验通过</span>`;
  renderStageRail(res.steps || [], false, res.decision);
  renderTimingStrip(res);
  const strip = document.getElementById("statusStrip");
  strip.innerHTML = `<span class="badge ${cls}">${lbl}</span>${verdictBadge}
    <span>${res.actual_provider?.startsWith("grounded-") ? "本地" : esc(res.actual_provider)}${res.fallback_used ? " / 已降级" : ""}</span>
    ${res.citations?.length ? `<span>${res.citations.length} 条引文</span>` : ""}`;
  renderSteps(res.steps || []);
  document.getElementById("traceDetails").open = false;
  document.querySelector(".feedback-bar").hidden = !res.trace_id;
  const detailed = showWorksheet(res, previous, compare);
  renderAnswer(res, detailed);
  askForInputs(res, onRerunClarify);
  if (strip.getBoundingClientRect().bottom > window.innerHeight - 180) strip.scrollIntoView({block:"start"});

  const caBox = document.getElementById("claimAuditContainer");
  const claimItems = ca.claims || [];
  const derivItems = ca.derivations || [];
  if (claimItems.length || derivItems.length) {
    caBox.innerHTML = `
      <div class="section-title">
        <span>核验明细</span>
        <span class="badge ${ca.all_passed ? "badge-pass" : "badge-block"} num">${ca.passed_count}/${ca.total_count} 通过</span>
      </div>
      <div class="claim-list">
        ${claimItems.map((c, idx) => `
          <div class="claim-row ${idx === 0 ? "selected" : ""}" data-claim-idx="${idx}">
            <div class="claim-top">
              <div class="claim-main num"><strong>${claimText(c)}</strong></div>
              ${claimStatusBadge(c.status)}
            </div>
            <div class="claim-detail">${cleanDisp(c.evidence_loc || c.detail)}</div>
            <div class="claim-actions">
              <span class="muted-copy">${c.cell_trace ? "原表单元格" : "正文或规则"}</span>
              <button class="btn-compact btn-inspect-claim" data-idx="${idx}">查看依据</button>
            </div>
          </div>
        `).join("")}
        ${derivItems.map((d) => `
          <div class="claim-row num">
            <div class="claim-top">
              <div class="claim-main">派生算式 <strong>${esc(d.label)}</strong> = <strong>${esc(d.claimed)}</strong></div>
              ${claimStatusBadge(d.status)}
            </div>
            <div class="claim-detail">${esc((d.inputs || []).join(({mul:" × ",sum:" + ",sub:" − "})[d.operation] || ", "))} = ${esc(d.recomputed)}</div>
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
        const title = document.querySelector("#cellDeskPanel h2");
        title.focus({preventScroll:true});
        if (title.getBoundingClientRect().top < 100 || title.getBoundingClientRect().bottom > innerHeight - 220)
          document.getElementById("cellDeskPanel").scrollIntoView({block:"start"});
      };
    });
    const conflictIdx = claimItems.findIndex(c => c.status !== "pass");
    const preferIdx = conflictIdx >= 0 ? conflictIdx : Math.max(0, claimItems.findIndex(c => c.cell_trace));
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
  document.getElementById("quotes").hidden = !cites.length;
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
  document.getElementById("rankPanel").hidden = !hits.length;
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

function clearResults() {
  state.lastTraceId = state.lastResult = null;
  for (const id of ["answerSection", "rankPanel", "cellDeskPanel", "securityAuditPanel", "quotes", "rawAnswer"])
    document.getElementById(id).hidden = true;
  document.querySelector(".feedback-bar").hidden = true;
  for (const id of ["statusStrip", "cellDeskBadge", "cellDeskBody", "secEntriesBox", "hitMetaLabel", "hitsContainer",
    "stepList", "stageRail", "timingStrip", "worksheet", "answerBox", "clarifyContainer", "claimAuditContainer", "citeList",
    "feedbackNotice"]) document.getElementById(id).replaceChildren();
  document.querySelector("#rawAnswer pre").replaceChildren();
  document.getElementById("feedbackNotice").className = "notice";
  document.getElementById("caseIntro").hidden = false;
  document.getElementById("quotes").open = false;
  document.querySelectorAll(".chip").forEach(b => b.setAttribute("aria-pressed", "false"));
}

export async function runStreamingQuery(clarifyOverrides = null, onCompleted = null, previous = null) {
  const input = document.getElementById("queryInput");
  const btn = document.getElementById("btnRunQuery");
  if (btn.disabled) return;
  const q = input.value.trim();
  if (!q) {
    input.focus();
    return;
  }
  clearResults();
  const controls = document.querySelectorAll("#view-live .chip, #view-live .seg-btn, #poisonCheck, #queryInput, #btnAuthModal, #btnRunQuery");
  controls.forEach(el => { el.disabled = true; });
  document.querySelectorAll(".chip").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.q === q)));
  btn.textContent = "核验中…";
  document.getElementById("caseIntro").hidden = true;
  document.getElementById("answerSection").hidden = false;
  document.getElementById("traceDetails").open = true;
  const box = document.getElementById("answerBox");
  box.className = "answer-box";
  box.textContent = "正在检索依据…";
  const liveSteps = [];
  renderStageRail(liveSteps, true, null);
  const showError = message => {
    clearResults();
    document.getElementById("caseIntro").hidden = true;
    document.getElementById("answerSection").hidden = false;
    document.getElementById("traceDetails").open = false;
    box.className = "answer-box blocked";
    box.textContent = message;
    renderStageRail(liveSteps, false, "block");
    renderSteps(liveSteps);
    if (clarifyOverrides) {
      const retry = document.createElement("button");
      retry.textContent = "按已填条件重试";
      retry.onclick = () => runStreamingQuery(clarifyOverrides, onCompleted);
      document.getElementById("clarifyContainer").append(retry);
    }
  };
  try {
    await streamQuerySSE({
      query: q, pipeline_mode: state.pipeline, llm_provider: state.llm,
      simulate_poison: document.getElementById("poisonCheck").checked,
      clarify_overrides: clarifyOverrides,
    }, {
      onHttpError: (_status, detail) => showError("请求失败，" + detail),
      onStep: payload => {
        liveSteps.push(payload);
        renderStageRail(liveSteps, true, null);
        renderSteps(liveSteps);
      },
      onResult: payload => {
        renderResult(payload,
          ov => runStreamingQuery({...clarifyOverrides, ...ov}, onCompleted), previous,
          (query, compareTo) => {
            input.value = query;
            runStreamingQuery(null, onCompleted, compareTo);
          });
        onCompleted?.();
      },
      onError: payload => showError("执行出错，" + payload.detail),
    });
  } catch (err) {
    showError("无法读取决策结果，" + err.message);
  } finally {
    controls.forEach(el => { el.disabled = false; });
    btn.textContent = "开始核验";
  }
}

export function initWorkbench(onSystemRefresh) {
  for (const key of ["pipeline", "llm"]) {
    const buttons = document.querySelectorAll("#" + key + "Seg .seg-btn");
    for (const btn of buttons) {
      btn.setAttribute("aria-pressed", String(btn.classList.contains("active")));
      btn.onclick = () => {
        if (btn.classList.contains("active")) return;
        clearResults();
        buttons.forEach(b => {
          b.classList.toggle("active", b === btn);
          b.setAttribute("aria-pressed", String(b === btn));
        });
        state[key] = btn.dataset[key === "pipeline" ? "mode" : "llm"];
      };
    }
  }
  const check = document.getElementById("poisonCheck");
  check.onchange = () => {
    clearResults();
    document.getElementById("poisonLabel").classList.toggle("on", check.checked);
  };
  const input = document.getElementById("queryInput");
  input.oninput = () => {
    const strip = document.getElementById("statusStrip");
    let hint = strip.querySelector(".stale-hint");
    const dirty = !document.getElementById("answerSection").hidden
      && Boolean(state.lastResult)
      && input.value.trim() !== String(state.lastResult.query || "").trim();
    if (dirty) {
      if (!hint) {
        hint = document.createElement("span");
        hint.className = "badge badge-review stale-hint";
        hint.textContent = "问题已修改，点击开始核验刷新";
        strip.append(hint);
      }
    } else if (hint) {
      hint.remove();
    }
  };
  input.onkeydown = e => {
    if (e.key === "Enter" && e.ctrlKey && !e.isComposing) {
      e.preventDefault();
      runStreamingQuery(null, onSystemRefresh);
    }
  };
  document.querySelectorAll(".chip").forEach(chip => {
    chip.onclick = () => {
      input.value = chip.dataset.q;
      check.checked = chip.dataset.poison === "1";
      document.getElementById("poisonLabel").classList.toggle("on", check.checked);
      runStreamingQuery(null, onSystemRefresh);
    };
  });
  document.getElementById("startPricing").onclick = () => document.querySelector('.chip[data-q*="70 QPS"]').click();
  document.getElementById("btnRunQuery").onclick = () => runStreamingQuery(null, onSystemRefresh);
  const feedback = document.querySelectorAll(".btn-fb");
  feedback.forEach(btn => {
    btn.onclick = async () => {
      const id = state.lastTraceId;
      if (!id) return;
      feedback.forEach(b => b.disabled = true);
      try {
        const resp = await apiFetch("/api/feedback", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({trace_id: id, label: btn.dataset.label}),
        });
        if (state.lastTraceId === id) showNotice("feedbackNotice", resp.ok ? "已记录反馈" : "未能保存反馈", !resp.ok);
      } catch {
        if (state.lastTraceId === id) showNotice("feedbackNotice", "未收到反馈回执", true);
      } finally {
        feedback.forEach(b => b.disabled = false);
      }
    };
  });
}
