import { useState } from 'react';
import { adminApi } from '../api/endpoints';
import type { ApiKey, AuditEntry, SystemUser } from '../api/types';
import { Modal } from '../components/Modal';
import { EmptyState, ErrorState, Loading } from '../components/States';
import { useToast } from '../components/Toast';
import { useApi } from '../lib/hooks';
import { formatDate } from '../lib/format';
import { ROLE_LABELS } from '../auth/AuthContext';

type Tab = 'users' | 'audit' | 'keys';

export function System() {
  const [tab, setTab] = useState<Tab>('users');
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <div className="tabs">
        <button type="button" className={tab === 'users' ? 'active' : ''} onClick={() => setTab('users')}>
          用户与角色
        </button>
        <button type="button" className={tab === 'audit' ? 'active' : ''} onClick={() => setTab('audit')}>
          操作审计
        </button>
        <button type="button" className={tab === 'keys' ? 'active' : ''} onClick={() => setTab('keys')}>
          API Key
        </button>
      </div>
      {tab === 'users' && <UsersTab />}
      {tab === 'audit' && <AuditTab />}
      {tab === 'keys' && <KeysTab />}
    </div>
  );
}

function UsersTab() {
  const { toast } = useToast();
  const users = useApi(() => adminApi.users(), []);
  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState({ username: '', password: '', role: 'operator' });
  const [resetting, setResetting] = useState<SystemUser | null>(null);
  const [newPassword, setNewPassword] = useState('');
  const [busy, setBusy] = useState(false);

  const create = async () => {
    setBusy(true);
    try {
      await adminApi.createUser(form);
      toast('用户已创建');
      setCreating(false);
      setForm({ username: '', password: '', role: 'operator' });
      users.reload();
    } catch (err) {
      toast(err instanceof Error ? err.message : '创建失败', 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="admin-card" style={{ padding: 0 }}>
      <div className="toolbar" style={{ padding: 14 }}>
        <h2>系统用户</h2>
        <span className="grow" />
        <button type="button" className="admin-btn primary" onClick={() => setCreating(true)}>
          ＋ 新建用户
        </button>
      </div>
      {users.loading ? (
        <Loading />
      ) : users.error ? (
        <ErrorState message={users.error} onRetry={users.reload} />
      ) : (
        <table className="admin-table">
          <thead>
            <tr>
              <th>用户名</th>
              <th>角色</th>
              <th>状态</th>
              <th>失败次数</th>
              <th>最近登录</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {(users.data ?? []).map((user) => (
              <tr key={user.id}>
                <td>{user.username}</td>
                <td>
                  <span className="chip">{ROLE_LABELS[user.role] ?? user.role}</span>
                </td>
                <td>
                  <span className={`chip ${user.status === 'active' ? '' : 'muted'}`}>{user.status === 'active' ? '正常' : '已禁用'}</span>
                </td>
                <td className="num">{user.failed_attempts}</td>
                <td>{user.last_login_at ? formatDate(user.last_login_at) : '—'}</td>
                <td>
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    <button type="button" className="admin-btn admin-btn-sm" onClick={() => setResetting(user)}>
                      重置密码
                    </button>
                    <button
                      type="button"
                      className="admin-btn admin-btn-sm"
                      onClick={async () => {
                        try {
                          await adminApi.patchUser(user.id, { status: user.status === 'active' ? 'disabled' : 'active' });
                          users.reload();
                        } catch (err) {
                          toast(err instanceof Error ? err.message : '操作失败', 'error');
                        }
                      }}
                    >
                      {user.status === 'active' ? '禁用' : '启用'}
                    </button>
                    <button
                      type="button"
                      className="admin-btn admin-btn-sm danger"
                      onClick={async () => {
                        if (!window.confirm(`删除用户「${user.username}」？`)) return;
                        try {
                          await adminApi.deleteUser(user.id);
                          toast('已删除');
                          users.reload();
                        } catch (err) {
                          toast(err instanceof Error ? err.message : '删除失败', 'error');
                        }
                      }}
                    >
                      删除
                    </button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <Modal
        open={creating}
        title="新建用户"
        onClose={() => setCreating(false)}
        actions={
          <>
            <button type="button" className="admin-btn" onClick={() => setCreating(false)}>
              取消
            </button>
            <button type="button" className="admin-btn primary" disabled={busy} onClick={() => void create()}>
              {busy ? '创建中…' : '创建'}
            </button>
          </>
        }
      >
        <div style={{ display: 'grid', gap: 12 }}>
          <div>
            <label className="admin-label">用户名</label>
            <input className="admin-input" value={form.username} onChange={(event) => setForm((prev) => ({ ...prev, username: event.target.value }))} />
          </div>
          <div>
            <label className="admin-label">初始密码（≥8 位，含字母和数字）</label>
            <input className="admin-input" type="password" value={form.password} onChange={(event) => setForm((prev) => ({ ...prev, password: event.target.value }))} />
          </div>
          <div>
            <label className="admin-label">角色</label>
            <select className="admin-select" value={form.role} onChange={(event) => setForm((prev) => ({ ...prev, role: event.target.value }))}>
              {Object.entries(ROLE_LABELS).map(([key, label]) => (
                <option key={key} value={key}>
                  {label}
                </option>
              ))}
            </select>
          </div>
        </div>
      </Modal>

      <Modal
        open={!!resetting}
        title="重置密码"
        sub={resetting?.username}
        onClose={() => setResetting(null)}
        actions={
          <>
            <button type="button" className="admin-btn" onClick={() => setResetting(null)}>
              取消
            </button>
            <button
              type="button"
              className="admin-btn primary"
              disabled={!resetting || newPassword.length < 8}
              onClick={async () => {
                if (!resetting) return;
                try {
                  await adminApi.patchUser(resetting.id, { password: newPassword });
                  toast('密码已重置');
                  setResetting(null);
                  setNewPassword('');
                } catch (err) {
                  toast(err instanceof Error ? err.message : '重置失败', 'error');
                }
              }}
            >
              确认重置
            </button>
          </>
        }
      >
        <div>
          <label className="admin-label">新密码</label>
          <input className="admin-input" type="password" value={newPassword} onChange={(event) => setNewPassword(event.target.value)} />
        </div>
      </Modal>
    </div>
  );
}

function AuditTab() {
  const [actor, setActor] = useState('');
  const [action, setAction] = useState('');
  const list = useApi(() => adminApi.audit({ actor: actor || undefined, action: action || undefined, limit: 200 }), [actor, action]);
  const rows: AuditEntry[] = (list.data ?? []) as AuditEntry[];

  return (
    <div style={{ display: 'grid', gap: 14 }}>
      <div className="toolbar">
        <input className="admin-input" style={{ width: 200 }} placeholder="按操作人过滤" value={actor} onChange={(event) => setActor(event.target.value)} />
        <input className="admin-input" style={{ width: 220 }} placeholder="按动作过滤（如 chunk.approve）" value={action} onChange={(event) => setAction(event.target.value)} />
        <span className="sub" style={{ fontSize: 12 }}>
          只读审计流，记录管理端全部写操作。
        </span>
      </div>
      <div className="admin-card" style={{ padding: 0 }}>
        {list.loading ? (
          <Loading />
        ) : !rows.length ? (
          <EmptyState title="暂无审计记录" />
        ) : (
          <table className="admin-table">
            <thead>
              <tr>
                <th>时间</th>
                <th>操作人</th>
                <th>动作</th>
                <th>对象</th>
                <th>详情</th>
                <th>IP</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.id}>
                  <td style={{ whiteSpace: 'nowrap' }}>{formatDate(row.created_at)}</td>
                  <td>
                    {row.actor} <span className="chip muted">{row.role}</span>
                  </td>
                  <td style={{ fontFamily: 'ui-monospace, monospace', fontSize: 12 }}>{row.action}</td>
                  <td>
                    {row.target_type}#{row.target_id}
                  </td>
                  <td style={{ maxWidth: 320, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={row.detail}>
                    {row.detail || '—'}
                  </td>
                  <td style={{ fontSize: 11.5, color: '#7e93ae' }}>{row.ip}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

function KeysTab() {
  const { toast } = useToast();
  const keys = useApi(() => adminApi.apiKeys(), []);
  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState({ client_name: '', daily_limit: 1000 });
  const [created, setCreated] = useState<ApiKey | null>(null);
  const [busy, setBusy] = useState(false);

  const create = async () => {
    setBusy(true);
    try {
      const key = await adminApi.createApiKey({ client_name: form.client_name, daily_limit: form.daily_limit });
      setCreated(key);
      setCreating(false);
      keys.reload();
    } catch (err) {
      toast(err instanceof Error ? err.message : '创建失败', 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="admin-card" style={{ padding: 0 }}>
      <div className="toolbar" style={{ padding: 14 }}>
        <h2>API Key</h2>
        <span className="grow" />
        <button type="button" className="admin-btn primary" onClick={() => setCreating(true)}>
          ＋ 创建 Key
        </button>
      </div>
      <p style={{ padding: '0 14px 8px', fontSize: 12, color: '#7e93ae' }}>用于开放「问答 API」供第三方系统调用；明文只在创建时展示一次。</p>
      {keys.loading ? (
        <Loading />
      ) : (
        <table className="admin-table">
          <thead>
            <tr>
              <th>名称</th>
              <th>前缀</th>
              <th>状态</th>
              <th>今日用量</th>
              <th>日限额</th>
              <th>创建时间</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {(keys.data ?? []).map((key) => (
              <tr key={key.id}>
                <td>{key.client_name}</td>
                <td style={{ fontFamily: 'ui-monospace, monospace', fontSize: 12 }}>{key.prefix}…</td>
                <td>
                  <span className={`chip ${key.status === 'active' ? '' : 'muted'}`}>{key.status === 'active' ? '启用' : '停用'}</span>
                </td>
                <td className="num">{key.used_today ?? 0}</td>
                <td>
                  <input
                    className="admin-input"
                    style={{ width: 100, padding: '4px 8px' }}
                    type="number"
                    defaultValue={key.daily_limit}
                    onBlur={async (event) => {
                      const value = Number(event.target.value);
                      if (!value || value === key.daily_limit) return;
                      try {
                        await adminApi.patchApiKey(key.id, { daily_limit: value });
                        keys.reload();
                      } catch (err) {
                        toast(err instanceof Error ? err.message : '更新失败', 'error');
                      }
                    }}
                  />
                </td>
                <td>{formatDate(key.created_at)}</td>
                <td>
                  <button
                    type="button"
                    className="admin-btn admin-btn-sm"
                    onClick={async () => {
                      try {
                        await adminApi.patchApiKey(key.id, { status: key.status === 'active' ? 'disabled' : 'active' });
                        keys.reload();
                      } catch (err) {
                        toast(err instanceof Error ? err.message : '操作失败', 'error');
                      }
                    }}
                  >
                    {key.status === 'active' ? '停用' : '启用'}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <Modal
        open={creating}
        title="创建 API Key"
        onClose={() => setCreating(false)}
        actions={
          <>
            <button type="button" className="admin-btn" onClick={() => setCreating(false)}>
              取消
            </button>
            <button type="button" className="admin-btn primary" disabled={busy} onClick={() => void create()}>
              {busy ? '创建中…' : '创建'}
            </button>
          </>
        }
      >
        <div style={{ display: 'grid', gap: 12 }}>
          <div>
            <label className="admin-label">调用方名称</label>
            <input className="admin-input" value={form.client_name} onChange={(event) => setForm((prev) => ({ ...prev, client_name: event.target.value }))} />
          </div>
          <div>
            <label className="admin-label">每日调用上限</label>
            <input className="admin-input" type="number" min={1} value={form.daily_limit} onChange={(event) => setForm((prev) => ({ ...prev, daily_limit: Number(event.target.value) }))} />
          </div>
        </div>
      </Modal>

      <Modal
        open={!!created}
        title="API Key 已创建"
        sub="请立即保存，关闭后无法再次查看明文。"
        onClose={() => setCreated(null)}
        actions={
          <button type="button" className="admin-btn primary" onClick={() => setCreated(null)}>
            我已保存
          </button>
        }
      >
        <pre
          style={{
            background: 'rgba(43, 227, 245, 0.08)',
            border: '1px solid rgba(43, 227, 245, 0.25)',
            borderRadius: 8,
            padding: 14,
            fontSize: 13,
            wordBreak: 'break-all',
            color: '#bff8ff',
          }}
        >
          {created?.plain_key ?? '（后端未返回明文）'}
        </pre>
        <p style={{ fontSize: 12, color: '#7e93ae', marginTop: 10 }}>
          调用方式：<code>Authorization: Bearer &lt;key&gt;</code>
        </p>
      </Modal>
    </div>
  );
}
