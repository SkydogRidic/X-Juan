import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';
import { adminApi } from '../api/endpoints';
import { clearAuth, getStoredUser, getToken, storeAuth } from '../api/http';

export type Section = 'dashboard' | 'knowledge' | 'avatar' | 'voices' | 'models' | 'skills' | 'reports' | 'screen' | 'system';

export const ROLE_LABELS: Record<string, string> = {
  super_admin: '超级管理员',
  operator: '运营管理员',
  analyst: '数据分析员',
  viewer: '只读访客',
};

const PERMISSIONS: Record<string, Section[]> = {
  super_admin: ['dashboard', 'knowledge', 'avatar', 'voices', 'models', 'skills', 'reports', 'screen', 'system'],
  admin: ['dashboard', 'knowledge', 'avatar', 'voices', 'models', 'skills', 'reports', 'screen'],
  operator: ['dashboard', 'knowledge', 'avatar', 'voices', 'skills'],
  analyst: ['dashboard', 'reports', 'screen'],
  viewer: ['dashboard'],
};

export function canAccess(role: string | null | undefined, section: Section): boolean {
  if (!role) return false;
  return (PERMISSIONS[role] ?? []).includes(section);
}

interface AuthState {
  user: string | null;
  role: string | null;
  ready: boolean;
}

interface AuthContextValue extends AuthState {
  login: (username: string, password: string) => Promise<void>;
  logout: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>(() => {
    const stored = getStoredUser();
    return { user: stored?.user ?? null, role: stored?.role ?? null, ready: false };
  });

  useEffect(() => {
    let alive = true;
    const token = getToken();
    if (!token) {
      setState((prev) => ({ ...prev, ready: true }));
      return () => {
        alive = false;
      };
    }
    adminApi
      .me()
      .then((me) => {
        if (!alive) return;
        storeAuth(token, null, { user: me.user, role: me.role });
        setState({ user: me.user, role: me.role, ready: true });
      })
      .catch(() => {
        if (!alive) return;
        clearAuth();
        setState({ user: null, role: null, ready: true });
      });
    return () => {
      alive = false;
    };
  }, []);

  const login = useCallback(async (username: string, password: string) => {
    const res = await adminApi.login(username, password);
    storeAuth(res.access_token ?? res.token, res.refresh_token, { user: res.user, role: res.role });
    setState({ user: res.user, role: res.role, ready: true });
  }, []);

  const logout = useCallback(() => {
    clearAuth();
    setState({ user: null, role: null, ready: true });
  }, []);

  const value = useMemo<AuthContextValue>(() => ({ ...state, login, logout }), [state, login, logout]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth 必须在 AuthProvider 内使用');
  return ctx;
}
