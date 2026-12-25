/** View 2: Tenant-Isolated Document Lifecycle Manager + Version History & Policy Impact Diff Dialog. */

import { apiFetch } from "./api.js";
import { esc, showNotice, state } from "./state.js";

async function renderDiffPayload(docId, fromVer = null, toVer = null) {
  const qs = new URLSearchParams();
  if (fromVer != null) qs.set("from_version", String(fromVer));
  if (toVer != null) qs.set("to_version", String(toVer));
  const url = `/api/documents/${encodeURIComponent(docId)}/diff` + (qs.toString() ? `?${qs}` : "");
  const resp = await apiFetch(url);
  const summaryEl = document.getElementById("diffSummaryBadges");
  const impactEl = document.getElementById("diffImpactedBox");
  const numEl = document.getElementById("diffNumericBox");
  const codeEl = document.getElementById("diffLinesBox");

  if (!resp.ok) {
    const err = await resp.json().catch(() => ({}));
    summaryEl.innerHTML = `<span class="badge badge-block">读取 Diff 失败：${esc(err.detail || resp.status)}</span>`;
    impactEl.innerHTML = "";
    numEl.innerHTML = "";
    codeEl.innerHTML = "";
    return;
  }

  const d = await resp.json();
  document.getElementById("diffDialogTitle").textContent = `${d.doc_name} 版本历史与变更对比`;
  summaryEl.innerHTML = `
    <span class="badge badge-teal">v${d.from_version} → v${d.to_version}</span>
    <span class="badge badge-pass">新增 +${d.added_count} 行</span>
    <span class="badge badge-block">删除 -${d.removed_count} 行</span>
    <span class="badge badge-neutral">共 ${d.available_versions.length} 个归档版本</span>
  `;

  if (d.impacted_rules && d.impacted_rules.length) {
    impactEl.innerHTML = `
      <div class="clarify-box" style="margin-bottom:0;">
        <h3>检测到 ${d.impacted_rules.length} 条关联声明式规则受影响，请核查阈值同步</h3>
        <div class="bar-group">
          ${d.impacted_rules.map((r) => `
            <span class="badge badge-block">${esc(r.concept_label)} (${esc(r.display)})</span>
          `).join("")}
        </div>
      </div>
    `;
  } else {
    impactEl.innerHTML = "";
  }

  if (d.numeric_changes && d.numeric_changes.length) {
    numEl.innerHTML = `
      <div class="cite-item">
        <div class="cite-head"><strong>数值与阈值变更摘要</strong><span class="badge badge-review num">${d.numeric_changes.length} 处</span></div>
        <div class="stack stack-tight">
          ${d.numeric_changes.map((nc) => `
            <div class="claim-detail num">
              ${nc.before_numbers.length ? `<span class="badge badge-block">${esc(nc.before_numbers.join(", "))}</span>` : `<span class="badge badge-neutral">无旧值</span>`}
              →
              ${nc.after_numbers.length ? `<span class="badge badge-pass">${esc(nc.after_numbers.join(", "))}</span>` : `<span class="badge badge-neutral">已移除</span>`}
            </div>
          `).join("")}
        </div>
      </div>
    `;
  } else {
    numEl.innerHTML = "";
  }

  if (d.diff_lines && d.diff_lines.length) {
    codeEl.innerHTML = d.diff_lines.map((ln) => {
      let cls = "";
      if (ln.startsWith("+++") || ln.startsWith("---") || ln.startsWith("@@")) cls = "hunk";
      else if (ln.startsWith("+")) cls = "add";
      else if (ln.startsWith("-")) cls = "del";
      return `<div class="diff-line ${cls}">${esc(ln)}</div>`;
    }).join("");
  } else {
    codeEl.innerHTML = `<div class="diff-line muted-copy">所选版本正文一致（单版本文档需覆盖上传同名文件后即可查看跨版本 Diff）。</div>`;
  }
}

async function openVersionDiffDialog(docId) {
  state.activeDiffDocId = docId;
  const dlg = document.getElementById("diffDialog");
  const fromSel = document.getElementById("diffFromVer");
  const toSel = document.getElementById("diffToVer");
  fromSel.innerHTML = "";
  toSel.innerHTML = "";

  const resp = await apiFetch(`/api/documents/${encodeURIComponent(docId)}/versions`);
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({}));
    document.getElementById("diffSummaryBadges").innerHTML =
      `<span class="badge badge-block">${esc(err.detail || resp.status)}</span>`;
    document.getElementById("diffImpactedBox").innerHTML = "";
    document.getElementById("diffNumericBox").innerHTML = "";
    document.getElementById("diffLinesBox").innerHTML = "";
    dlg.showModal();
    return;
  }
  const data = await resp.json();
  const versions = (data.versions || []).slice().sort((a, b) => a.version - b.version);
  for (const v of versions) {
    const label = `v${v.version} (${v.chunk_count} 块 / ${v.created_at})`;
    fromSel.add(new Option(label, String(v.version)));
    toSel.add(new Option(label, String(v.version)));
  }
  if (versions.length >= 2) {
    fromSel.value = String(versions[versions.length - 2].version);
    toSel.value = String(versions[versions.length - 1].version);
  } else if (versions.length === 1) {
    fromSel.value = String(versions[0].version);
    toSel.value = String(versions[0].version);
  }
  dlg.showModal();
  await renderDiffPayload(docId, Number(fromSel.value), Number(toSel.value));
}

export async function loadDocuments(onSystemRefresh) {
  const resp = await apiFetch("/api/documents");
  const tbody = document.getElementById("docsTbody");
  if (!resp.ok) {
    tbody.innerHTML = `<tr><td colspan="5">读取失败 (${resp.status})</td></tr>`;
    return;
  }
  const data = await resp.json();
  const isPersistent = data.backend === "sqlite_fts5_persistent";
  document.getElementById("docsBackendLabel").textContent =
    `${isPersistent ? "持久化 SQLite FTS5" : "内存索引"} / 租户 ${data.tenant_id}`;
  tbody.innerHTML = (data.documents || []).map((d) => `
    <tr>
      <td>
        <strong>${esc(d.doc_name)}</strong>
        <div class="muted-copy">${esc(d.doc_code)} / ${esc(d.trust_level)}</div>
      </td>
      <td class="num"><span class="badge badge-teal">v${d.version}</span></td>
      <td>
        <span class="badge badge-neutral">${esc(d.security_level)}</span>
        <span class="muted-copy" style="margin-left:4px;">${esc((d.acl_roles || []).join(", "))}</span>
      </td>
      <td class="num num-col" style="white-space:nowrap;">${d.chunk_count} 块 (${d.table_chunks} 表)</td>
      <td>
        <div class="bar-group">
          ${isPersistent ? `<button class="btn-compact btn-diff-doc" data-id="${esc(d.doc_id)}">版本对比</button>` : ""}
          <button class="btn-danger btn-compact btn-del-doc" data-id="${esc(d.doc_id)}" data-name="${esc(d.doc_name)}">移除</button>
        </div>
      </td>
    </tr>
  `).join("") || `<tr><td colspan="5" class="muted-copy">当前租户尚无可见文档</td></tr>`;

  tbody.querySelectorAll(".btn-diff-doc").forEach((btn) => {
    btn.onclick = () => openVersionDiffDialog(btn.dataset.id);
  });

  tbody.querySelectorAll(".btn-del-doc").forEach((btn) => {
    btn.onclick = async () => {
      const r = await apiFetch("/api/documents/" + encodeURIComponent(btn.dataset.id), { method: "DELETE" });
      if (r.ok) {
        await loadDocuments(onSystemRefresh);
        if (onSystemRefresh) onSystemRefresh();
      }
    };
  });
}

export function initDocsView(onSystemRefresh) {
  document.getElementById("btnRefreshDocs").onclick = () => loadDocuments(onSystemRefresh);

  const diffDlg = document.getElementById("diffDialog");
  document.getElementById("btnCloseDiff").onclick = () => diffDlg.close();
  document.getElementById("btnCloseDiffBottom").onclick = () => diffDlg.close();
  document.getElementById("btnRunDiff").onclick = () => {
    if (!state.activeDiffDocId) return;
    renderDiffPayload(
      state.activeDiffDocId,
      Number(document.getElementById("diffFromVer").value),
      Number(document.getElementById("diffToVer").value)
    );
  };

  document.getElementById("uploadFileForm").onsubmit = async (e) => {
    e.preventDefault();
    const fInput = document.getElementById("docFileInput");
    if (!fInput.files.length) return;
    const btn = document.getElementById("btnUploadFile");
    btn.disabled = true;
    try {
      const fd = new FormData();
      fd.append("file", fInput.files[0]);
      fd.append("security_level", document.getElementById("docSecLevel").value);
      fd.append("trust_level", document.getElementById("docTrustLevel").value);
      fd.append("acl_roles", document.getElementById("docAclRoles").value);
      const resp = await apiFetch("/api/documents", { method: "POST", body: fd });
      const out = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showNotice("uploadFileNotice", "入库失败：" + (out.detail || resp.status), true);
      } else {
        showNotice("uploadFileNotice", `入库成功：${out.doc_name} v${out.version}，共 ${out.chunk_count} 块（含 ${out.table_chunks} 表格块）`);
        fInput.value = "";
        await loadDocuments(onSystemRefresh);
        if (onSystemRefresh) onSystemRefresh();
      }
    } finally {
      btn.disabled = false;
    }
  };

  document.getElementById("uploadTextForm").onsubmit = async (e) => {
    e.preventDefault();
    const content = document.getElementById("textDocContent").value.trim();
    if (!content) {
      showNotice("uploadTextNotice", "正文不能为空。", true);
      return;
    }
    const btn = document.getElementById("btnUploadText");
    btn.disabled = true;
    try {
      const resp = await apiFetch("/api/documents/text", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          filename: document.getElementById("textDocName").value.trim(),
          content,
          security_level: document.getElementById("textDocLevel").value,
          acl_roles: ["public", "employee", "admin"],
          trust_level: "verified",
        }),
      });
      const out = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showNotice("uploadTextNotice", "写入失败：" + (out.detail || resp.status), true);
      } else {
        showNotice("uploadTextNotice", `已${out.action === "updated" ? "更新" : "写入"} ${out.doc_name} (v${out.version})，共 ${out.chunk_count} 块。`);
        await loadDocuments(onSystemRefresh);
        if (onSystemRefresh) onSystemRefresh();
      }
    } finally {
      btn.disabled = false;
    }
  };
}
