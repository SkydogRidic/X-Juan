import { useCallback, useEffect, useRef, useState } from 'react';

export interface ApiState<T> {
  data: T | null;
  loading: boolean;
  error: string | null;
}

/**
 * 极简请求 hook：fn 变化即重新请求；reload() 手动重试。
 * 只接受已缓存/幂等的 GET 场景，POST 请直接用 adminApi/publicApi。
 */
export function useApi<T>(fn: () => Promise<T>, deps: unknown[] = []): ApiState<T> & { reload: () => void } {
  const [state, setState] = useState<ApiState<T>>({ data: null, loading: true, error: null });
  const [tick, setTick] = useState(0);
  const fnRef = useRef(fn);
  fnRef.current = fn;

  useEffect(() => {
    let alive = true;
    setState((prev) => ({ ...prev, loading: true, error: null }));
    fnRef
      .current()
      .then((data) => {
        if (alive) setState({ data, loading: false, error: null });
      })
      .catch((err: unknown) => {
        if (alive) setState({ data: null, loading: false, error: err instanceof Error ? err.message : String(err) });
      });
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);

  const reload = useCallback(() => setTick((n) => n + 1), []);
  return { ...state, reload };
}

/** 每秒刷新的时钟（大屏 / 顶栏用）。 */
export function useNow(intervalMs = 1000): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), intervalMs);
    return () => window.clearInterval(timer);
  }, [intervalMs]);
  return now;
}

/** 会话 ID：同一浏览器同一场景复用，符合后端 `^[A-Za-z0-9_-]{1,64}$`。 */
export function useSessionId(areaId: string | null): string {
  const [sessionId, setSessionId] = useState('');
  useEffect(() => {
    if (!areaId) return;
    const key = `xj.session.${areaId}`;
    let id = sessionStorage.getItem(key) ?? '';
    if (!id) {
      id = crypto.randomUUID().replace(/-/g, '');
      sessionStorage.setItem(key, id);
    }
    setSessionId(id);
  }, [areaId]);
  return sessionId;
}
