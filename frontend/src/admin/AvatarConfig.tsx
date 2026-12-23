import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { adminApi } from '../api/endpoints';
import type { AreaSettings, AvatarInfo, CloneTask } from '../api/types';
import { Modal } from '../components/Modal';
import { EmptyState, ErrorState, Loading } from '../components/States';
import { useToast } from '../components/Toast';
import { useApi } from '../lib/hooks';
import { formatDate } from '../lib/format';

const CLONE_HINT = '视频克隆为预留能力：交接版后端未接入克隆模型，上传接口返回「数字人克隆未开通」。前端已按契约预留列表、上传、取消三个入口。';

interface AvatarForm {
  area_id: string;
  name: string;
  appearance: string;
  outfit: string;
  voice_id: string;
  speed: number;
  welcome_text: string;
}

const EMPTY_FORM: AvatarForm = {
  area_id: '',
  name: '小娟',
  appearance: '景区 AI 导游小娟：女性，面向游客，亲切自然',
  outfit: '景区讲解员服装',
  voice_id: '',
  speed: 1,
  welcome_text: '你好呀，我是景区的 AI 导游小娟。想先了解哪一处景点？',
};

export function AvatarConfig() {
  const { toast } = useToast();
  const areas = useApi(() => adminApi.areas(), []);
  const avatars = useApi(() => adminApi.avatars(), []);
  const voices = useApi(() => adminApi.voices(), []);
  const readyVoices = (voices.data?.items ?? []).filter((item) => item.status === 'ready');
  const voiceName = (voiceId: string) => {
    if (!voiceId) return '未绑定（使用 XMOV 默认音色）';
    return (voices.data?.items ?? []).find((item) => item.id === voiceId)?.name ?? voiceId;
  };
  const [editing, setEditing] = useState<AvatarInfo | null>(null);
  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState<AvatarForm>(EMPTY_FORM);
  const [busy, setBusy] = useState(false);

  const openCreate = () => {
    const firstArea = (areas.data ?? [])[0]?.id ?? '';
    setForm({ ...EMPTY_FORM, area_id: firstArea });
    setCreating(true);
  };

  const openEdit = (avatar: AvatarInfo) => {
    setForm({
      area_id: avatar.area_id,
      name: avatar.name,
      appearance: avatar.appearance,
      outfit: avatar.outfit,
      voice_id: avatar.voice_id,
      speed: avatar.speed,
      welcome_text: avatar.welcome_text,
    });
    setEditing(avatar);
  };

  const save = async () => {
    if (!form.area_id || !form.name.trim()) {
      toast('请选择景区并填写形象名称', 'error');
      return;
    }
    setBusy(true);
    try {
      if (editing) {
        await adminApi.patchAvatar(editing.id, { ...form, area_id: undefined });
        toast('形象配置已保存');
      } else {
        await adminApi.createAvatar(form);
        toast('形象已创建');
      }
      setEditing(null);
      setCreating(false);
      avatars.reload();
    } catch (err) {
      toast(err instanceof Error ? err.message : '保存失败', 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ display: 'grid', gap: 16 }}>
      <div className="admin-card">
        <div className="toolbar">
          <h2>数字人形象</h2>
          <span className="grow" />
          <button type="button" className="admin-btn primary" onClick={openCreate}>
            ＋ 新建形象
          </button>
        </div>
        {avatars.loading ? (
          <Loading />
        ) : avatars.error ? (
          <ErrorState message={avatars.error} onRetry={avatars.reload} />
        ) : !(avatars.data ?? []).length ? (
          <EmptyState title="还没有数字人形象" hint="每个景区至少需要一个形象，舞台上会按它渲染。" />
        ) : (
          <div className="stats" style={{ marginTop: 12 }}>
            {(avatars.data ?? []).map((avatar) => (
              <div key={avatar.id} className="admin-card" style={{ padding: 14, display: 'grid', gap: 8 }}>
                <div style={{ display: 'flex', alignItems: 'baseline', gap: 8 }}>
                  <b>{avatar.name}</b>
                  <span className={`chip ${avatar.status === 'active' ? '' : 'muted'}`}>{avatar.status === 'active' ? '启用中' : '未启用'}</span>
                  <span className="grow" />
                  <span style={{ fontSize: 11.5, color: '#7e93ae' }}>{avatar.area_id}</span>
                </div>
                <p style={{ fontSize: 12.5, color: '#9fb2c9', display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}>{avatar.appearance}</p>
                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', fontSize: 11.5, color: '#7e93ae' }}>
                  <span className="chip muted">音色 {voiceName(avatar.voice_id)}</span>
                  <span className="chip muted">语速 ×{avatar.speed}</span>
                  <span className="chip muted">更新 {formatDate(avatar.updated_at)}</span>
                </div>
                <div style={{ display: 'flex', gap: 6 }}>
                  <button type="button" className="admin-btn admin-btn-sm" onClick={() => openEdit(avatar)}>
                    编辑
                  </button>
                  <button
                    type="button"
                    className="admin-btn admin-btn-sm primary"
                    disabled={avatar.status === 'active'}
                    onClick={async () => {
                      try {
                        await adminApi.activateAvatar(avatar.id);
                        toast('已设为该景区的启用形象');
                        avatars.reload();
                      } catch (err) {
                        toast(err instanceof Error ? err.message : '启用失败', 'error');
                      }
                    }}
                  >
                    {avatar.status === 'active' ? '已启用' : '启用'}
                  </button>
                  <button
                    type="button"
                    className="admin-btn admin-btn-sm danger"
                    onClick={async () => {
                      if (!window.confirm(`删除形象「${avatar.name}」？舞台将回退为占位形象。`)) return;
                      try {
                        await adminApi.deleteAvatar(avatar.id);
                        toast('已删除');
                        avatars.reload();
                      } catch (err) {
                        toast(err instanceof Error ? err.message : '删除失败', 'error');
                      }
                    }}
                  >
                    删除
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="grid-2">
        <AreaSettingsCard areas={areas.data ?? []} onToast={toast} />
        <div className="admin-card">
          <div className="toolbar">
            <h2>声音与形象</h2>
            <span className="grow" />
            <Link className="admin-btn admin-btn-sm primary" to="/admin/voices">打开声音库</Link>
          </div>
          <p style={{ fontSize: 12.5, color: '#9fb2c9', marginTop: 8, lineHeight: 1.8 }}>
            声音库支持导入已训练成功的豆包 speaker_id、上传新样本训练独立音色，并把选中的声线设为某个景区的当前讲解音色。
            切换只改当前绑定，旧声线仍保留在库中。
          </p>
          <p style={{ fontSize: 12, color: '#7e93ae', marginTop: 8, lineHeight: 1.8 }}>
            第一版固定使用一个女性 XMOV 3D 形象，不在本页做多形象选择。
            XMOV 3D 的连接凭据、试播与渲染器切换就在下方的「XMOV 3D 接入」里，不再另开游客端联调页。
          </p>
        </div>
      </div>

      <Modal
        open={creating || !!editing}
        title={editing ? '编辑形象' : '新建形象'}
        sub="外观、服装与音色为文本配置；渲染端按 appearance/outfit 生成或选择素材。"
        onClose={() => {
          setCreating(false);
          setEditing(null);
        }}
        actions={
          <>
            <button type="button" className="admin-btn" onClick={() => (setCreating(false), setEditing(null))}>
              取消
            </button>
            <button type="button" className="admin-btn primary" disabled={busy} onClick={() => void save()}>
              {busy ? '保存中…' : '保存'}
            </button>
          </>
        }
      >
        <div style={{ display: 'grid', gap: 12 }}>
          <div>
            <label className="admin-label">归属景区</label>
            <select className="admin-select" disabled={!!editing} value={form.area_id} onChange={(event) => setForm((prev) => ({ ...prev, area_id: event.target.value }))}>
              <option value="">请选择…</option>
              {(areas.data ?? []).map((area) => (
                <option key={area.id} value={area.id}>
                  {area.name}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="admin-label">形象名称</label>
            <input className="admin-input" value={form.name} onChange={(event) => setForm((prev) => ({ ...prev, name: event.target.value }))} placeholder="如：讲解员小景" />
          </div>
          <div>
            <label className="admin-label">外观描述（appearance）</label>
            <textarea className="admin-textarea" style={{ minHeight: 80 }} value={form.appearance} onChange={(event) => setForm((prev) => ({ ...prev, appearance: event.target.value }))} />
          </div>
          <div>
            <label className="admin-label">服装（outfit）</label>
            <textarea className="admin-textarea" style={{ minHeight: 64 }} value={form.outfit} onChange={(event) => setForm((prev) => ({ ...prev, outfit: event.target.value }))} />
          </div>
          <div style={{ display: 'flex', gap: 10 }}>
            <div style={{ flex: 1 }}>
              <label className="admin-label">当前声线（来自声音库）</label>
              <select className="admin-select" value={form.voice_id} onChange={(event) => setForm((prev) => ({ ...prev, voice_id: event.target.value }))}>
                <option value="">未绑定（使用 XMOV 默认音色）</option>
                {readyVoices.map((voice) => (
                  <option key={voice.id} value={voice.id}>
                    {voice.name} · {voice.speaker_id}
                  </option>
                ))}
                {form.voice_id && !readyVoices.some((voice) => voice.id === form.voice_id) ? (
                  <option value={form.voice_id}>旧值：{form.voice_id}</option>
                ) : null}
              </select>
            </div>
            <div style={{ width: 120 }}>
              <label className="admin-label">语速</label>
              <input className="admin-input" type="number" step={0.05} min={0.8} max={1.5} value={form.speed} onChange={(event) => setForm((prev) => ({ ...prev, speed: Number(event.target.value) }))} />
            </div>
          </div>
          <div>
            <label className="admin-label">开场白（不传则用景区默认）</label>
            <textarea className="admin-textarea" style={{ minHeight: 64 }} value={form.welcome_text} onChange={(event) => setForm((prev) => ({ ...prev, welcome_text: event.target.value }))} />
          </div>
        </div>
      </Modal>
    </div>
  );
}

function AreaSettingsCard({ areas, onToast }: { areas: { id: string; name: string }[]; onToast: (text: string, kind?: 'info' | 'error') => void }) {
  const [areaId, setAreaId] = useState(areas[0]?.id ?? '');
  const settings = useApi(() => (areaId ? adminApi.areaSettings(areaId) : Promise.resolve(null as unknown as AreaSettings)), [areaId]);
  const [form, setForm] = useState({ enabled: true, welcome_text: '', scene_label: '' });
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (settings.data) {
      setForm({ enabled: Boolean(settings.data.enabled), welcome_text: settings.data.welcome_text, scene_label: settings.data.scene_label });
    }
  }, [settings.data]);

  const save = async () => {
    if (!areaId) return;
    setBusy(true);
    try {
      await adminApi.patchAreaSettings(areaId, form);
      onToast('景区场景设置已保存');
    } catch (err) {
      onToast(err instanceof Error ? err.message : '保存失败', 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="admin-card">
      <div className="toolbar">
        <h2>景区场景</h2>
        <span className="grow" />
        <select className="admin-select" style={{ width: 180 }} value={areaId} onChange={(event) => setAreaId(event.target.value)}>
          {areas.map((area) => (
            <option key={area.id} value={area.id}>
              {area.name}
            </option>
          ))}
        </select>
      </div>
      {settings.loading ? (
        <Loading />
      ) : (
        <div style={{ display: 'grid', gap: 10, marginTop: 10 }}>
          <label style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 13 }}>
            <input type="checkbox" checked={form.enabled} onChange={(event) => setForm((prev) => ({ ...prev, enabled: event.target.checked }))} />
            对游客开放该景区
          </label>
          <div>
            <label className="admin-label">场景标签</label>
            <input className="admin-input" value={form.scene_label} onChange={(event) => setForm((prev) => ({ ...prev, scene_label: event.target.value }))} />
          </div>
          <div>
            <label className="admin-label">默认开场白</label>
            <textarea className="admin-textarea" style={{ minHeight: 80 }} value={form.welcome_text} onChange={(event) => setForm((prev) => ({ ...prev, welcome_text: event.target.value }))} />
          </div>
          <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
            <button type="button" className="admin-btn primary" disabled={busy || !areaId} onClick={() => void save()}>
              保存设置
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

function CloneCard() {
  const tasks = useApi(() => adminApi.cloneTasks(), []);
  const [file, setFile] = useState<File | null>(null);
  const [authorize, setAuthorize] = useState(true);
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const rows = (tasks.data ?? []) as CloneTask[];

  const upload = async () => {
    if (!file) return;
    const form = new FormData();
    form.append('file', file);
    form.append('authorized', String(authorize));
    if (note) form.append('note', note);
    setBusy(true);
    try {
      await adminApi.createCloneTask(form);
      setFile(null);
      setNote('');
      tasks.reload();
    } catch (err) {
      setFailed(err instanceof Error ? err.message : '上传失败');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="admin-card">
      <div className="toolbar">
        <h2>视频克隆</h2>
        <span className="chip gold">预留</span>
      </div>
      <p style={{ fontSize: 12, color: '#7e93ae', marginTop: 6 }}>{CLONE_HINT}</p>
      {failed && (
        <p role="alert" style={{ fontSize: 12, color: '#f87171', marginTop: 8 }}>
          {failed}
        </p>
      )}
      <div className="toolbar" style={{ marginTop: 10 }}>
        <input className="admin-input" type="file" accept="video/*" onChange={(event) => setFile(event.target.files?.[0] ?? null)} />
        <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12.5, color: '#9fb2c9' }}>
          <input type="checkbox" checked={authorize} onChange={(event) => setAuthorize(event.target.checked)} />
          已获得肖像授权
        </label>
        <button type="button" className="admin-btn primary" disabled={!file || busy} onClick={() => void upload()}>
          {busy ? '上传中…' : '上传视频'}
        </button>
      </div>
      {rows.length ? (
        <table className="admin-table" style={{ marginTop: 10 }}>
          <thead>
            <tr>
              <th>任务</th>
              <th>类型</th>
              <th>状态</th>
              <th>进度</th>
              <th>创建时间</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((task) => (
              <tr key={task.id}>
                <td>#{task.id}</td>
                <td>{task.task_type}</td>
                <td>
                  <span className="chip muted">{task.status}</span>
                </td>
                <td className="num">{task.progress}%</td>
                <td>{formatDate(task.created_at)}</td>
                <td>
                  <button
                    type="button"
                    className="admin-btn admin-btn-sm"
                    disabled={task.status === 'done'}
                    onClick={async () => {
                      try {
                        await adminApi.cancelCloneTask(task.id);
                        tasks.reload();
                      } catch {
                        /* 预留接口，失败时忽略 */
                      }
                    }}
                  >
                    取消
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p style={{ fontSize: 12, color: '#7e93ae', marginTop: 10 }}>暂无克隆任务。</p>
      )}
    </div>
  );
}
