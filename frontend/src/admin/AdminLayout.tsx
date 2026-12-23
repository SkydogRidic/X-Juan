import { useEffect, useState } from 'react';
import { NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom';
import { canAccess, ROLE_LABELS, useAuth, type Section } from '../auth/AuthContext';
import { adminApi } from '../api/endpoints';
import { useApi } from '../lib/hooks';
import { useTheme } from '../lib/theme';
import { XmovSettings } from './XmovSettings';

const NAV: { section: Section; path: string; label: string; icon: string }[] = [
  { section: 'dashboard', path: '/admin/dashboard', label: '运营总览', icon: '◈' },
  { section: 'knowledge', path: '/admin/knowledge', label: '知识库', icon: '▤' },
  { section: 'avatar', path: '/admin/avatar', label: '数字人', icon: '◉' },
  { section: 'voices', path: '/admin/voices', label: '声音库', icon: '♫' },
  { section: 'skills', path: '/admin/skills', label: '技能与人设', icon: '✦' },
  { section: 'models', path: '/admin/models', label: '模型设置', icon: '⚡' },
  { section: 'reports', path: '/admin/reports', label: '数据报告', icon: '▥' },
  { section: 'screen', path: '/admin/screen', label: '数据大屏', icon: '▩' },
  { section: 'system', path: '/admin/system', label: '系统管理', icon: '⚙' },
];

const TITLES: Record<string, string> = {
  '/admin/dashboard': '运营总览',
  '/admin/knowledge': '知识库管理',
  '/admin/avatar': '数字人配置',
  '/admin/voices': '声音库',
  '/admin/skills': '技能与人设',
  '/admin/models': '大模型设置',
  '/admin/reports': '数据报告',
  '/admin/screen': '数据大屏',
  '/admin/system': '系统管理',
};

export function AdminLayout() {
  useTheme('admin');
  const { user, role, logout } = useAuth();
  const location = useLocation();
  const navigate = useNavigate();

  const section = (NAV.find((item) => location.pathname.startsWith(item.path))?.section ?? 'dashboard') as Section;
  const allowed = canAccess(role, section);
  const allowedNav = NAV.filter((item) => canAccess(role, item.section));
  const isAvatarPage = location.pathname.startsWith('/admin/avatar');
  const [visitedAvatar, setVisitedAvatar] = useState(isAvatarPage);
  // 首次进入数字人页才挂载；离开后保留挂载并隐藏，XMOV 会话/模型不会因去声音库而重建。
  useEffect(() => {
    if (isAvatarPage) setVisitedAvatar(true);
  }, [isAvatarPage]);
  const xmovAreas = useApi(() => adminApi.areas(), []);
  const xmovAvatars = useApi(() => adminApi.avatars(), []);
  const xmovVoices = useApi(() => adminApi.voices(), []);
  // 从声音库改了绑定回来时刷新数据；值没变时 XmovSettings 的依赖不变，不会重连。
  useEffect(() => {
    if (!isAvatarPage || !visitedAvatar) return;
    xmovAreas.reload();
    xmovAvatars.reload();
    xmovVoices.reload();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isAvatarPage]);

  const signOut = () => {
    logout();
    navigate('/admin/login', { replace: true });
  };

  return (
    <div className="admin-shell">
      <aside className="admin-sidebar">
        <div className="admin-brand">
          <span className="mark">灵</span>
          <div>
            <strong>灵山智游</strong>
            <small>CONTENT DESK</small>
          </div>
        </div>
        <nav className="admin-nav">
          {allowedNav.map((item) => (
            <NavLink key={item.path} to={item.path} className={({ isActive }) => (isActive ? 'active' : '')}>
              <span className="ic">{item.icon}</span>
              {item.label}
            </NavLink>
          ))}
          {/* 同标签页预览：先卸载管理员页，释放 XMOV 驱动会话，避免账号并发占满。 */}
          <a href="/visitor/welcome">
            <span className="ic">↗</span> 游客端预览
          </a>
        </nav>
        <div className="admin-foot">
          后端 API · /api
          <br />
          身份：{role ? ROLE_LABELS[role] ?? role : '—'}
          <br />
          接口交付包 v1.0
        </div>
      </aside>

      <div className="admin-main">
        <header className="admin-topbar">
          <h1>{TITLES[location.pathname] ?? '运营后台'}</h1>
          <span className="crumb">灵山智游 / {TITLES[location.pathname] ?? '—'}</span>
          <span className="grow" />
          <span className="user-chip">
            <b>{user}</b>
            <span className="chip dark">{role ? ROLE_LABELS[role] ?? role : '—'}</span>
          </span>
          <button type="button" className="admin-btn admin-btn-sm" onClick={signOut}>
            退出
          </button>
        </header>
        <div className="admin-content">
          {allowed ? (
            <Outlet />
          ) : (
            <div className="admin-card">
              <h2>没有访问权限</h2>
              <p className="sub">当前角色（{role ? ROLE_LABELS[role] ?? role : '未知'}）无法访问该模块，请使用其他账号或联系超级管理员。</p>
            </div>
          )}
          {allowed && visitedAvatar ? (
            <div style={{ display: isAvatarPage ? 'block' : 'none' }}>
              <XmovSettings areas={xmovAreas.data ?? []} avatars={xmovAvatars.data ?? []} voices={xmovVoices.data?.items ?? []} />
            </div>
          ) : null}
        </div>
      </div>
    </div>
  );
}
