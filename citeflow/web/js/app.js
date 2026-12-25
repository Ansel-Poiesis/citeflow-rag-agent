/** Application entrypoint: topbar telemetry, Zero-Trust JWT modal & view router (zero-build ES Modules). */

import { apiFetch, getJwt, setJwt } from "./api.js";
import { initDocsView, loadDocuments } from "./docs_view.js";
import { initEvalAndReviewViews, loadEvalReport, loadReviews, loadTraces } from "./eval_view.js";
import { initPoliciesView, loadPolicyPacks } from "./policies_view.js";
import { initWorkbench } from "./workbench.js";

export async function loadSystem() {
  try {
    const res = await apiFetch("/api/system");
    if (!res.ok) {
      document.getElementById("sysPill").textContent = "需要鉴权凭据 (" + res.status + ")";
      return;
    }
    const data = await res.json();
    const storeTag = data.persistent_store ? "SQLite FTS5" : "内存索引";
    const vHits = data.vector_cache_stats ? data.vector_cache_stats.vector_cache_hits : 0;
    const qHits = data.cache_stats ? data.cache_stats.query_hits : 0;
    const cacheTag = (vHits + qHits) > 0 ? ` / 缓存命中 ${vHits + qHits}` : "";
    document.getElementById("sysPill").textContent =
      `${String(data.device || "cpu").toUpperCase()} / ${storeTag} / ${data.chunks_hierarchical} 块${cacheTag}`;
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
    document.getElementById("jwtInput").value = "";
    authDialog.close();
    loadSystem();
  };
  document.getElementById("btnSaveJwt").onclick = () => {
    setJwt(document.getElementById("jwtInput").value);
    authDialog.close();
    loadSystem();
    loadDocuments(loadSystem);
  };
}

function initRouter() {
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById("view-" + btn.dataset.view).classList.add("active");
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
initRouter();
initWorkbench(loadSystem);
initDocsView(loadSystem);
initPoliciesView(loadSystem);
initEvalAndReviewViews();
loadSystem();
loadEvalReport();
