import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { writeRuntimeKind } from '../avatar/registry';
import type { AvatarInfo, VoiceInfo } from '../api/types';
import type { DigitalHumanAdapter } from '../avatar/types';
import {
  clearXmovConfig,
  createXmovAvatar,
  describeXmovSource,
  readXmovConfig,
  saveXmovConfig,
  xmovConfigPersisted,
  type XmovLogEntry,
  type XmovRuntimeConfig,
} from '../avatar/xmov';

const EMPTY_FORM: XmovRuntimeConfig = {
  appId: '', appSecret: '',
  gatewayServer: 'https://nebula-agent.xingyun3d.com/user/v1/ttsa_v2/session',
  authHeader: '', ttsProviderConfig: '',
};

const PRESETS: { title: string; text: string }[] = [
  {
    title: '欢迎词',
    text: '欢迎来到灵山胜境，我是您的专属讲解员。从这里出发，灵山大佛、九龙灌浴、梵宫，我都可以陪您慢慢看。',
  },
  {
    title: '灵山大佛',
    text: '灵山大佛通高八十八米，佛体七十九米，莲花瓣九米，总用铜量七百二十五吨，由一千五百六十块铜壁板拼接而成。右手施无畏印，除却众生痛苦；左手施与愿印，赐予众生欢乐。',
  },
  {
    title: '九龙灌浴',
    text: '九龙灌浴是灵山最具标志性的动态景观，总高二十七点二米，核心是七点二米高的鎏金太子佛。音乐响起时莲花绽放，太子佛自莲中升起，九条飞龙同时喷出水柱，再现佛陀诞生的祥瑞场景。',
  },
  {
    title: '拈花湾 · 梵天花海',
    text: '走到梵天花海，四季都有不同的颜色：春天是虞美人，夏天是波斯菊，秋天是粉黛乱子草。这里是拈花湾最适合停下来发呆的地方。',
  },
];

const SOURCE_LABEL: Record<string, string> = {
  localStorage: '本机记住的配置（localStorage）',
  sessionStorage: '本标签页临时配置（sessionStorage）',
  env: '.env 构建配置',
  window: 'window.__XMOV_CONFIG__ 注入',
  none: '未配置',
};

function timeLabel(at: number): string {
  const d = new Date(at);
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}:${String(d.getSeconds()).padStart(2, '0')}`;
}

export function XmovSettings({ areas, avatars, voices }: {
  areas: { id: string; name: string }[];
  avatars: AvatarInfo[];
  voices: VoiceInfo[];
}) {
  const [areaId, setAreaId] = useState(areas[0]?.id ?? '');
  useEffect(() => {
    if (areas.length && !areas.some((area) => area.id === areaId)) setAreaId(areas[0].id);
  }, [areas, areaId]);
  const activeAvatar = avatars.find((item) => item.area_id === areaId && item.status === 'active')
    ?? avatars.find((item) => item.area_id === areaId)
    ?? null;
  const activeVoice = activeAvatar?.voice ?? voices.find((voice) => voice.id === activeAvatar?.voice_id) ?? null;
  const areaName = areas.find((area) => area.id === areaId)?.name ?? areaId;
  const [form, setForm] = useState<XmovRuntimeConfig>(() => readXmovConfig() ?? EMPTY_FORM);
  const [log, setLog] = useState<XmovLogEntry[]>([]);
  const [busy, setBusy] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const [preset, setPreset] = useState(1);
  const [draft, setDraft] = useState(PRESETS[1].text);
  const [reloadKey, setReloadKey] = useState(0);
  const [connectRequested, setConnectRequested] = useState(false);
  const [applied, setApplied] = useState(false);
  const [remember, setRemember] = useState(() => xmovConfigPersisted());

  const hostRef = useRef<HTMLDivElement | null>(null);
  const adapterRef = useRef<DigitalHumanAdapter | null>(null);

  // 声音库里填过火山 AppID/Access Token 时，自动生成 XMOV 的 HSPro2 provider_config。
  useEffect(() => {
    const fromVoice = activeVoice?.xmov_provider_config;
    if (!fromVoice || !Object.keys(fromVoice).length) return;
    setForm((prev) => {
      const existing = prev.ttsProviderConfig?.trim();
      if (!existing) return { ...prev, ttsProviderConfig: JSON.stringify(fromVoice) };
      try {
        const parsed = JSON.parse(existing) as unknown;
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return prev;
        // 保留用户手动填的值，只补上声音库后来提供的缺省字段（例如新加的 cluster）。
        const merged = { ...fromVoice, ...(parsed as Record<string, unknown>) };
        if (Object.keys(merged).length === Object.keys(parsed as Record<string, unknown>).length) return prev;
        return { ...prev, ttsProviderConfig: JSON.stringify(merged) };
      } catch {
        return prev;
      }
    });
  }, [activeVoice?.id, activeVoice?.xmov_provider_config]);

  useEffect(() => {
    const host = hostRef.current;
    if (!connectRequested || !host || !areaId || !activeAvatar) return;
    // admin 的 areas/avatars/voices 是并行加载的；数据没齐就连接会先建一个无声音会话，
    // 等数据回来又重新连接，XMOV 的账号并发数可能直接报 Error 7。
    if (activeAvatar.voice_id && !activeVoice) return;
    let adapter: DigitalHumanAdapter | null = null;
    let disposed = false;
    // 先清理旧会话再等一小会儿，给 XMOV 服务端释放「账号驱动并发」名额的时间。
    const timer = window.setTimeout(() => {
      if (disposed || !hostRef.current) return;
      adapter = createXmovAvatar({
        onLog: (entry) => setLog((prev) => [entry, ...prev].slice(0, 80)),
        onConnected: () => {
          // 管理员刚点过“保存并连接”，连接成功就把当前浏览器的游客端切到 XMOV。
          writeRuntimeKind('xmov');
          setLog((prev) => [{
            level: 'info' as const,
            message: '已连接：游客端渲染器已自动切换为 XMOV',
            at: Date.now(),
          }, ...prev].slice(0, 80));
        },
      });
      adapterRef.current = adapter;
      void adapter.mount(host, {
        areaId,
        areaName,
        avatarName: activeAvatar.name,
        welcomeText: activeAvatar.welcome_text,
        voice: activeVoice,
      });
    }, 700);
    return () => {
      disposed = true;
      window.clearTimeout(timer);
      adapter?.destroy();
      if (adapterRef.current === adapter) adapterRef.current = null;
    };
    // 声音库切换当前音色后，用 voice.id 触发重连；XMOV 的 tts_config 是构造参数，
    // 不能在旧会话上热改声线。
  }, [connectRequested, reloadKey, areaId, areaName, activeAvatar?.id, activeAvatar?.name, activeAvatar?.welcome_text, activeAvatar?.voice_id, activeVoice?.id, activeVoice?.speaker_id]);

  const source = describeXmovSource();

  const onSave = () => {
    if (!form.appId.trim() || !form.appSecret.trim() || !form.gatewayServer.trim()) {
      setLog((prev) => [
        { level: 'warn', message: 'AppID / AppSecret / 网关三项都要填', at: Date.now() },
        ...prev,
      ]);
      return;
    }
    if (form.ttsProviderConfig?.trim()) {
      try {
        const parsed = JSON.parse(form.ttsProviderConfig) as unknown;
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('not object');
      } catch {
        setLog((prev) => [
          { level: 'warn', message: 'XMOV TTS provider_config 必须是合法 JSON 对象（可留空）', at: Date.now() },
          ...prev,
        ]);
        return;
      }
    }
    saveXmovConfig(
      {
        appId: form.appId.trim(),
        appSecret: form.appSecret.trim(),
        gatewayServer: form.gatewayServer.trim(),
        authHeader: form.authHeader?.trim() || undefined,
        ttsProviderConfig: form.ttsProviderConfig?.trim() || undefined,
      },
      remember,
    );
    setLog([]);
    setReloadKey((key) => key + 1);
    setConnectRequested(true);
  };

  const onClear = () => {
    clearXmovConfig();
    setForm(EMPTY_FORM);
    setLog([]);
    setConnectRequested(false);
    setReloadKey((key) => key + 1);
  };

  const onSpeak = async () => {
    const adapter = adapterRef.current;
    if (!adapter || busy) return;
    setBusy(true);
    setSpeaking(true);
    try {
      await adapter.speak({ text: draft, speed: 1 });
    } finally {
      setBusy(false);
      setSpeaking(false);
    }
  };

  const onStop = () => {
    adapterRef.current?.stopSpeaking();
    setBusy(false);
    setSpeaking(false);
  };

  const useInVisitor = () => {
    writeRuntimeKind('xmov');
    setApplied(true);
  };

  const usePlaceholder = () => {
    writeRuntimeKind('placeholder');
    setApplied(true);
  };

  const useLive2d = () => {
    writeRuntimeKind('live2d');
    setApplied(true);
  };

  return (
    <section className="admin-card xmov-settings">
      <div className="toolbar">
        <div>
          <h2>XMOV 3D 接入（可选）</h2>
          <p className="sub">
            魔珐星云 <code>XingyunAvatarAgent</code>（网关 <code>ttsa_v2/session</code>）。声音来自本景区在「声音库」绑定的豆包复刻音色；
            先试播确认，再应用到游客端。
          </p>
        </div>
        <span className="grow" />
        <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12, color: 'var(--admin-muted)' }}>
          试播景区
          <select className="admin-select" style={{ width: 190 }} value={areaId} onChange={(event) => setAreaId(event.target.value)}>
            {areas.map((area) => (
              <option key={area.id} value={area.id}>{area.name}</option>
            ))}
          </select>
        </label>
        <Link to="/visitor/chat" className="admin-btn admin-btn-sm">去对话页</Link>
      </div>

      <p className="lab-hint" style={{ margin: 0, color: 'var(--admin-gold)' }}>
        注意：XMOV 账号同一时间通常只允许一条驱动会话。不要同时打开管理员试播页、游客端预览标签页
        或其他设备上的 XMOV 页面；如果日志出现「账号驱动并发数已满」，关闭其他 XMOV 页面、等几秒后
        「保存并连接」重试即可。侧栏「游客端预览」已改为当前标签页打开，离开管理员页会自动释放会话。
      </p>

      <div className="lab-grid">
        <section className="admin-card lab-stage-card">
          <div className="lab-stage">
            <div ref={hostRef} className="lab-host" />
            {!connectRequested ? (
              <div className="xmov-idle">
                <strong>XMOV 3D 尚未连接</strong>
                <span>填好右侧的 AppID / AppSecret / 网关后，点「保存并连接」再开始加载模型。</span>
              </div>
            ) : null}
            <span className={`lab-state ${speaking ? 'is-speaking' : ''}`}>{speaking ? '讲解中' : '待机'}</span>
          </div>
          <div className="lab-meta">
            <span className="chip">配置来源：{SOURCE_LABEL[source]}</span>
            <span className="chip muted">SDK：XingyunAvatarAgent · ttsa_v2</span>
            <span className={`chip ${activeVoice ? '' : 'muted'}`}>
              {activeVoice
                ? `声线：${activeVoice.name} · ${activeVoice.provider.startsWith('local_')
                  ? '本机开源（XMOV 不支持）'
                  : (activeVoice.xmov_provider || 'HSPro2')}`
                : '未绑定声线库音色'}
            </span>
          </div>
          {activeVoice?.provider.startsWith('local_') ? (
            <p className="lab-hint" style={{ color: 'var(--admin-gold)', margin: '10px 0 0' }}>
              当前景区绑定的是本机开源声线，XMOV 3D 不能使用它的音频；请先到「声音库」切换到豆包复刻声线，
              否则 XMOV 只能使用应用默认音色，或自动模式继续用 Live2D。
            </p>
          ) : null}
        </section>

        <section className="admin-card lab-panel">
          <h3>连接配置</h3>
          <p className="lab-hint">
            凭据只存在当前管理浏览器（默认 sessionStorage，关标签页失效；勾选后才落 localStorage）。换浏览器/换机器需重填，或用 .env.local 统一配置。
          </p>
          <label className="lab-field">
            <span>AppID</span>
            <input value={form.appId} onChange={(e) => setForm({ ...form, appId: e.target.value })} placeholder="如 1234567890" />
          </label>
          <label className="lab-field">
            <span>AppSecret</span>
            <input
              type="password"
              value={form.appSecret}
              onChange={(e) => setForm({ ...form, appSecret: e.target.value })}
              placeholder="魔珐星云控制台的应用密钥"
            />
          </label>
          <label className="lab-field">
            <span>网关地址</span>
            <input
              value={form.gatewayServer}
              onChange={(e) => setForm({ ...form, gatewayServer: e.target.value })}
              placeholder="https://nebula-agent.xingyun3d.com/user/v1/ttsa_v2/session"
            />
          </label>
          <label className="lab-field">
            <span>Authorization（可选）</span>
            <input
              value={form.authHeader ?? ''}
              onChange={(e) => setForm({ ...form, authHeader: e.target.value })}
              placeholder="后端签发的临时凭证时才需要"
            />
          </label>
          <label className="lab-field">
            <span>火山 TTS provider_config（可选，JSON）</span>
            <textarea
              rows={3}
              value={form.ttsProviderConfig ?? ''}
              onChange={(e) => setForm({ ...form, ttsProviderConfig: e.target.value })}
              placeholder='{"app_id":"...","access_token":"...","cluster":"...","api_url":"wss://..."}'
            />
          </label>
          <p className="lab-hint">
            若声音库里已经填过旧版火山 AppID + Access Token，本项目会自动填入下方的
            <code>{' {"app_id":"…","access_token":"…"} '}</code> 作为默认 provider_config，不用手抄；
            你手动填过的 JSON 不会被覆盖。它可以再加 cluster / api_url，留空则用 XMOV 平台默认值。
            这里的内容存在本机浏览器配置里，不进入源码。
          </p>
          <label className="lab-remember">
            <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} />
            在此浏览器记住（本机长期演示时勾选）
          </label>
          <label className="lab-remember">
            <input
              type="checkbox"
              checked={Boolean(form.useDefaultTts)}
              onChange={(e) => setForm({ ...form, useDefaultTts: e.target.checked || undefined })}
            />
            临时使用 XMOV 默认音色（不传豆包 tts_config，排查 TTSA 2003 用）
          </label>
          <div className="lab-actions">
            <button type="button" className="admin-btn primary" onClick={onSave}>
              保存并连接
            </button>
            <button type="button" className="admin-btn" onClick={onClear}>
              清除配置
            </button>
          </div>

          <h3 style={{ marginTop: 18 }}>试播台词</h3>
          <div className="lab-presets">
            {PRESETS.map((item, index) => (
              <button
                key={item.title}
                type="button"
                className={`chip ${preset === index ? 'is-active' : ''}`}
                onClick={() => {
                  setPreset(index);
                  setDraft(item.text);
                }}
              >
                {item.title}
              </button>
            ))}
          </div>
          <textarea
            className="lab-textarea"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            rows={5}
            placeholder="粘贴任意一段讲解词试播"
          />
          <div className="lab-actions">
            <button type="button" className="admin-btn primary" onClick={onSpeak} disabled={busy}>
              {busy ? '播报中…' : '▶ 播报'}
            </button>
            <button type="button" className="admin-btn" onClick={onStop} disabled={!speaking}>
              ■ 停止
            </button>
          </div>

          <h3 style={{ marginTop: 18 }}>应用到游客端</h3>
          <p className="lab-hint">
            没有 XMOV 凭据时，对话页 / 欢迎页会自动使用 Live2D 接待员；只有接 XMOV 3D 时才需要填写上面的配置。
          </p>
          <div className="lab-actions">
            <button type="button" className="admin-btn primary" onClick={useInVisitor}>
              对话页改用 XMOV
            </button>
            <button type="button" className="admin-btn" onClick={usePlaceholder}>
              恢复 placeholder
            </button>
            <button type="button" className="admin-btn" onClick={useLive2d}>
              改用 Live2D（开源）
            </button>
          </div>
          {applied && <p className="lab-hint ok">已写入本机开关，刷新页面后生效。</p>}

          <h3 style={{ marginTop: 18 }}>连接日志</h3>
          <div className="lab-log">
            {log.length === 0 ? (
              <p className="lab-hint">暂无日志。保存配置后会显示 SDK 初始化与模型加载过程。</p>
            ) : (
              log.map((entry, index) => (
                <div key={`${entry.at}-${index}`} className={`lab-log-row is-${entry.level}`}>
                  <span className="lab-log-time">{timeLabel(entry.at)}</span>
                  <span>{entry.message}</span>
                </div>
              ))
            )}
          </div>
        </section>
      </div>
    </section>
  );
}
