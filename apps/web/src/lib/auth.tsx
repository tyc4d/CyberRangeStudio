// Logged-in user shared by the whole app. Mirrors lib/scenario.tsx: a context, a provider and a hook.
// The token lives in localStorage (see AUTH_TOKEN_KEY in lib/api.ts); every request carries it.
import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { api, getAuthToken, setAuthLostHandler, setAuthToken, type AuthUser } from "./api";

const USER_KEY = "cr.auth.user";
const readUser = (): AuthUser | null => {
  if (!getAuthToken()) return null;
  try {
    const v = JSON.parse(localStorage.getItem(USER_KEY) ?? "null");
    return v && typeof v.username === "string" && (v.role === "student" || v.role === "instructor") ? v : null;
  } catch { return null; }
};
const writeUser = (u: AuthUser | null) => {
  try { u ? localStorage.setItem(USER_KEY, JSON.stringify(u)) : localStorage.removeItem(USER_KEY); } catch { /* storage unavailable */ }
};

interface AuthState {
  user: AuthUser | null;
  token: string | null;
  login: (username: string, password: string) => Promise<AuthUser>;
  logout: () => Promise<void>;
}

const Ctx = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  // The cached user shows the right shell at once; /me below confirms the session with the server.
  const [user, setUser] = useState<AuthUser | null>(readUser);
  const [token, setToken] = useState<string | null>(() => (readUser() ? getAuthToken() : null));

  const clear = useCallback(() => {
    setAuthToken(null);
    writeUser(null);
    setToken(null);
    setUser(null);
  }, []);

  useEffect(() => {
    setAuthLostHandler(clear);
    return () => setAuthLostHandler(null);
  }, [clear]);

  useEffect(() => {
    if (!getAuthToken()) return;
    // A 401 clears the session through the auth-lost handler. Other failures (backend offline) keep the cached user.
    api.auth.me().then((me) => { writeUser(me); setUser(me); }).catch(() => {});
  }, []);

  const login = useCallback(async (username: string, password: string) => {
    const r = await api.auth.login(username, password);
    const me: AuthUser = { username: r.username ?? username, role: r.role };
    setAuthToken(r.token);
    writeUser(me);
    setToken(r.token);
    setUser(me);
    return me;
  }, []);

  const logout = useCallback(async () => {
    try { await api.auth.logout(); } catch { /* end the local session anyway */ }
    clear();
  }, [clear]);

  return <Ctx.Provider value={{ user, token, login, logout }}>{children}</Ctx.Provider>;
}

export function useAuth(): AuthState {
  const v = useContext(Ctx);
  if (!v) throw new Error("useAuth outside AuthProvider");
  return v;
}
