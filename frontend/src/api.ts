const TOKEN_KEY = "match_token";
export const getToken = () => localStorage.getItem(TOKEN_KEY);
export const setToken = (t: string) => localStorage.setItem(TOKEN_KEY, t);
export const clearToken = () => localStorage.removeItem(TOKEN_KEY);

export class ApiUnreachableError extends Error {
  constructor() {
    super("Cannot reach the Match API server. Start the services first (scripts\\start.ps1), then retry.");
  }
}

function csrfFromCookie(): string | null {
  const m = document.cookie.match(/(?:^|;\s*)match_csrf=([^;]+)/);
  return m ? decodeURIComponent(m[1]) : null;
}

async function req(path: string, init: RequestInit = {}): Promise<any> {
  const headers = new Headers(init.headers || {});
  // Browser auth is the HttpOnly cookie only. Never send a legacy localStorage
  // bearer: a stale pre-cookie token would shadow the valid cookie session
  // (the "token revoked" refresh loop). Programmatic clients use Bearer directly.
  localStorage.removeItem(TOKEN_KEY);
  const method = (init.method || "GET").toUpperCase();
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
    const csrf = csrfFromCookie();
    if (csrf) headers.set("X-CSRF-Token", csrf);
  }
  if (init.body && typeof init.body === "string") headers.set("Content-Type", "application/json");
  let res: Response;
  try {
    res = await fetch(path, { ...init, headers, credentials: "include" });
  } catch {
    throw new ApiUnreachableError();
  }
  const text = await res.text();
  let data: any = text;
  try { data = JSON.parse(text); } catch { /* csv/plain */ }
  if (!res.ok) {
    const rawDetail = data && typeof data === "object" ? data.detail : undefined;
    if (res.status === 404 && (rawDetail === "Not Found" || text.includes("<html"))) {
      throw new ApiUnreachableError();
    }
    const msg = rawDetail || (data && data.message) || res.statusText;
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return data;
}
export const api = {
  get: (p: string) => req(p),
  post: (p: string, body: any = {}) => req(p, { method: "POST", body: JSON.stringify(body) }),
  patch: (p: string, body: any = {}) => req(p, { method: "PATCH", body: JSON.stringify(body) }),
  del: (p: string) => req(p, { method: "DELETE" }),
  postForm: (p: string, form: FormData) => req(p, { method: "POST", body: form }),
};
export const fmtAmount = (v: any) => (v === null || v === undefined ? "—" : String(v));
export const fmtEv = (ev: any) => (ev ? Object.entries(ev).map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : v}`).join(" · ") : "—");
