/** Shared client state & XSS-safe presentation helpers (zero external deps). */

export const state = {
  pipeline: "v3_agent_rerank",
  llm: "extractive",
  evalDataset: "main",
  lastTraceId: null,
  lastResult: null,
  selectedClaimIdx: 0,
  policyRules: [],
  activeDiffDocId: null,
};

export function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (m) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[m]));
}

/** Normalize middle-dots into crisp slash separators for clean Chinese typography. */
export function cleanDisp(s) {
  return esc(String(s ?? "").replace(/\s*\u00b7\s*/g, " / "));
}

export function showNotice(elId, msg, isErr = false) {
  const el = document.getElementById(elId);
  if (!el) return;
  el.textContent = msg;
  el.className = "notice show " + (isErr ? "err" : "ok");
}

export function claimStatusBadge(st) {
  if (st === "pass") return `<span class="badge badge-pass">核验通过</span>`;
  if (st === "needs_review") return `<span class="badge badge-review">待人工复核</span>`;
  return `<span class="badge badge-block">冲突拦截</span>`;
}
