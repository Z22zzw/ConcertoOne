export async function apiFetch(url, opts = {}) {
  const res = await fetch(url, { cache: "no-store", ...opts });
  const ct = res.headers.get("content-type") || "";
  if (res.status === 401 || (res.redirected && res.url.includes("/sso/login")) || ct.includes("text/html")) {
    throw new Error("SSO 会话已失效，请重新登录");
  }
  const text = await res.text();
  let json = null;
  try {
    json = text ? JSON.parse(text) : {};
  } catch {
    json = null;
  }
  if (!res.ok) {
    const err = new Error((json && json.error) || `HTTP ${res.status}`);
    err.status = res.status;
    err.code = (json && json.code) || "";
    throw err;
  }
  return json ?? {};
}

export async function apiPost(url, body = {}) {
  return apiFetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {})
  });
}

/**
 * Fetches /api/status while measuring true browser-to-console HTTPS round-trip time.
 */
export async function fetchStatusWithRtt() {
  const t0 = performance.now();
  const data = await apiFetch("/api/status");
  const clientRttMs = Math.max(1, Math.round(performance.now() - t0));
  return { data, clientRttMs };
}
