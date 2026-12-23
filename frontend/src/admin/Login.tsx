import { useState, type FormEvent } from 'react';
import { Navigate, useLocation, useNavigate } from 'react-router-dom';
import { useAuth } from '../auth/AuthContext';
import { useTheme } from '../lib/theme';

export function Login() {
  useTheme('admin');
  const { user, login } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const from = (location.state as { from?: string } | null)?.from ?? '/admin/dashboard';

  if (user) return <Navigate to={from} replace />;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!username.trim() || !password) {
      setError('请输入用户名和密码');
      return;
    }
    setBusy(true);
    setError('');
    try {
      await login(username.trim(), password);
      navigate(from, { replace: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : '登录失败');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login-shell">
      <form className="login-card" onSubmit={(event) => void submit(event)}>
        <div className="admin-brand" style={{ borderBottom: 'none', paddingBottom: 6 }}>
          <span className="mark">灵</span>
          <div>
            <strong>灵山智游 · 运营后台</strong>
            <small>CONTENT DESK</small>
          </div>
        </div>
        <p className="sub">登录后可管理知识库、数字人形象与数据报告。</p>
        <div className="field">
          <label className="admin-label">用户名</label>
          <input className="admin-input" value={username} autoComplete="username" onChange={(event) => setUsername(event.target.value)} placeholder="admin" />
        </div>
        <div className="field">
          <label className="admin-label">密码</label>
          <input
            className="admin-input"
            type="password"
            value={password}
            autoComplete="current-password"
            onChange={(event) => setPassword(event.target.value)}
            placeholder="••••••"
          />
        </div>
        <div className="login-err">{error}</div>
        <button type="submit" className="admin-btn primary" style={{ width: '100%', minHeight: 42 }} disabled={busy}>
          {busy ? '登录中…' : '进入后台'}
        </button>
        <div className="login-hint">
          <span>默认账号 admin / admin（交接版）</span>
          <span>JWT · 2h</span>
        </div>
      </form>
    </div>
  );
}
