/** Application entrypoint: topbar telemetry, Zero-Trust JWT modal & view router (zero-build ES Modules). */

import { apiFetch, getJwt, setJwt } from "./api.js";
import { initDocsView, loadDocuments } from "./docs_view.js";
import { initEvalAndReviewViews, loadEvalReport, loadReviews, loadTraces } from "./eval_view.js";
import { initPoliciesView, loadPolicyPacks } from "./policies_view.js";
import { initWorkbench } from "./workbench.js";
import { mountQuotes } from "./quotes.js";

let quoteRequest = 0;
async function openQuotes(targets = []) {
  const panel = document.getElementById("view-quotes");
  const seq = ++quoteRequest;
  panel.textContent = "正在读取报价表…";
  try {
    const [source, history] = await Promise.all([
      apiFetch("/api/system", {cache:"no-store"}),
      apiFetch("/api/quote-history", {cache:"no-store"}).catch(() => null)
    ]);
    const data = source.ok ? await source.json() : null;
    const rows = history?.ok ? await history.json() : null;
    if (seq !== quoteRequest) return;
    mountQuotes(panel, data?.live_policy?.pricing, rows, {targets});
  } catch {
    if (seq === quoteRequest) panel.textContent = "报价表读取失败，请重新打开报价沙盘。";
  }
}

function resetQuotes() {
  quoteRequest++;
  const panel = document.getElementById("view-quotes");
  panel.replaceChildren();
  if (panel.classList.contains("active")) openQuotes();
}

export async function loadSystem() {
  try {
    const res = await apiFetch("/api/system");
    if (!res.ok) {
      const message = [401, 403].includes(res.status) ? "请检查访问权限" : "服务状态读取失败";
      document.getElementById("sysPill").textContent = message + " (" + res.status + ")";
      return;
    }
    const data = await res.json();
    const storeTag = data.persistent_store ? "SQLite FTS5" : "内存索引";
    const vHits = data.vector_cache_stats ? data.vector_cache_stats.vector_cache_hits : 0;
    const qHits = data.cache_stats ? data.cache_stats.query_hits : 0;
    const cacheTag = (vHits + qHits) > 0 ? ` / 缓存命中 ${vHits + qHits}` : "";
    const backend = String(data.embedder || "").includes("stub") ? "词项模拟" : String(data.device || "cpu").toUpperCase();
    document.getElementById("sysPill").textContent = `${backend} / ${storeTag} / ${data.chunks_hierarchical} 块${cacheTag}`;
  } catch (_err) {
    document.getElementById("sysPill").textContent = "服务未连接";
  }
}

function initAuthModal() {
  const authDialog = document.getElementById("authDialog");
  document.getElementById("btnAuthModal").onclick = () => {
    document.getElementById("jwtInput").value = getJwt();
    document.getElementById("authStatusText").textContent = getJwt()
      ? "当前已设置 Bearer JWT 凭据，所有请求均附带鉴权头。"
      : "当前未设置令牌，适用于本地开发模式；生产零信任模式请填入管理员或成员 JWT。";
    authDialog.showModal();
  };
  document.getElementById("btnCloseAuth").onclick = () => authDialog.close();
  document.getElementById("btnClearJwt").onclick = () => {
    setJwt("");
    resetQuotes();
    document.getElementById("jwtInput").value = "";
    authDialog.close();
    loadSystem();
  };
  document.getElementById("btnSaveJwt").onclick = () => {
    setJwt(document.getElementById("jwtInput").value);
    resetQuotes();
    authDialog.close();
    loadSystem();
    loadDocuments(loadSystem);
  };
}

function initRouter() {
  let targets = [];
  document.addEventListener("citeflow:compare", e => {
    targets = e.detail;
    document.querySelector('[data-view="quotes"]').click();
    window.scrollTo(0, 0);
  });
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById("view-" + btn.dataset.view).classList.add("active");
      if (btn.dataset.view === "quotes") {
        openQuotes(targets);
        targets = [];
      }
      if (btn.dataset.view === "docs") loadDocuments(loadSystem);
      if (btn.dataset.view === "reviews") loadReviews();
      if (btn.dataset.view === "policies") loadPolicyPacks();
      if (btn.dataset.view === "eval") {
        loadEvalReport();
        loadTraces();
      }
    };
  });
}

initAuthModal();
document.querySelectorAll(".table-wrap").forEach(wrap => {
  wrap.tabIndex = 0;
  wrap.setAttribute("role", "region");
  wrap.setAttribute("aria-label", "数据表，可用左右键阅读其他列");
});
initRouter();
initWorkbench(loadSystem);
initDocsView(loadSystem);
initPoliciesView(loadSystem);
initEvalAndReviewViews();
loadSystem();
loadEvalReport();
