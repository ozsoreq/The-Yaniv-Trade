export const ENGINE = (process.env.NEXT_PUBLIC_ENGINE_URL ?? "http://localhost:8000").replace(/\/+$/, "");
export const KEY = "yaniv-session";
/** Sent after every saved change, so lists such as the change log can load again. */
export const CHANGED = "yaniv-changed";

export class ApiError extends Error {
  constructor(message: string, readonly status: number) { super(message); }
}

export const getToken = () => (typeof window === "undefined" ? "" : localStorage.getItem(KEY) ?? "");
export function setToken(t: string) {
  if (t) localStorage.setItem(KEY, t); else localStorage.removeItem(KEY);
  window.dispatchEvent(new Event("yaniv-auth"));
}

const PATIENCE_MS = 15_000; // a server that is down can leave a request waiting for minutes

async function send(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  const token = getToken();
  if (token) headers.set("authorization", `Bearer ${token}`);
  if (init.body) headers.set("content-type", "application/json");
  let r: Response;
  try {
    r = await fetch(ENGINE + path, { ...init, headers, cache: "no-store" });
  } catch {
    throw new ApiError("The engine did not answer. It may be starting up.", 0);
  }
  if (!r.ok) {
    let text = `The engine answered with error ${r.status}.`;
    try {
      const d = (await r.json()).detail;
      text = typeof d === "string" ? d : Array.isArray(d) ? d.map((x: { loc: string[]; msg: string }) => `${x.loc.at(-1)}: ${x.msg}`).join(". ") : text;
    } catch { /* not JSON */ }
    if (r.status === 401 && getToken() === token) setToken(""); // not when this tab has a newer session by now
    throw new ApiError(text, r.status);
  }
  if (init.method && init.method !== "GET") window.dispatchEvent(new Event(CHANGED));
  return r;
}

export const api = {
  get: async <T,>(path: string, patience = PATIENCE_MS): Promise<T> => (await send(path, { signal: AbortSignal.timeout(patience) })).json(),
  post: async <T = unknown,>(path: string, body: unknown = {}): Promise<T> => (await send(path, { method: "POST", body: JSON.stringify(body) })).json(),
  put: async <T = unknown,>(path: string, body: unknown): Promise<T> => (await send(path, { method: "PUT", body: JSON.stringify(body) })).json(),
  del: async <T = unknown,>(path: string): Promise<T> => (await send(path, { method: "DELETE" })).json(),
  async download(path: string, name: string, patience?: number) {
    save(await (await send(path, patience ? { signal: AbortSignal.timeout(patience) } : {})).blob(), name);
  },
};

/** Hand the browser a file. */
export function save(what: Blob | string, name: string) {
  const url = URL.createObjectURL(typeof what === "string" ? new Blob([what], { type: "text/plain" }) : what);
  Object.assign(document.createElement("a"), { href: url, download: name }).click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export const message = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong.");
