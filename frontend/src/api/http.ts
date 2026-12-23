const API_BASE = (import.meta.env.VITE_API_BASE ?? 'http://127.0.0.1:8765').replace(/\/+$/, '');

const TOKEN_KEY = 'xj.token';
const REFRESH_KEY = 'xj.refresh';
const USER_KEY = 'xj.user';

export class ApiError extends Error {
  status: number;
  detail: unknown;

  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
  }
}

export function apiBase(): string {
  return API_BASE;
}

export function getToken(): string | null {
  return sessionStorage.getItem(TOKEN_KEY);
}

export function getRefreshToken(): string | null {
  return sessionStorage.getItem(REFRESH_KEY);
}

export function getStoredUser(): { user: string; role: string } | null {
  const raw = sessionStorage.getItem(USER_KEY);
  if (!raw) return null;
  try {
    return JSON.parse(raw) as { user: string; role: string };
  } catch {
    return null;
  }
}

export function storeAuth(access: string, refresh: string | null, user: { user: string; role: string }): void {
  sessionStorage.setItem(TOKEN_KEY, access);
  if (refresh) sessionStorage.setItem(REFRESH_KEY, refresh);
  sessionStorage.setItem(USER_KEY, JSON.stringify(user));
}

export function clearAuth(): void {
  sessionStorage.removeItem(TOKEN_KEY);
  sessionStorage.removeItem(REFRESH_KEY);
  sessionStorage.removeItem(USER_KEY);
}

let refreshing: Promise<boolean> | null = null;

async function refreshAccess(): Promise<boolean> {
  if (refreshing) return refreshing;
  const refresh = getRefreshToken();
  if (!refresh) return false;
  refreshing = (async () => {
    try {
      const res = await fetch(`${API_BASE}/api/admin/refresh`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ refresh_token: refresh }),
      });
      if (!res.ok) return false;
      const data = (await res.json()) as { access_token?: string; token?: string; refresh_token?: string };
      const next = data.access_token ?? data.token;
      if (!next) return false;
      sessionStorage.setItem(TOKEN_KEY, next);
      if (data.refresh_token) sessionStorage.setItem(REFRESH_KEY, data.refresh_token);
      return true;
    } catch {
      return false;
    } finally {
      refreshing = null;
    }
  })();
  return refreshing;
}

function errorDetail(body: unknown): string {
  if (!body || typeof body !== 'object') return '';
  const detail = (body as { detail?: unknown }).detail;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((d) => {
        if (d && typeof d === 'object') {
          const item = d as { msg?: string; loc?: unknown[] };
          const loc = Array.isArray(item.loc) ? item.loc.filter((x) => x !== 'body').join('.') : '';
          return `${loc}${loc ? ': ' : ''}${item.msg ?? JSON.stringify(d)}`;
        }
        return String(d);
      })
      .join('; ');
  }
  return '';
}

export interface RequestOptions {
  method?: string;
  body?: unknown;
  auth?: boolean;
  signal?: AbortSignal;
  raw?: boolean;
  headers?: Record<string, string>;
}

export async function api<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const isForm = opts.body instanceof FormData;
  const headers: Record<string, string> = { ...(opts.headers ?? {}) };
  if (!isForm && opts.body !== undefined) headers['Content-Type'] = 'application/json';
  const token = getToken();
  if (opts.auth !== false && token) headers.Authorization = `Bearer ${token}`;

  const send = (): Promise<Response> =>
    fetch(`${API_BASE}${path}`, {
      method: opts.method ?? 'GET',
      headers,
      body: isForm ? (opts.body as FormData) : opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      signal: opts.signal,
    });

  let res = await send();
  if (res.status === 401 && opts.auth !== false && getRefreshToken() && !path.includes('/login')) {
    const ok = await refreshAccess();
    if (ok) {
      const next = getToken();
      if (next) headers.Authorization = `Bearer ${next}`;
      res = await send();
    }
  }

  if (opts.raw) {
    if (!res.ok) {
      const text = await res.text();
      throw new ApiError(res.status, text || `请求失败（${res.status}）`);
    }
    return res as unknown as T;
  }

  const text = await res.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }

  if (!res.ok) {
    const detail = errorDetail(data);
    throw new ApiError(res.status, detail || `请求失败（${res.status}）`, data);
  }
  return data as T;
}

export async function downloadFile(path: string, filename: string): Promise<void> {
  const res = await api<Response>(path, { raw: true });
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}
