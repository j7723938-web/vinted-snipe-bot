import axios, { isAxiosError, type InternalAxiosRequestConfig } from "axios";
import { isSessionProblem, requestRelogin } from "./session";

// The access token itself lives in an httpOnly cookie the browser attaches
// automatically (withCredentials) - JS never sees it. The CSRF token cookie
// is deliberately readable so we can echo it back as a header, per the
// double-submit pattern implemented in backend/auth/deps.py.
function readCookie(name: string): string | null {
  const match = document.cookie.match(new RegExp(`(?:^|; )${name}=([^;]*)`));
  return match ? decodeURIComponent(match[1]) : null;
}

export const api = axios.create({
  baseURL: "/api",
  withCredentials: true,
});

api.interceptors.request.use((config) => {
  const method = (config.method ?? "get").toLowerCase();
  if (["post", "put", "patch", "delete"].includes(method)) {
    const csrf = readCookie("csrf_token");
    if (csrf) {
      config.headers["X-CSRF-Token"] = csrf;
    }
  }
  return config;
});

// Lost session (cookie expired): ask for login on the same page and repeat the request once instead of failing.
api.interceptors.response.use(undefined, async (error: unknown) => {
  if (isAxiosError(error) && error.response?.status === 401 && error.config) {
    const cfg = error.config as InternalAxiosRequestConfig & { _relogin?: boolean };
    const detail = (error.response.data as { detail?: unknown } | undefined)?.detail;
    if (!cfg._relogin && isSessionProblem(detail) && !/\/auth\/(login|me|logout)$/.test(cfg.url ?? "")) {
      cfg._relogin = true;
      if (await requestRelogin()) return api(cfg);
    }
  }
  return Promise.reject(error);
});

export function wsUrl(path: string): string {
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${window.location.host}${path}`;
}

/** Turns an axios error into a readable message, instead of a generic
 * "something went wrong" that hides FastAPI's actual `detail` field
 * (a plain string for most errors, or a list of {msg, loc} objects for
 * 422 Pydantic validation errors). */
export function apiErrorMessage(err: unknown, fallback = "Etwas ist schiefgelaufen."): string {
  if (isAxiosError(err)) {
    const detail = (err.response?.data as { detail?: unknown } | undefined)?.detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      return detail
        .map((d) => (d && typeof d === "object" && "msg" in d ? String((d as { msg: unknown }).msg) : JSON.stringify(d)))
        .join("; ");
    }
    if (err.response?.status === 403) return "Keine Berechtigung (Sitzung abgelaufen? Bitte neu anmelden).";
    if (err.response?.status === 429) return "Zu viele Versuche - bitte kurz warten.";
    if (!err.response) return "Server nicht erreichbar.";
  }
  return fallback;
}
