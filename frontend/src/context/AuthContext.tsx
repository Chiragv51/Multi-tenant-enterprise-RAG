"use client";

import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useState,
} from "react";
import { getMe, loginWithPassword } from "@/lib/api";
import type { MeResponse } from "@/lib/types";

const TOKEN_STORAGE_KEY = "rag_access_token";
const TENANT_STORAGE_KEY = "rag_tenant_hint";

interface AuthContextValue {
  token: string | null;
  user: MeResponse | null;
  tenantHint: string;
  loading: boolean;
  login: (tenant: string, email: string, password: string) => Promise<void>;
  logout: () => void;
  refreshMe: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | undefined>(undefined);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [token, setToken] = useState<string | null>(null);
  const [user, setUser] = useState<MeResponse | null>(null);
  const [tenantHint, setTenantHint] = useState<string>("");
  const [loading, setLoading] = useState<boolean>(true);

  const logout = useCallback(() => {
    if (typeof window !== "undefined") {
      localStorage.removeItem(TOKEN_STORAGE_KEY);
    }
    setToken(null);
    setUser(null);
  }, []);

  const refreshMe = useCallback(async () => {
    if (!token) return;
    try {
      const me = await getMe(token);
      setUser(me);
    } catch {
      logout();
    }
  }, [token, logout]);

  useEffect(() => {
    let active = true;
    async function hydrate() {
      if (typeof window === "undefined") return;
      const savedToken = localStorage.getItem(TOKEN_STORAGE_KEY);
      const savedTenant = localStorage.getItem(TENANT_STORAGE_KEY) || "";
      setTenantHint(savedTenant);

      if (!savedToken) {
        if (active) setLoading(false);
        return;
      }

      try {
        const me = await getMe(savedToken);
        if (active) {
          setToken(savedToken);
          setUser(me);
        }
      } catch {
        localStorage.removeItem(TOKEN_STORAGE_KEY);
        if (active) {
          setToken(null);
          setUser(null);
        }
      } finally {
        if (active) setLoading(false);
      }
    }
    hydrate();
    return () => {
      active = false;
    };
  }, []);

  const login = useCallback(
    async (tenant: string, email: string, password: string) => {
      const res = await loginWithPassword(tenant, email, password);
      const me = await getMe(res.access_token);
      if (typeof window !== "undefined") {
        localStorage.setItem(TOKEN_STORAGE_KEY, res.access_token);
        localStorage.setItem(TENANT_STORAGE_KEY, tenant);
      }
      setTenantHint(tenant);
      setToken(res.access_token);
      setUser(me);
    },
    []
  );

  return (
    <AuthContext.Provider
      value={{ token, user, tenantHint, loading, login, logout, refreshMe }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used within AuthProvider");
  }
  return ctx;
}
