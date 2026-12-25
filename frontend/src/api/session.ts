// Session safety net: if the login has expired anyway (e.g. after 14 days without use), the page does NOT throw the user out.
// A small login dialog opens on the same page (components/ReloginDialog.tsx via AuthContext) and the failed request is
// repeated afterwards - so nothing (for example an unsaved form) is lost.

type Handler = () => Promise<boolean>;

let handler: Handler | null = null;
let pending: Promise<boolean> | null = null;

export function setReloginHandler(h: Handler | null): void {
  handler = h;
}

/** Opens the login dialog (once, even if many requests fail at the same time). Resolves true after a successful login. */
export function requestRelogin(): Promise<boolean> {
  if (!handler) return Promise.resolve(false);
  if (!pending) {
    pending = handler().finally(() => {
      pending = null;
    });
  }
  return pending;
}

/** Only real login problems count. */
export function isSessionProblem(detail: unknown): boolean {
  return typeof detail === "string" && /not authenticated|invalid or expired session|user not found/i.test(detail);
}

/** For fetch() calls (streamed answers): on a lost session ask for login, then repeat the request once. */
export async function fetchWithSession(make: () => Promise<Response>): Promise<Response> {
  const res = await make();
  if (res.status !== 401) return res;
  let detail: unknown;
  try {
    detail = (await res.clone().json()).detail;
  } catch {
    /* no JSON */
  }
  if (!isSessionProblem(detail)) return res;
  return (await requestRelogin()) ? make() : res;
}
