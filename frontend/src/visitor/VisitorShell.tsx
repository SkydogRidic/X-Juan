import { useCallback, useEffect, useMemo, useState } from 'react';
import { NavLink, Outlet, useNavigate } from 'react-router-dom';
import { useTheme } from '../lib/theme';
import { useSessionId } from '../lib/hooks';
import { useApi } from '../lib/hooks';
import { publicApi } from '../api/endpoints';
import type { Scene } from '../api/types';
import { VisitorContext } from './VisitorContext';
import { useToast } from '../components/Toast';

const SCENE_KEY = 'xj.scene';

export function VisitorShell() {
  useTheme('visitor');
  const navigate = useNavigate();
  const { toast } = useToast();
  const { data: scenes, loading, error, reload } = useApi(() => publicApi.scenes(), []);
  const [sceneId, setSceneId] = useState<string>(() => sessionStorage.getItem(SCENE_KEY) ?? '');

  useEffect(() => {
    if (!scenes?.length) return;
    const enabled = scenes.filter((scene) => scene.enabled);
    if (!enabled.length) return;
    if (!enabled.some((scene) => scene.id === sceneId)) {
      setSceneId(enabled[0].id);
      sessionStorage.setItem(SCENE_KEY, enabled[0].id);
    }
  }, [scenes, sceneId]);

  const scene: Scene | null = useMemo(
    () => scenes?.find((item) => item.id === sceneId) ?? scenes?.[0] ?? null,
    [scenes, sceneId],
  );
  const sessionId = useSessionId(scene?.id ?? null);

  const switchScene = useCallback(
    (toAreaId: string) => {
      if (!scene || toAreaId === scene.id) return;
      setSceneId(toAreaId);
      sessionStorage.setItem(SCENE_KEY, toAreaId);
      publicApi
        .switchScene({ to_area_id: toAreaId, from_area_id: scene.id, session_id: sessionId })
        .then(() => toast(`已切换到「${scenes?.find((s) => s.id === toAreaId)?.name ?? toAreaId}」`))
        .catch(() => toast('场景已切换（上下文分段保留）', 'info'));
      navigate('/visitor/chat');
    },
    [scene, sessionId, scenes, toast, navigate],
  );

  return (
    <VisitorContext.Provider value={{ scenes: scenes ?? [], scene, sessionId, setSceneId: switchScene, reloadScenes: reload, scenesLoading: loading }}>
      <div className="visitor-shell">
        <header className="visitor-header">
          <NavLink to="/visitor/welcome" className="brand" aria-label="灵山智游首页">
            <span className="brand-mark">灵</span>
            <span>
              灵山智游
              <small>LINGSHAN · AI GUIDE</small>
            </span>
          </NavLink>
          {scene && (
            <span className="scene-pill" title={scene.intro}>
              <span className="status-dot" />
              {scene.scene_label || scene.name}
            </span>
          )}
          <div className="header-spacer" />
          <div className="header-actions">
            {scenes && scenes.length > 1 && (
              <select
                className="select"
                style={{ width: 168, minHeight: 38, fontSize: 13 }}
                value={scene?.id ?? ''}
                onChange={(event) => switchScene(event.target.value)}
                aria-label="切换景区场景"
              >
                {scenes.map((item) => (
                  <option key={item.id} value={item.id} disabled={!item.enabled}>
                    {item.name}
                  </option>
                ))}
              </select>
            )}
            <NavLink to="/admin/login" className="btn btn-sm btn-ghost" style={{ textDecoration: 'none' }}>
              管理后台
            </NavLink>
          </div>
        </header>

        <main className="visitor-main">
          {error ? (
            <div className="error-box">
              <span>场景加载失败：{error}</span>
              <button type="button" className="btn btn-sm btn-ghost" onClick={reload}>
                重试
              </button>
            </div>
          ) : loading || !scene ? (
            <div className="card" style={{ padding: 40 }}>
              <div className="skeleton" style={{ height: 22, width: '40%', marginBottom: 14 }} />
              <div className="skeleton" style={{ height: 14, width: '70%', marginBottom: 8 }} />
              <div className="skeleton" style={{ height: 14, width: '55%' }} />
            </div>
          ) : (
            <Outlet />
          )}
        </main>

        <nav className="visitor-nav" aria-label="导览导航">
          <NavLink to="/visitor/welcome" className={({ isActive }) => (isActive ? 'active' : '')}>
            ✦ 欢迎
          </NavLink>
          <NavLink to="/visitor/chat" className={({ isActive }) => (isActive ? 'active' : '')}>
            ◉ 对话
          </NavLink>
          <NavLink to="/visitor/route" className={({ isActive }) => (isActive ? 'active' : '')}>
            ⌁ 路线
          </NavLink>
          <NavLink to="/visitor/locate" className={({ isActive }) => (isActive ? 'active' : '')}>
            ⌖ 定位
          </NavLink>
        </nav>
      </div>
    </VisitorContext.Provider>
  );
}
