import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { isAxiosError } from "axios";
import { api } from "../api/client";
import { requestRelogin, setReloginHandler } from "../api/session";
import ReloginDialog from "../components/ReloginDialog";
import type { User } from "../types";

interface AuthContextValue {
  user: User | null;
  loading: boolean;
  login: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | undefined>(undefined);

const KEEPALIVE_MS = 10 * 60 * 1000;

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const [relogin, setRelogin] = useState(false);
  const userRef = useRef<User | null>(null);
  const resolver = useRef<((ok: boolean) => void) | null>(null);

  useEffect(() => {
    userRef.current = user;
  }, [user]);

  useEffect(() => {
    api
      .get<User>("/auth/me")
      .then((res) => setUser(res.data))
      .catch(() => setUser(null))
      .finally(() => setLoading(false));
  }, []);

  // Session safety net: only for someone who WAS logged in on this page (on the login page there is nothing to restore).
  useEffect(() => {
    setReloginHandler(() => {
      if (!userRef.current) return Promise.resolve(false);
      return new Promise<boolean>((resolve) => {
        resolver.current = resolve;
        setRelogin(true);
      });
    });
    return () => setReloginHandler(null);
  }, []);

  // Keep-alive: any /api call renews the sliding session (backend/auth/session.py). Also check when the tab comes back,
  // so an expired session is noticed BEFORE the user types something.
  const ping = useCallback(async () => {
    if (!userRef.current) return;
    try {
      await api.get("/auth/me");
    } catch (e) {
      if (isAxiosError(e) && e.response?.status === 401) void requestRelogin();
    }
  }, []);

  useEffect(() => {
    if (!user) return;
    const t = setInterval(ping, KEEPALIVE_MS);
    const onVisible = () => {
      if (document.visibilityState === "visible") void ping();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      clearInterval(t);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [user, ping]);

  function finishRelogin(ok: boolean) {
    setRelogin(false);
    resolver.current?.(ok);
    resolver.current = null;
  }

  async function login(username: string, password: string) {
    const res = await api.post<User>("/auth/login", { username, password });
    setUser(res.data);
  }

  async function logout() {
    await api.post("/auth/logout");
    setUser(null);
  }

  return (
    <AuthContext.Provider value={{ user, loading, login, logout }}>
      {children}
      {relogin && <ReloginDialog username={user?.username ?? ""} onDone={() => finishRelogin(true)} onCancel={() => finishRelogin(false)} />}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used within AuthProvider");
  return ctx;
}
