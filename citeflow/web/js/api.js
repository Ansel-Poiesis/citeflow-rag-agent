/** Zero-Trust Bearer JWT storage, JSON fetch wrapper & SSE ReadableStream consumer. */

export function getJwt() {
  return sessionStorage.getItem("citeflow_jwt") || "";
}

export function setJwt(token) {
  const clean = String(token || "").trim();
  if (clean) sessionStorage.setItem("citeflow_jwt", clean);
  else sessionStorage.removeItem("citeflow_jwt");
}

export function authHeaders(extra = {}) {
  const token = getJwt();
  return token ? { ...extra, Authorization: "Bearer " + token } : { ...extra };
}

export async function apiFetch(url, options = {}) {
  const headers = authHeaders(options.headers || {});
  return fetch(url, { ...options, headers });
}

/**
 * Consume a POST SSE endpoint (/api/query/stream) and invoke typed callbacks
 * as each server event arrives: onStart, onStep, onResult, onError.
 */
export async function streamQuerySSE(bodyPayload, handlers = {}) {
  const resp = await apiFetch("/api/query/stream", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(bodyPayload),
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({}));
    if (handlers.onHttpError) handlers.onHttpError(resp.status, err.detail || String(resp.status));
    return;
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buf = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    const frames = buf.split(/\r?\n\r?\n/);
    buf = frames.pop() || "";
    for (const frame of frames) {
      const evMatch = frame.match(/^event:\s*(.+)$/m);
      const dataMatch = frame.match(/^data:\s*(.+)$/m);
      if (!evMatch || !dataMatch) continue;
      const ev = evMatch[1].trim();
      const payload = JSON.parse(dataMatch[1]);
      if (ev === "start" && handlers.onStart) handlers.onStart(payload);
      else if (ev === "step" && handlers.onStep) handlers.onStep(payload);
      else if (ev === "result") return handlers.onResult?.(payload);
      else if (ev === "error") return handlers.onError?.(payload);
    }
  }
  throw new Error("连接提前结束，请重新核验。");
}
