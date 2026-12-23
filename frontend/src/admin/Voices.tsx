import { useEffect, useMemo, useState } from 'react';
import { adminApi, publicApi } from '../api/endpoints';
import type { AvatarInfo, AreaPublic, VoiceInfo, VoiceProviderStatus } from '../api/types';
import { ErrorState, Loading } from '../components/States';
import { useToast } from '../components/Toast';
import { useApi } from '../lib/hooks';
import { formatDate } from '../lib/format';

const SAMPLE_TEXT = '你好，我是景区 AI 导游小娟。今天想先了解哪一处景点？';
type VoiceTab = 'local' | 'doubao';
type DoubaoWay = 'import' | 'train';

function statusLabel(status: string): string {
  if (status === 'ready') return '可用';
  if (status === 'training') return '训练中';
  if (status === 'failed') return '失败';
  return status;
}

function sourceLabel(item: VoiceInfo): string {
  if (item.provider === 'local_f5') return '开源 F5-TTS · 本机';
  if (item.provider.startsWith('local_')) return '旧版开源声线（音色较差，建议重建）';
  return item.source === 'train' ? '豆包 · 新训练' : '豆包 · 导入';
}

export function Voices() {
  const { toast } = useToast();
  const voices = useApi(() => adminApi.voices(), []);
  const areas = useApi(() => adminApi.areas(), []);
  const [tab, setTab] = useState<VoiceTab>('local');
  const [doubaoWay, setDoubaoWay] = useState<DoubaoWay>('import');
  const [areaId, setAreaId] = useState('');
  const [areaAvatar, setAreaAvatar] = useState<AvatarInfo | null>(null);
  const [providerOpen, setProviderOpen] = useState(false);
  const [providerForm, setProviderForm] = useState({
    api_key: '', app_id: '', access_token: '', base_url: 'https://openspeech.bytedance.com',
  });
  const [providerBusy, setProviderBusy] = useState(false);
  const [busyVoice, setBusyVoice] = useState<string | null>(null);
  const [importForm, setImportForm] = useState({
    name: '', speaker_id: '', speaker_kind: 'slot', authorized: false,
  });
  const [trainForm, setTrainForm] = useState({
    name: '', speaker_slot: '', reference_text: '', authorized: false,
  });
  const [sample, setSample] = useState<File | null>(null);
  const [formBusy, setFormBusy] = useState<'import' | 'train' | 'local' | null>(null);
  const [localForm, setLocalForm] = useState({ name: '', reference_text: '', authorized: false });
  const [localSample, setLocalSample] = useState<File | null>(null);

  const provider: VoiceProviderStatus | null = voices.data?.provider ?? null;
  const localTts = voices.data?.local ?? null;
  const items = useMemo(() => voices.data?.items ?? [], [voices.data]);
  const localVoices = useMemo(() => items.filter((item) => item.provider.startsWith('local_')), [items]);
  const doubaoVoices = useMemo(() => items.filter((item) => !item.provider.startsWith('local_')), [items]);
  const hasTraining = items.some((item) => item.status === 'training');

  useEffect(() => {
    if (areaId) return;
    const first = (areas.data ?? [])[0];
    if (first) setAreaId(first.id);
  }, [areas.data, areaId]);

  useEffect(() => {
    if (!areaId) return undefined;
    let cancelled = false;
    setAreaAvatar(null);
    publicApi.avatar(areaId).then((data) => { if (!cancelled) setAreaAvatar(data); }).catch(() => {
      if (!cancelled) setAreaAvatar(null);
    });
    return () => { cancelled = true; };
  }, [areaId, voices.data]);

  useEffect(() => {
    if (!hasTraining) return undefined;
    const timer = window.setInterval(() => voices.reload(), 4000);
    return () => window.clearInterval(timer);
  }, [hasTraining, voices.reload]);

  // 豆包页签下若还没有凭据，优先展开第 1 步，避免只填 speaker_id 后一直试听/检查报错。
  useEffect(() => {
    if (tab === 'doubao' && provider && !provider.configured) setProviderOpen(true);
  }, [tab, provider?.configured]);

  const currentVoice = areaAvatar?.voice ?? null;
  const activeVoiceId = areaAvatar?.voice_id || '';
  const areaName = (areas.data ?? []).find((area) => area.id === areaId)?.name ?? areaId;

  const openProvider = () => {
    const current = provider;
    setProviderForm({
      api_key: '', app_id: current?.app_id ?? '', access_token: '',
      base_url: current?.base_url || 'https://openspeech.bytedance.com',
    });
    setProviderOpen(true);
  };

  const saveProvider = async () => {
    setProviderBusy(true);
    try {
      const body: Record<string, string> = { base_url: providerForm.base_url.trim() };
      for (const key of ['api_key', 'app_id', 'access_token'] as const) {
        if (providerForm[key].trim()) body[key] = providerForm[key].trim();
      }
      const res = await adminApi.patchVoiceSettings(body);
      toast(res.configured ? `豆包语音凭据已保存：${res.message}` : '已保存，但凭据仍不完整');
      setProviderOpen(false);
      voices.reload();
    } catch (err) {
      toast(err instanceof Error ? err.message : '保存豆包语音凭据失败', 'error');
    } finally {
      setProviderBusy(false);
    }
  };

  const clearProviderPart = async (part: 'api_key' | 'legacy') => {
    if (!window.confirm(part === 'api_key' ? '清除后台保存的豆包语音 API Key？' : '清除旧版 AppID + Access Token？')) return;
    setProviderBusy(true);
    try {
      await adminApi.patchVoiceSettings(part === 'api_key' ? { clear_api_key: true } : { clear_legacy: true });
      voices.reload();
      toast('已清除');
    } catch (err) {
      toast(err instanceof Error ? err.message : '清除失败', 'error');
    } finally {
      setProviderBusy(false);
    }
  };

  const doImport = async () => {
    if (!importForm.authorized) {
      toast('请先勾选“已取得该声音的授权”', 'error');
      return;
    }
    setFormBusy('import');
    try {
      const item = await adminApi.importVoice({
        name: importForm.name.trim(),
        speaker_id: importForm.speaker_id.trim(),
        speaker_kind: importForm.speaker_kind,
        authorized: importForm.authorized,
      });
      toast(provider?.configured
        ? `已保存声线「${item.name}」，旧音色不会被覆盖`
        : `已保存声线「${item.name}」；还需要填写并保存豆包语音凭据才能试听/检查`);
      setImportForm({ name: '', speaker_id: '', speaker_kind: 'slot', authorized: false });
      voices.reload();
      if (!provider?.configured) setProviderOpen(true);
    } catch (err) {
      toast(err instanceof Error ? err.message : '导入声线失败', 'error');
    } finally {
      setFormBusy(null);
    }
  };

  const doTrain = async () => {
    if (!sample) {
      toast('请先选择一个声音样本文件', 'error');
      return;
    }
    if (!trainForm.authorized) {
      toast('请先勾选“已取得该声音的授权”', 'error');
      return;
    }
    const form = new FormData();
    form.append('name', trainForm.name.trim());
    form.append('authorized', String(trainForm.authorized));
    form.append('sample', sample);
    if (trainForm.speaker_slot.trim()) form.append('speaker_slot', trainForm.speaker_slot.trim());
    if (trainForm.reference_text.trim()) form.append('reference_text', trainForm.reference_text.trim());
    setFormBusy('train');
    try {
      const item = await adminApi.trainVoice(form);
      toast(`已创建独立音色「${item.name}」，正在训练`);
      setTrainForm({ name: '', speaker_slot: '', reference_text: '', authorized: false });
      setSample(null);
      voices.reload();
    } catch (err) {
      toast(err instanceof Error ? err.message : '提交训练失败', 'error');
    } finally {
      setFormBusy(null);
    }
  };

  const doLocal = async () => {
    if (!localSample) {
      toast('请先选择一个 WAV 参考音频', 'error');
      return;
    }
    if (!localForm.reference_text.trim()) {
      toast('请填写参考音频里逐字说的话；F5-TTS 需要音频和文字对应', 'error');
      return;
    }
    if (!localForm.authorized) {
      toast('请先勾选“已取得该声音的授权”', 'error');
      return;
    }
    const form = new FormData();
    form.append('name', localForm.name.trim());
    form.append('reference_text', localForm.reference_text.trim());
    form.append('authorized', String(localForm.authorized));
    form.append('sample', localSample);
    setFormBusy('local');
    try {
      const item = await adminApi.createLocalVoice(form);
      toast(`已添加 F5-TTS 声线「${item.name}」`);
      setLocalForm({ name: '', reference_text: '', authorized: false });
      setLocalSample(null);
      voices.reload();
    } catch (err) {
      toast(err instanceof Error ? err.message : '添加本机声线失败', 'error');
    } finally {
      setFormBusy(null);
    }
  };

  const audition = async (item: VoiceInfo) => {
    if (!item.provider.startsWith('local_') && !provider?.configured) {
      setTab('doubao');
      setProviderOpen(true);
      toast('还没有保存豆包语音凭据：请先在第 1 步填写并保存，再试听', 'error');
      return;
    }
    setBusyVoice(item.id);
    try {
      const blob = await adminApi.previewVoice(item.id, SAMPLE_TEXT);
      const url = URL.createObjectURL(blob);
      const audio = new Audio(url);
      audio.onended = () => URL.revokeObjectURL(url);
      audio.onerror = () => {
        URL.revokeObjectURL(url);
        toast('试听播放失败', 'error');
      };
      await audio.play();
    } catch (err) {
      toast(err instanceof Error ? err.message : '试听失败', 'error');
    } finally {
      setBusyVoice(null);
    }
  };

  const activate = async (item: VoiceInfo) => {
    if (!areaId) {
      toast('请先选择景区', 'error');
      return;
    }
    setBusyVoice(item.id);
    try {
      await adminApi.activateVoice(item.id, areaId);
      toast(`已把「${item.name}」设为 ${areaName} 的当前讲解音色`);
      voices.reload();
    } catch (err) {
      toast(err instanceof Error ? err.message : '切换失败', 'error');
    } finally {
      setBusyVoice(null);
    }
  };

  const check = async (item: VoiceInfo) => {
    if (!item.provider.startsWith('local_') && !provider?.configured) {
      setTab('doubao');
      setProviderOpen(true);
      toast('还没有保存豆包语音凭据：请先在第 1 步填写并保存，再检查', 'error');
      return;
    }
    setBusyVoice(item.id);
    try {
      const res = await adminApi.checkVoice(item.id);
      toast(`豆包侧状态：${res.status ?? '未知'}${res.model_type ? ` · model_type=${res.model_type}` : ''}${res.message ? ` · ${res.message}` : ''}`);
    } catch (err) {
      toast(err instanceof Error ? err.message : '检查失败', 'error');
    } finally {
      setBusyVoice(null);
    }
  };

  const remove = async (item: VoiceInfo) => {
    if (!window.confirm(`删除声线「${item.name}」？\n只删除本机声线记录和样本文件；豆包控制台里的远端音色不会删除。`)) return;
    setBusyVoice(item.id);
    try {
      await adminApi.deleteVoice(item.id);
      toast(`已删除声线「${item.name}」`);
      voices.reload();
    } catch (err) {
      toast(err instanceof Error ? err.message : '删除声线失败', 'error');
    } finally {
      setBusyVoice(null);
    }
  };

  const renderVoiceCard = (item: VoiceInfo) => {
    const local = item.provider.startsWith('local_');
    const current = item.id === activeVoiceId;
    return (
      <section className="admin-card" key={item.id} style={current ? { borderColor: 'rgba(52,211,153,.65)' } : undefined}>
        <div className="toolbar" style={{ alignItems: 'flex-start' }}>
          <div style={{ display: 'grid', gap: 8 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <b style={{ fontSize: 15 }}>{item.name}</b>
              <span className={`chip ${item.status === 'ready' ? '' : item.status === 'failed' ? 'gold' : 'muted'}`}>{statusLabel(item.status)}</span>
              <span className="chip muted">{sourceLabel(item)}</span>
              {current ? <span className="chip">当前景区正在使用</span> : null}
            </div>
            <div style={{ fontSize: 12, color: 'var(--muted)', lineHeight: 1.7 }}>
              {local
                ? <>参考音频：{item.sample_name || '本机 WAV'}（{Math.round((item.sample_bytes ?? 0) / 1024)} KB）</>
                : <>豆包 speaker_id：<code>{item.speaker_id}</code></>}
              {!local && item.sample_name ? <> · 样本 {item.sample_name}（{Math.round((item.sample_bytes ?? 0) / 1024)} KB）</> : null}
              {item.created_at ? <> · {formatDate(item.created_at)}</> : null}
            </div>
            {local ? (
              item.reference_text ? (
                <details>
                  <summary style={{ cursor: 'pointer', color: 'var(--muted)', fontSize: 12 }}>查看参考录音文字</summary>
                  <p style={{ margin: '4px 0 0', color: 'var(--muted)', fontSize: 12, whiteSpace: 'pre-wrap' }}>{item.reference_text}</p>
                </details>
              ) : <span style={{ fontSize: 12, color: '#f0b86e' }}>这条旧声线没有参考文字，请用 F5-TTS 重新创建。</span>
            ) : null}
            {item.status === 'training' ? (
              <div style={{ width: 320, maxWidth: '100%' }}>
                <div style={{ height: 7, borderRadius: 99, background: 'rgba(148,163,184,.18)', overflow: 'hidden' }}>
                  <div style={{ width: `${Math.min(100, Math.max(0, item.progress))}%`, height: '100%', background: 'var(--gold, #d9a441)' }} />
                </div>
                <span style={{ fontSize: 12, color: 'var(--muted)' }}>{item.progress}% · 等待豆包训练/查询状态；页面会自动刷新</span>
              </div>
            ) : null}
            {item.status === 'failed' && item.error ? (
              <div style={{ fontSize: 12, color: '#f87171', lineHeight: 1.7 }}>失败原因：{item.error}</div>
            ) : null}
          </div>
          <span className="grow" />
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', justifyContent: 'flex-end' }}>
            {item.status === 'ready' ? (
              <>
                <button type="button" className="admin-btn admin-btn-sm" disabled={busyVoice === item.id} onClick={() => void audition(item)}>
                  {busyVoice === item.id ? '处理中…' : '▶ 试听'}
                </button>
                <button type="button" className="admin-btn admin-btn-sm primary" disabled={busyVoice === item.id || !areaId || current} onClick={() => void activate(item)}>
                  {current ? '当前景区声线' : '设为当前景区声线'}
                </button>
                {!local ? (
                  <button type="button" className="admin-btn admin-btn-sm" disabled={busyVoice === item.id} onClick={() => void check(item)}>
                    检查豆包状态
                  </button>
                ) : null}
              </>
            ) : null}
            <button
              type="button"
              className="admin-btn admin-btn-sm danger"
              disabled={busyVoice === item.id || current || item.status === 'training'}
              title={current ? '当前景区正在使用，请先切换到其他声线' : item.status === 'training' ? '训练中的声线不能删除' : '删除本机声线记录'}
              onClick={() => void remove(item)}
            >
              {busyVoice === item.id ? '处理中…' : '删除声线'}
            </button>
          </div>
        </div>
      </section>
    );
  };

  if (voices.loading && !voices.data) return <Loading />;
  if (voices.error && !voices.data) return <ErrorState message={voices.error} onRetry={voices.reload} />;

  return (
    <div style={{ display: 'grid', gap: 16 }}>
      <section className="admin-card">
        <div className="toolbar">
          <h2>1 · 当前景区声线</h2>
          <span className="grow" />
          <select className="admin-select" style={{ width: 220 }} value={areaId} onChange={(event) => setAreaId(event.target.value)}>
            {(areas.data ?? []).map((area: AreaPublic) => <option key={area.id} value={area.id}>{area.name}</option>)}
          </select>
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, justifyContent: 'space-between', alignItems: 'center', marginTop: 10 }}>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
            <span className="chip muted">{areaName || '景区'}</span>
            <span className="chip">{currentVoice ? `正在使用：${currentVoice.name}` : '尚未绑定声线'}</span>
            {currentVoice ? <span className="chip muted">{sourceLabel(currentVoice)}</span> : null}
          </div>
          <span style={{ color: 'var(--muted)', fontSize: 12 }}>下方“声线库”里选择一条 → 设为当前景区声线</span>
        </div>
        <p style={{ margin: '10px 0 0', color: 'var(--muted)', fontSize: 12.5, lineHeight: 1.75 }}>
          这里改的只是当前景区绑定。切换不会删除旧声线；其他景区的绑定也不受影响。
        </p>
      </section>

      <section className="admin-card">
        <h2>2 · 添加声线（来源二选一）</h2>
        <div className="voice-tabs" role="tablist" aria-label="声线来源">
          <button type="button" role="tab" aria-selected={tab === 'local'} className="voice-tab" onClick={() => setTab('local')}>
            开源 · 本机 F5-TTS（推荐）
          </button>
          <button type="button" role="tab" aria-selected={tab === 'doubao'} className="voice-tab" onClick={() => setTab('doubao')}>
            豆包复刻（可选，需要凭据）
          </button>
        </div>

        {tab === 'local' ? (
          <div role="tabpanel" style={{ display: 'grid', gap: 12 }}>
            <div className="voice-engine-band">
              <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                <h3>本机声音引擎：{localTts?.engine || 'F5-TTS v1 Base'}</h3>
                <span className={`chip ${localTts?.available ? '' : 'gold'}`}>
                  {localTts?.available ? `就绪 · ${localTts.device || 'CPU'}` : (localTts?.message || '未启动')}
                </span>
                <span className="chip muted">模型 backend/models/f5-tts</span>
              </div>
              <button type="button" className="admin-btn admin-btn-sm" onClick={() => voices.reload()}>刷新状态</button>
            </div>
            <p style={{ margin: 0, color: 'var(--muted)', fontSize: 12.5, lineHeight: 1.75 }}>
              流程：上传 3–15 秒单人 WAV → 填写这段音频里逐字说的话 → 保存。F5-TTS 会用音频和文字一起提取声线，不上传云端、不训练新权重。
              {!localTts?.available ? <> 用 <code>start-demo.ps1</code> 启动会自动拉起引擎。</> : null}
            </p>
            <div style={{ display: 'grid', gridTemplateColumns: 'minmax(180px, 1fr) minmax(240px, 1.4fr)', gap: 10 }}>
              <div>
                <label className="admin-label">声线名称</label>
                <input className="admin-input" value={localForm.name} onChange={(event) => setLocalForm((prev) => ({ ...prev, name: event.target.value }))} placeholder="如：讲解员 F5 声线" />
              </div>
              <div>
                <label className="admin-label">WAV 参考音频（3–15 秒）</label>
                <input className="admin-input" type="file" accept=".wav,audio/wav" onChange={(event) => setLocalSample(event.target.files?.[0] ?? null)} />
              </div>
            </div>
            <div>
              <label className="admin-label">参考录音文字（必填，必须和音频逐字一致）</label>
              <textarea className="admin-input" rows={3} value={localForm.reference_text}
                onChange={(event) => setLocalForm((prev) => ({ ...prev, reference_text: event.target.value }))}
                placeholder="例：我会看你的问题的难度、深度、广度……（把上传的这段音频里说的话完整写在这里）" />
              <p style={{ margin: '4px 0 0', color: 'var(--muted)', fontSize: 12, lineHeight: 1.6 }}>
                文字不对应会让声音明显变味。请先裁掉长静音、背景音乐和多人声音。
              </p>
            </div>
            <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
              <label style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12.5 }}>
                <input type="checkbox" checked={localForm.authorized} onChange={(event) => setLocalForm((prev) => ({ ...prev, authorized: event.target.checked }))} />
                我已取得该声音的授权
              </label>
              <button type="button" className="admin-btn primary" disabled={formBusy !== null || !localForm.authorized} onClick={() => void doLocal()}>
                {formBusy === 'local' ? '保存中…' : '保存为 F5-TTS 声线'}
              </button>
            </div>
          </div>
        ) : (
          <div role="tabpanel" style={{ display: 'grid', gap: 12 }}>
            <div className="voice-engine-band">
              <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                <h3>第 1 步：豆包语音凭据</h3>
                <span className={`chip ${provider?.configured ? '' : 'gold'}`}>
                  {provider?.configured ? provider.message : '未配置 · 不影响开源声线'}
                </span>
                <span className="chip muted">资源 {provider?.model ?? 'seed-icl-2.0'}</span>
              </div>
              <button type="button" className="admin-btn admin-btn-sm" onClick={providerOpen ? () => setProviderOpen(false) : openProvider}>
                {providerOpen ? '收起' : (provider?.has_api_key || provider?.has_legacy_credentials ? '更新凭据' : '填写凭据')}
              </button>
            </div>
            <p style={{ margin: 0, color: 'var(--muted)', fontSize: 12.5, lineHeight: 1.75 }}>
              这一栏只用于豆包声音复刻，和上面的开源 F5-TTS 完全独立，不需要同时填。凭据只保存在后端 data/runtime_settings.json，不回显。
            </p>
            {providerOpen ? (
              <div className="voice-subpanel">
                <div>
                  <label className="admin-label">豆包语音 API Key（新版控制台）</label>
                  <input className="admin-input" type="password" autoComplete="new-password" value={providerForm.api_key}
                    onChange={(event) => setProviderForm((prev) => ({ ...prev, api_key: event.target.value }))}
                    placeholder={provider?.has_api_key ? `已保存 ${provider.api_key_hint}，留空不修改` : '只填一种鉴权方式即可'} />
                </div>
                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
                  <div>
                    <label className="admin-label">AppID（旧版）</label>
                    <input className="admin-input" value={providerForm.app_id}
                      onChange={(event) => setProviderForm((prev) => ({ ...prev, app_id: event.target.value }))} />
                  </div>
                  <div>
                    <label className="admin-label">Access Token（旧版）</label>
                    <input className="admin-input" type="password" autoComplete="new-password" value={providerForm.access_token}
                      onChange={(event) => setProviderForm((prev) => ({ ...prev, access_token: event.target.value }))}
                      placeholder={provider?.has_legacy_credentials ? '已保存，留空不修改' : ''} />
                  </div>
                </div>
                <div>
                  <label className="admin-label">服务地址</label>
                  <input className="admin-input" value={providerForm.base_url}
                    onChange={(event) => setProviderForm((prev) => ({ ...prev, base_url: event.target.value }))} />
                </div>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
                  <button type="button" className="admin-btn primary" disabled={providerBusy} onClick={() => void saveProvider()}>
                    {providerBusy ? '保存中…' : '保存凭据'}
                  </button>
                  <button type="button" className="admin-btn" disabled={providerBusy} onClick={() => setProviderOpen(false)}>取消</button>
                  {provider?.has_api_key ? (
                    <button type="button" className="admin-btn danger" disabled={providerBusy} onClick={() => void clearProviderPart('api_key')}>清除 API Key</button>
                  ) : null}
                  {provider?.has_legacy_credentials ? (
                    <button type="button" className="admin-btn danger" disabled={providerBusy} onClick={() => void clearProviderPart('legacy')}>清除旧版凭据</button>
                  ) : null}
                </div>
              </div>
            ) : null}

            <div className="voice-mode-band">
              <h3>第 2 步：选择一种添加方式</h3>
              <div className="voice-mode-switch" role="tablist" aria-label="豆包声线添加方式">
                <button type="button" role="tab" aria-selected={doubaoWay === 'import'} className="voice-mode-btn" onClick={() => setDoubaoWay('import')}>
                  方式 A · 导入已有 speaker_id
                </button>
                <button type="button" role="tab" aria-selected={doubaoWay === 'train'} className="voice-mode-btn" onClick={() => setDoubaoWay('train')}>
                  方式 B · 上传样本训练
                </button>
              </div>
              <p style={{ margin: '8px 0 0', color: 'var(--muted)', fontSize: 12.5 }}>A 和 B 二选一，不用同时做。</p>
            </div>

            {doubaoWay === 'import' ? (
              <div role="tabpanel">
                <p style={{ margin: '0 0 10px', color: 'var(--muted)', fontSize: 12.5, lineHeight: 1.75 }}>
                  适用于你已经在豆包控制台训练成功、拿到 speaker_id 的音色。这里只登记引用，不再训练或扣费。
                  但试听/检查仍需要先填写上方「第 1 步：豆包语音凭据」并保存。
                </p>
                <div style={{ display: 'grid', gap: 10 }}>
                  <div>
                    <label className="admin-label">声线名称</label>
                    <input className="admin-input" value={importForm.name} onChange={(event) => setImportForm((prev) => ({ ...prev, name: event.target.value }))} placeholder="如：讲解员本音" />
                  </div>
                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 130px', gap: 10 }}>
                    <div>
                      <label className="admin-label">豆包 speaker_id</label>
                      <input className="admin-input" value={importForm.speaker_id} onChange={(event) => setImportForm((prev) => ({ ...prev, speaker_id: event.target.value }))} placeholder="S_xxx 或 custom_xxx" />
                    </div>
                    <div>
                      <label className="admin-label">ID 类型</label>
                      <select className="admin-select" value={importForm.speaker_kind} onChange={(event) => setImportForm((prev) => ({ ...prev, speaker_kind: event.target.value }))}>
                        <option value="slot">付费槽位</option>
                        <option value="custom">后付费自定义</option>
                      </select>
                    </div>
                  </div>
                  <label style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12.5 }}>
                    <input type="checkbox" checked={importForm.authorized} onChange={(event) => setImportForm((prev) => ({ ...prev, authorized: event.target.checked }))} />
                    我已取得该声音的授权，并确认该音色是我账号下训练成功的
                  </label>
                  <div>
                    <button type="button" className="admin-btn primary" disabled={formBusy !== null || !importForm.authorized} onClick={() => void doImport()}>
                      {formBusy === 'import' ? '导入中…' : '方式 A：导入声线'}
                    </button>
                  </div>
                </div>
              </div>
            ) : (
              <div role="tabpanel">
                <p style={{ margin: '0 0 10px', color: 'var(--muted)', fontSize: 12.5, lineHeight: 1.75 }}>
                  走豆包声音复刻 V3。样本 ≤10MB，建议 10–30 秒、单人、清晰、无背景音乐；成功会新增一条，不会覆盖已有声线。
                </p>
                <div style={{ display: 'grid', gap: 10 }}>
                  <div>
                    <label className="admin-label">声线名称</label>
                    <input className="admin-input" value={trainForm.name} onChange={(event) => setTrainForm((prev) => ({ ...prev, name: event.target.value }))} placeholder="如：讲解员声线 02" />
                  </div>
                  <div>
                    <label className="admin-label">声音样本文件</label>
                    <input className="admin-input" type="file" accept="audio/*,.wav,.mp3,.m4a,.ogg,.aac,.pcm" onChange={(event) => setSample(event.target.files?.[0] ?? null)} />
                  </div>
                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
                    <div>
                      <label className="admin-label">付费槽位 ID（可选）</label>
                      <input className="admin-input" value={trainForm.speaker_slot} onChange={(event) => setTrainForm((prev) => ({ ...prev, speaker_slot: event.target.value }))} placeholder="S_xxx；留空=后付费新 ID" />
                    </div>
                    <div>
                      <label className="admin-label">样本朗读文字（可选）</label>
                      <input className="admin-input" value={trainForm.reference_text} onChange={(event) => setTrainForm((prev) => ({ ...prev, reference_text: event.target.value }))} placeholder="用于 WER 校验，可留空" />
                    </div>
                  </div>
                  <label style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12.5 }}>
                    <input type="checkbox" checked={trainForm.authorized} onChange={(event) => setTrainForm((prev) => ({ ...prev, authorized: event.target.checked }))} />
                    我拥有或已取得该声音样本的授权
                  </label>
                  <div>
                    <button type="button" className="admin-btn primary" disabled={formBusy !== null || !provider?.configured || !trainForm.authorized} onClick={() => void doTrain()}>
                      {formBusy === 'train' ? '上传中…' : '方式 B：上传样本并训练'}
                    </button>
                    {!provider?.configured ? <span style={{ marginLeft: 10, fontSize: 12, color: 'var(--muted)' }}>先填写上面的豆包凭据</span> : null}
                  </div>
                </div>
              </div>
            )}
          </div>
        )}
      </section>

      <div>
        <h2 style={{ margin: '4px 0 8px' }}>3 · 声线库</h2>
        <p style={{ margin: '0 0 12px', color: 'var(--muted)', fontSize: 12.5, lineHeight: 1.75 }}>
          按来源分组存放。每条声线独立保存；“设为当前景区声线”只改上面的景区绑定，旧声线不会消失。
        </p>
        <h3 style={{ margin: '0 0 8px', fontSize: 15 }}>开源本机声线（{localVoices.length}）</h3>
        <div style={{ display: 'grid', gap: 12 }}>
          {localVoices.length ? localVoices.map(renderVoiceCard) : (
            <div className="admin-card"><p style={{ margin: 0, color: 'var(--muted)' }}>还没有开源声线。用上面的“开源 · 本机 F5-TTS”添加第一条。</p></div>
          )}
        </div>
        <h3 style={{ margin: '18px 0 8px', fontSize: 15 }}>豆包声线（可选，{doubaoVoices.length}）</h3>
        <div style={{ display: 'grid', gap: 12 }}>
          {doubaoVoices.length ? doubaoVoices.map(renderVoiceCard) : (
            <div className="admin-card"><p style={{ margin: 0, color: 'var(--muted)' }}>还没有豆包声线。没有豆包凭据时不需要添加，直接用开源 F5-TTS。</p></div>
          )}
        </div>
      </div>
    </div>
  );
}
