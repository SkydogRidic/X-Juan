import type { AvatarSceneContext, AvatarState, DigitalHumanAdapter, Emotion, SpeakPayload } from './types';
import { apiBase } from '../api/http';

/**
 * XMOV（魔珐星云）云 3D 数字人适配器。
 *
 * 对接魔珐星云新版具身智能体 SDK（XingyunAvatarAgent / ttsa_v2）。新版才支持
 * 构造参数 tts_config，因此可以把豆包声音复刻 2.0 的 speaker_id 交给 XMOV 自己的
 * TTS + 口型 + 动作管线，不需要（也不能在 Web 端）塞一段外部音频给旧版 SDK。
 * 与 Demo 的差异：
 * 1. 没有「接入顾问」按钮，`speak()` 首次调用时自动连接（游客问答是一次性链路，不该多一步）；
 * 2. 字幕仍由页面自己的 `stage-caption` 负责，SDK 自带字幕只写进调试日志；
 * 3. 未配置 AppID / AppSecret / 网关时降级为同形象静态立绘，页面不报错、不影响文字问答；
 * 4. 凭据优先取本标签页 sessionStorage（联调台可即时改），其次 `.env`，最后 `window.__XMOV_CONFIG__`；
 *    勾选「在此浏览器记住」时才落到 localStorage，默认关掉标签页即失效（演示机可常驻）。
 */

const SDK_URL = 'https://media.xingyun3d.com/xingyun3d/general/litesdk/xmovAvatar_e2e@latest.js';
const CONFIG_STORAGE_KEY = 'xj.xmov.config';
const CONFIG_PERSIST_KEY = 'xj.xmov.config.persist';
const FALLBACK_SRC = '/avatar/xmov-guide.png';
const CHIP_CONNECTING = 'XMOV 连接中…';

export interface XmovRuntimeConfig {
  appId: string;
  appSecret: string;
  gatewayServer: string;
  authHeader?: string;
  /** 可选：HSPro2 的 provider_config JSON（app_id/access_token/cluster/api_url，仅本机联调用）。 */
  ttsProviderConfig?: string;
  /** 临时排查：完全不传豆包 tts_config，让 XMOV 用它自己的默认音色。 */
  useDefaultTts?: boolean;
}

export interface XmovLogEntry {
  level: 'info' | 'warn' | 'error';
  message: string;
  at: number;
}

// 浏览器端只负责上报；日志落盘在 backend/data/logs/xmov-client.log，不在管理员 UI 展示。
const pendingXmovLogs: { level: string; message: string; at: string; path: string }[] = [];
let xmovLogFlushTimer: number | null = null;

async function flushXmovLogs(): Promise<void> {
  const entries = pendingXmovLogs.splice(0);
  if (!entries.length) return;
  try {
    await fetch(`${apiBase()}/api/public/client-log`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ source: 'xmov', entries }),
      keepalive: true,
    });
  } catch {
    /* 后端没起来/离线时不阻塞数字人 */
  }
}

function reportXmovLog(entry: XmovLogEntry): void {
  if (typeof window === 'undefined') return;
  pendingXmovLogs.push({
    level: entry.level,
    message: entry.message.slice(0, 1900),
    at: new Date(entry.at).toISOString(),
    path: window.location.pathname,
  });
  if (pendingXmovLogs.length > 60) pendingXmovLogs.splice(0, pendingXmovLogs.length - 60);
  if (xmovLogFlushTimer === null) {
    xmovLogFlushTimer = window.setTimeout(() => {
      xmovLogFlushTimer = null;
      void flushXmovLogs();
    }, 250);
  }
  if (entry.level !== 'info' && xmovLogFlushTimer !== null) {
    window.clearTimeout(xmovLogFlushTimer);
    xmovLogFlushTimer = null;
    void flushXmovLogs();
  }
}

type XmovAvatarInstance = {
  init: (options: { initModel?: string; onDownloadProgress?: (progress: unknown) => void }) => Promise<unknown>;
  speak: (text: string, ...rest: unknown[]) => unknown;
  interrupt: (type: string) => unknown;
  getRenderState?: () => unknown;
  changeAvatarVisible?: (visible: boolean) => unknown;
  changeLayout?: (layout: unknown) => unknown;
  idle?: () => unknown;
  listen?: () => unknown;
  think?: () => unknown;
  interactiveidle?: () => unknown;
  destroy: (mode?: string) => unknown;
};

type XmovAvatarCtor = new (options: Record<string, unknown>) => XmovAvatarInstance;

function safeParse(raw: string | null): Record<string, unknown> | null {
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as unknown;
    return parsed && typeof parsed === 'object' ? (parsed as Record<string, unknown>) : null;
  } catch {
    return null;
  }
}

function normalizeConfig(raw: Record<string, unknown> | null | undefined): XmovRuntimeConfig | null {
  if (!raw) return null;
  const appId = String(raw.appId ?? '').trim();
  const appSecret = String(raw.appSecret ?? '').trim();
  // 已经是旧版 XmovAvatar 的会话网关时，帮忙迁到新版 XingyunAvatarAgent；
  // 两个 SDK 的 appId/appSecret 可沿用，但网关必须换 ttsa_v2。
  const gatewayServer = String(raw.gatewayServer ?? '').trim()
    .replace(/\/ttsa\/session\/?$/, '/ttsa_v2/session')
    // 新 SDK 用 fetch 建会话，网关必须是 http(s)；旧界面的 wss:// 输入一并迁移。
    .replace(/^wss:\/\//i, 'https://');
  if (!appId || !appSecret || !gatewayServer) return null;
  const authHeader = String(raw.authHeader ?? '').trim();
  const ttsProviderConfig = String(raw.ttsProviderConfig ?? '').trim();
  const useDefaultTts = raw.useDefaultTts === true;
  return {
    appId, appSecret, gatewayServer,
    ...(authHeader ? { authHeader } : {}),
    ...(ttsProviderConfig ? { ttsProviderConfig } : {}),
    ...(useDefaultTts ? { useDefaultTts } : {}),
  };
}

function fromStorage(): XmovRuntimeConfig | null {
  try {
    const persisted = normalizeConfig(safeParse(window.localStorage.getItem(CONFIG_STORAGE_KEY)));
    if (persisted) return persisted;
    return normalizeConfig(safeParse(window.sessionStorage.getItem(CONFIG_STORAGE_KEY)));
  } catch {
    return null;
  }
}

function fromEnv(): XmovRuntimeConfig | null {
  return normalizeConfig({
    appId: import.meta.env.VITE_XMOV_APP_ID,
    appSecret: import.meta.env.VITE_XMOV_APP_SECRET,
    gatewayServer: import.meta.env.VITE_XMOV_GATEWAY,
    authHeader: import.meta.env.VITE_XMOV_AUTH_HEADER,
  });
}

function fromInjected(): XmovRuntimeConfig | null {
  const injected = (window as unknown as Record<string, unknown>).__XMOV_CONFIG__;
  return injected && typeof injected === 'object' ? normalizeConfig(injected as Record<string, unknown>) : null;
}

/** 读取当前生效的 XMOV 配置；三者都不完整时返回 null（走静态降级）。 */
export function readXmovConfig(): XmovRuntimeConfig | null {
  return fromStorage() ?? fromEnv() ?? fromInjected();
}

/**
 * 保存联调凭据。
 * @param persist true 写入 localStorage（本机长期记住），false 只写 sessionStorage（关标签页即失效）。
 */
export function saveXmovConfig(config: XmovRuntimeConfig, persist = false): void {
  const payload = JSON.stringify(config);
  try {
    if (persist) {
      window.localStorage.setItem(CONFIG_STORAGE_KEY, payload);
      window.localStorage.setItem(CONFIG_PERSIST_KEY, '1');
      window.sessionStorage.removeItem(CONFIG_STORAGE_KEY);
    } else {
      window.sessionStorage.setItem(CONFIG_STORAGE_KEY, payload);
      window.localStorage.removeItem(CONFIG_STORAGE_KEY);
      window.localStorage.removeItem(CONFIG_PERSIST_KEY);
    }
  } catch {
    /* 隐私模式下 storage 可能不可用，联调台会提示改用 .env */
  }
}

/** 是否勾选过「在此浏览器记住」。 */
export function xmovConfigPersisted(): boolean {
  try {
    return window.localStorage.getItem(CONFIG_PERSIST_KEY) === '1';
  } catch {
    return false;
  }
}

export function clearXmovConfig(): void {
  try {
    window.localStorage.removeItem(CONFIG_STORAGE_KEY);
    window.localStorage.removeItem(CONFIG_PERSIST_KEY);
    window.sessionStorage.removeItem(CONFIG_STORAGE_KEY);
  } catch {
    /* ignore */
  }
}

export function xmovConfigured(): boolean {
  return readXmovConfig() !== null;
}

export function describeXmovSource(): 'localStorage' | 'sessionStorage' | 'env' | 'window' | 'none' {
  try {
    if (normalizeConfig(safeParse(window.localStorage.getItem(CONFIG_STORAGE_KEY)))) return 'localStorage';
    if (normalizeConfig(safeParse(window.sessionStorage.getItem(CONFIG_STORAGE_KEY)))) return 'sessionStorage';
  } catch {
    /* ignore */
  }
  if (fromEnv()) return 'env';
  if (fromInjected()) return 'window';
  return 'none';
}

let sdkPromise: Promise<XmovAvatarCtor> | null = null;

/** 懒加载 CDN SDK；失败后允许下一次重试。 */
export function loadXmovSdk(): Promise<XmovAvatarCtor> {
  if (sdkPromise) return sdkPromise;
  sdkPromise = new Promise<XmovAvatarCtor>((resolve, reject) => {
    const existing = (window as unknown as Record<string, unknown>).XingyunAvatarAgent as XmovAvatarCtor | undefined;
    if (existing) {
      resolve(existing);
      return;
    }
    const script = document.createElement('script');
    script.src = SDK_URL;
    script.async = true;
    script.crossOrigin = 'anonymous';
    script.onload = () => {
      const ctor = (window as unknown as Record<string, unknown>).XingyunAvatarAgent as XmovAvatarCtor | undefined;
      if (ctor) resolve(ctor);
      else reject(new Error('SDK 已加载但没有暴露 window.XingyunAvatarAgent'));
    };
    script.onerror = () => reject(new Error('XMOV 具身智能体 SDK 加载失败（检查网络或 CDN 可达性）'));
    document.head.appendChild(script);
  }).catch((error: unknown) => {
    sdkPromise = null;
    throw error;
  });
  return sdkPromise;
}

export interface XmovAvatarOptions {
  speed?: number;
  onLog?: (entry: XmovLogEntry) => void;
  /** 渲染层真正 online 时通知调用方（例如让管理员端连接成功后自动切换游客端渲染器）。 */
  onConnected?: () => void;
}

function isConcurrencyReason(reason: string): boolean {
  return /并发.*已满|Error:\s*7\b|code\s*[=:]\s*7\b/i.test(reason);
}

function waitAtMost(promise: Promise<unknown> | null | undefined, ms: number): Promise<void> {
  if (!promise) return Promise.resolve();
  return Promise.race([
    Promise.resolve(promise).then(() => undefined, () => undefined),
    new Promise<void>((resolve) => window.setTimeout(resolve, ms)),
  ]);
}

// 销毁旧 SDK 可能要在销毁时等 init() 收尾；新实例必须排在其后，否则两个 init 会争抢资源和并发名额。
let xmovReleaseChain: Promise<void> = Promise.resolve();

export function createXmovAvatar(options: XmovAvatarOptions = {}): DigitalHumanAdapter {
  const log = (level: XmovLogEntry['level'], message: string) => {
    const entry: XmovLogEntry = { level, message, at: Date.now() };
    options.onLog?.(entry);
    reportXmovLog(entry);
  };

  let currentContext: AvatarSceneContext | null = null;
  let host: HTMLElement | null = null;
  let canvasHost: HTMLDivElement | null = null;
  let fallback: HTMLImageElement | null = null;
  let loading: HTMLDivElement | null = null;
  let chip: HTMLDivElement | null = null;
  let avatar: XmovAvatarInstance | null = null;
  let pendingInstance: XmovAvatarInstance | null = null;
  let connecting: Promise<XmovAvatarInstance | null> | null = null;
  let destroyed = false;
  let currentState: AvatarState = 'idle';
  let connectedNotified = false;
  let concurrencyRetries = 0;
  let retryTimer: number | null = null;
  let pageHideHandler: (() => void) | null = null;
  let lastRenderState = '';
  let lastAgentState = '';

  let pendingResolve: (() => void) | null = null;
  let pendingTimer: number | null = null;
  const ownerToken = `xmov-owner-${Math.random().toString(36).slice(2)}`;

  /**
   * XMOV 新版 Agent 用 tts_config 调用平台内的火山 Pro/Pro2 TTS。
   * speaker_id 来自本项目后端声线库；provider_config 是可选的联调字段
   * （旧版火山 app_id/access_token/cluster/api_url），只在本机浏览器会话里使用。
   */
  function buildTtsConfig(config: XmovRuntimeConfig): Record<string, unknown> | null {
    if (config.useDefaultTts) {
      log('info', '已勾选 XMOV 默认音色：本次不传豆包 tts_config');
      return null;
    }
    const voice = currentContext?.voice;
    if (!voice?.speaker_id) return null;
    if (voice.provider.startsWith('local_')) {
      log('warn', '当前是本机开源声线，XMOV Web SDK 不能使用外部音频；请切换到 Live2D 渲染器');
      return null;
    }
    const tts: Record<string, unknown> = {
      provider: voice.xmov_provider || 'HSPro2',
      language: voice.language || 'zh',
      speaker_id: voice.speaker_id,
    };
    const raw = config.ttsProviderConfig
      || (import.meta.env.VITE_XMOV_TTS_PROVIDER_CONFIG as string | undefined)
      || '';
    if (raw.trim()) {
      try {
        const parsed = JSON.parse(raw) as unknown;
        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
          tts.provider_config = parsed as Record<string, unknown>;
        } else {
          log('warn', 'XMOV TTS provider_config 必须是 JSON 对象，已忽略');
        }
      } catch {
        log('warn', 'XMOV TTS provider_config 不是合法 JSON，已忽略');
      }
    }
    const providerConfig = tts.provider_config;
    if (providerConfig && typeof providerConfig === 'object' && !Array.isArray(providerConfig)) {
      const configObject = providerConfig as Record<string, unknown>;
      if (!configObject.cluster && voice.model) {
        // 声音库保存的是 seed-icl-2.0 等模型；不传 cluster 时 XMOV 会走默认资源，
        // 复刻 2.0 的 S_ 音色会报 TTSA_ERROR 2003（日志能确认 provider_config 已带上）。
        configObject.cluster = voice.model;
      }
      if (!configObject.api_url && String(voice.model || '').startsWith('seed-')) {
        // HSPro2 默认 api_url 不是火山 V3 复刻资源的双向流式入口；不显式指定时
        // 即使 app_id/access_token/cluster 都对，也会在 speak() 时持续 TTSA 2003。
        configObject.api_url = 'wss://openspeech.bytedance.com/api/v3/tts/bidirection';
      }
    }
    if (!tts.provider_config) {
      log('warn', '未提供火山 TTS provider_config，将使用 XMOV 平台默认凭证；自定义豆包复刻音色可能报 TTSA 错误 2003');
    } else {
      const cluster = String((tts.provider_config as Record<string, unknown>).cluster ?? '');
      const apiUrl = String((tts.provider_config as Record<string, unknown>).api_url ?? '默认');
      log('info', `已附加火山 TTS provider_config（来自声音库 AppID / Access Token，cluster=${cluster || '未指定'}，api_url=${apiUrl}）`);
    }
    return tts;
  }

  // SDK 会接管并清空自己的容器，所以 3D 画布单独放一层，立绘与状态胶囊永远不受影响
  function ensureOverlay() {
    if (!host || destroyed) return;
    if (canvasHost && canvasHost.parentElement !== host) host.appendChild(canvasHost);
    if (fallback && fallback.parentElement !== host) host.appendChild(fallback);
    if (loading && loading.parentElement !== host) host.appendChild(loading);
    if (chip && chip.parentElement !== host) host.appendChild(chip);
  }

  function setChip(text: string, tone: 'idle' | 'busy' | 'online' | 'warn' = 'idle') {
    if (!chip) return;
    chip.textContent = text;
    chip.dataset.tone = tone;
  }

  function finishSpeech() {
    if (pendingTimer !== null) {
      window.clearTimeout(pendingTimer);
      pendingTimer = null;
    }
    const resolve = pendingResolve;
    pendingResolve = null;
    if (avatar) setChip('XMOV 在线', 'online');
    resolve?.();
  }

  async function connect(config: XmovRuntimeConfig): Promise<XmovAvatarInstance | null> {
    if (destroyed || !host) return null;
    if (avatar) return avatar;
    if (connecting) return connecting;

    connecting = (async () => {
      const connectStartedAt = Date.now();
      lastRenderState = '';
      lastAgentState = '';
      const priorRelease = xmovReleaseChain;
      await priorRelease;
      if (destroyed || !canvasHost) return null;
      const Ctor = await loadXmovSdk();
      if (destroyed || !canvasHost) return null;
      // 新版 XingyunAvatarAgent 推荐直接传 container DOM 元素；比容器选择器更可靠。
      const containerId = `xmov-stage-${Math.random().toString(36).slice(2, 10)}`;
      canvasHost.id = containerId;

      // SDK 的 init() 在会话失败时也会 resolve，所以「连上没有」只能靠消息/状态回调判断
      let failure: string | null = null;
      let retryable = false;
      const fail = (reason: string, canRetry = false) => {
        if (failure) return;
        // 已经连上并出过画面后的播报/网络事件错误，不再切回静态 2D 立绘盖住 XMOV。
        // 只记录并提示；否则对话开始输出/播报时会突然被默认人物挡住。
        if (avatar) {
          log('warn', `XMOV 运行错误：${reason}`);
          setChip(`XMOV 运行异常：${reason.slice(0, 70)}`, 'warn');
          return;
        }
        failure = reason;
        if (canRetry) retryable = true;
        ensureOverlay();
        fallback?.classList.remove('is-hidden');
        if (loading) loading.style.display = 'none';
        setChip(`XMOV 连接失败：${reason}`, 'warn');
        log('error', reason);
      };
      const markOnline = () => {
        if (!avatar || failure) return;
        ensureOverlay();
        fallback?.classList.add('is-hidden');
        if (loading) loading.style.display = 'none';
        setChip('XMOV 在线', 'online');
        if (!connectedNotified) {
          connectedNotified = true;
          options.onConnected?.();
        }
      };

      const ttsConfig = buildTtsConfig(config);
      const voice = currentContext?.voice;
      if (ttsConfig) {
        log('info', `声音：${voice?.name ?? '未知声线'} → XMOV ${String(ttsConfig.provider)} / ${String(ttsConfig.speaker_id)}`);
      } else {
        log('warn', '没有绑定声线库音色，将使用 XMOV 应用的默认音色');
      }

      // 新版 SDK 不给 layout 时会把 canvas 设成 height:100% / width:auto（按 1080 宽溢出裁切），
      // 导致人物偏到一侧；显式按容器高度缩放并居中，同时给 caption 留出层级。
      // 游客端 Chat 首次 mounted 时父布局可能还没完成，getBoundingClientRect 会返回 0；
      // 如果立刻按 clamp 后的 1px 计算 scale，人物会被缩到几乎不可见。等布局稳定再量。
      let rect = canvasHost.getBoundingClientRect();
      for (let attempt = 0; attempt < 12 && (rect.width < 4 || rect.height < 4); attempt += 1) {
        await new Promise<void>((resolve) => window.setTimeout(resolve, 50));
        if (destroyed) return null;
        rect = canvasHost.getBoundingClientRect();
      }
      if (destroyed) return null;
      const containerWidth = Math.max(1, Math.round(rect.width));
      const containerHeight = Math.max(1, Math.round(rect.height));
      const layoutConfig = {
        container: { size: [containerWidth, containerHeight] },
        avatar: {
          h_align: 'center',
          v_align: 'center',
          scale: '92vh',
          offset_x: 0,
          offset_y: 0,
        },
      };

      const instance = new Ctor({
        container: canvasHost,
        appId: config.appId,
        appSecret: config.appSecret,
        gatewayServer: config.gatewayServer,
        ...(config.authHeader ? { headers: { Authorization: config.authHeader } } : {}),
        enableDebugger: false,
        // 允许新一次播报打断上一次，避免连续问答时排队
        enableClientInterrupt: true,
        ...(ttsConfig ? { tts_config: ttsConfig } : {}),
        config: { layout: layoutConfig },
        onWidgetEvent: (data: { type?: string; text?: string } | undefined) => {
          if (data?.type === 'subtitle_on' && data.text) log('info', `字幕：${data.text.slice(0, 60)}`);
        },
        onVoiceStateChange: (status: unknown) => {
          const value = String(status ?? '');
          if (value === 'start' || value === 'voice_start') setChip('讲解中…', 'busy');
          else if (value.includes('end')) finishSpeech();
        },
        onSpeakStateChange: (status: unknown, ...details: unknown[]) => {
          const value = String(status ?? '');
          if (value === 'speak_start') setChip('讲解中…', 'busy');
          else if (value === 'speak_end') finishSpeech();
          else if (value === 'speak_error') {
            log('error', `XMOV 播报失败（speak_error）${details.length ? '：' + JSON.stringify(details).slice(0, 600) : ''}`);
            finishSpeech();
          }
        },
        onRenderChange: (status: unknown) => {
          const value = String(status ?? '');
          if (value !== lastRenderState) {
            lastRenderState = value;
            log('info', `渲染状态：${value}`);
          }
        },
        agentCallbacks: {
          onAgentStateChange: (state: unknown) => {
            const value = String(state ?? '');
            if (value !== lastAgentState) {
              lastAgentState = value;
              log('info', `Agent 状态：${value}`);
            }
          },
          onError: (error: { code?: string | number; message?: string } | undefined) => {
            const reason = `[${error?.code ?? 'agent'}] ${error?.message ?? '未知错误'}`.slice(0, 160);
            log('error', `Agent 错误：${reason}`);
            if (!avatar) fail(reason, isConcurrencyReason(reason));
          },
        },
        onMessage: (message: { code?: number; error_name?: string; message?: string } | undefined) => {
          if (!message?.code) return;
          log('error', `SDK 消息：${JSON.stringify(message).slice(0, 200)}`);
          const reason = `[${message.error_name ?? message.code}] ${message.message ?? '未知错误'}`;
          fail(reason.slice(0, 120), isConcurrencyReason(reason));
        },
        // AvatarStatus: 0 online / 1 offline / 4 close / 5 visible / 6 invisible
        onStatusChange: (status: unknown) => {
          const value = Number(status);
          log('info', `SDK 状态：${String(status ?? '')}`);
          if (value === 0) markOnline();
          else if (value === 1 || value === 4) {
            if (avatar) {
              // 已在显示 3D 时不要用静态立绘盖上去；保留最后一帧，等待 SDK 自动重连。
              setChip('XMOV 连接已断开，等待重连…', 'warn');
              log('warn', 'XMOV 连接已断开，等待 SDK 自动重连');
            }
          }
        },
      });
      pendingInstance = instance;

      log('info', '正在初始化 XMOV 会话与模型…');
      let lastProgressPercent = -1;
      let lastLoggedProgress = -1;
      try {
        await instance.init({
          initModel: 'normal',
          onDownloadProgress: (progress: unknown) => {
            const percent = typeof progress === 'number' ? progress : Number((progress as { progress?: number })?.progress);
            if (!Number.isFinite(percent)) return;
            const pct = Math.max(0, Math.min(100, Math.round(percent)));
            if (pct !== lastProgressPercent) {
              lastProgressPercent = pct;
              if (loading) loading.textContent = `XMOV 3D 正在连接… ${pct}%`;
            }
            if (pct === 0 || pct === 100 || lastLoggedProgress < 0 || pct - lastLoggedProgress >= 5) {
              lastLoggedProgress = pct;
              log('info', `模型加载 ${pct}%`);
            }
          },
        });
      } catch (error: unknown) {
        const reason = `初始化异常：${error instanceof Error ? error.message : String(error)}`;
        fail(reason, isConcurrencyReason(reason));
      }
      if (pendingInstance === instance) pendingInstance = null;
      if (!failure) {
        try {
          const state = instance.getRenderState?.();
          if (state !== undefined) log('info', `渲染状态：${String(state)}`);
        } catch {
          /* 旧版 SDK 可能没有 getRenderState */
        }
        // 如果初始化期间容器才完成布局，按当时的实际尺寸再同步一次 layout。
        const currentRect = canvasHost.getBoundingClientRect();
        if (currentRect.width >= 4 && currentRect.height >= 4) {
          const measured = {
            ...layoutConfig,
            container: {
              size: [Math.round(currentRect.width), Math.round(currentRect.height)],
            },
          };
          try {
            instance.changeLayout?.(measured);
          } catch {
            /* 旧版 SDK 没有 changeLayout 时忽略 */
          }
        }
      }
      if (destroyed) {
        void Promise.resolve(instance.destroy('user')).catch(() => undefined);
        return null;
      }
      if (failure) {
        // destroy 会清空 3D 画布，等它收尾后再把立绘与状态胶囊补回来
        await waitAtMost(Promise.resolve(instance.destroy('user')), 3000);
        if (canvasHost) canvasHost.innerHTML = '';
        ensureOverlay();
        if (retryable && concurrencyRetries < 4) {
          concurrencyRetries += 1;
          if (loading) {
            loading.style.display = 'flex';
            loading.textContent = 'XMOV 账号并发已满，等待自动重试…';
          }
          fallback?.classList.add('is-hidden');
          setChip('XMOV 账号并发已满：等待自动重试…', 'busy');
          log('warn', `账号驱动并发已满，5 秒后自动重试（${concurrencyRetries}/4）`);
          retryTimer = window.setTimeout(() => {
            retryTimer = null;
            if (!destroyed) void connect(config);
          }, 5000);
          return null;
        }
        fallback?.classList.remove('is-hidden');
        throw new Error(failure);
      }
      concurrencyRetries = 0;
      avatar = instance;
      markOnline();
      log('info', `XMOV 已连接（本次耗时 ${((Date.now() - connectStartedAt) / 1000).toFixed(1)} 秒）`);
      return instance;
    })()
      .catch((error: unknown) => {
        setChip(`XMOV 连接失败：${error instanceof Error ? error.message : String(error)}`, 'warn');
        log('error', `连接失败：${error instanceof Error ? error.message : String(error)}`);
        if (loading) loading.style.display = 'none';
        ensureOverlay();
        fallback?.classList.remove('is-hidden');
        return null;
      })
      .finally(() => {
        connecting = null;
      });

    return connecting;
  }

  return {
    kind: 'xmov',

    async mount(container: HTMLElement, context: AvatarSceneContext): Promise<void> {
      destroyed = false;
      currentContext = context;
      currentState = 'idle';
      host = container;
      container.dataset.xmovOwner = ownerToken;
      container.classList.add('xmov-host');
      container.innerHTML = '';

      canvasHost = document.createElement('div');
      canvasHost.className = 'xmov-canvas';
      // 真实 SDK 初始化时会把 style 改成 position:relative 并保留其它 inline style；
      // 这里显式给宽高，避免只依赖 CSS inset:0 时容器被改成 0 高（画面全空）。
      canvasHost.style.width = '100%';
      canvasHost.style.height = '100%';

      fallback = document.createElement('img');
      fallback.className = 'xmov-fallback';
      fallback.src = FALLBACK_SRC;
      fallback.alt = `${context.avatarName} 形象`;
      fallback.draggable = false;

      loading = document.createElement('div');
      loading.className = 'xmov-loading';
      loading.textContent = 'XMOV 3D 正在连接…';
      loading.style.display = 'none';

      chip = document.createElement('div');
      chip.className = 'xmov-chip';

      container.append(canvasHost, fallback, loading, chip);

      let leaving = false;
      const onPageLeave = () => {
        if (leaving) return;
        leaving = true;
        try {
          if (avatar) void Promise.resolve(avatar.destroy('page_unload')).catch(() => undefined);
        } catch {
          /* ignore */
        }
      };
      pageHideHandler = onPageLeave;
      window.addEventListener('pagehide', onPageLeave);
      window.addEventListener('beforeunload', onPageLeave);

      const config = readXmovConfig();
      if (!config) {
        setChip('XMOV 未配置：显示静态形象', 'warn');
        log('warn', '未找到 XMOV AppID / AppSecret / 网关配置，已降级为静态形象');
        return;
      }
      fallback.classList.add('is-hidden');
      loading.style.display = 'flex';
      setChip(CHIP_CONNECTING, 'busy');
      // 先完成挂载，连接在后台跑，避免阻塞页面首帧
      void connect(config);
    },

    setState(state: AvatarState): void {
      if (state === currentState) return;
      currentState = state;
      if (!avatar) return;
      try {
        if (state === 'listening') avatar.listen?.();
        else if (state === 'thinking') avatar.think?.();
        else if (state === 'idle') avatar.idle?.();
      } catch (error) {
        log('warn', `状态切换失败：${error instanceof Error ? error.message : String(error)}`);
      }
    },

    setEmotion(_emotion: Emotion): void {
      // 新版 XingyunAvatarAgent 也没有开放逐帧表情通道，情绪主要交给提示词与文案
      // （XMOV 平台会按语义自行生成表情/动作）。
    },

    async speak(payload: SpeakPayload): Promise<void> {
      const text = (payload.text ?? '').trim();
      if (!text || destroyed) return;

      const config = readXmovConfig();
      if (!config) {
        setChip('XMOV 未配置，无法语音播报', 'warn');
        return;
      }

      const instance = avatar ?? (await connect(config));
      if (!instance || destroyed) return;

      // 打断上一条，保证「最新一问」优先出声
      await Promise.resolve(instance.interrupt('new_question')).catch(() => undefined);
      if (pendingResolve) finishSpeech();

      setChip('讲解中…', 'busy');
      await new Promise<void>((resolve) => {
        pendingResolve = resolve;
        const speed = payload.speed && payload.speed > 0 ? payload.speed : 1;
        // 兜底计时器：SDK 的 end 事件偶尔丢失时，避免 speak() 永不 resolve 卡住对话
        const budget = Math.min(180_000, Math.max(8_000, Math.round((text.length * 260) / speed)));
        pendingTimer = window.setTimeout(finishSpeech, budget);
        try {
          const speakResult = instance.speak(text, true, true);
          if (speakResult && typeof (speakResult as { then?: unknown }).then === 'function') {
            void Promise.resolve(speakResult).catch((error: unknown) => {
              log('error', `XMOV 播报请求失败：${error instanceof Error ? error.message : String(error)}`);
              finishSpeech();
            });
          }
          payload.onPlaybackStart?.();
        } catch (error) {
          log('error', `播报失败：${error instanceof Error ? error.message : String(error)}`);
          finishSpeech();
        }
      });
    },

    stopSpeaking(): void {
      if (avatar) {
        try {
          void Promise.resolve(avatar.interrupt('user_stop')).catch(() => undefined);
        } catch {
          /* ignore */
        }
      }
      finishSpeech();
    },

    destroy() {
      destroyed = true;
      if (retryTimer !== null) {
        window.clearTimeout(retryTimer);
        retryTimer = null;
      }
      if (pageHideHandler) {
        window.removeEventListener('pagehide', pageHideHandler);
        window.removeEventListener('beforeunload', pageHideHandler);
        pageHideHandler = null;
      }
      finishSpeech();
      const pendingConnect = connecting;
      const clean = async () => {
        // init() 还没结束也要等它收尾，否则旧会话会和新会话同时抢模型/并发名额。
        if (pendingConnect) {
          // 先主动取消“正在 init”的实例，避免等它完整走完 100% 才轮到新连接。
          if (pendingInstance) {
            const inflight = pendingInstance;
            pendingInstance = null;
            try {
              void Promise.resolve(inflight.destroy('user')).catch(() => undefined);
            } catch {
              /* ignore */
            }
          }
          await waitAtMost(pendingConnect, 12000);
        }
        if (avatar) {
          const instance = avatar;
          avatar = null;
          await waitAtMost(Promise.resolve(instance.destroy('user')), 3000);
        }
        if (host && host.dataset.xmovOwner === ownerToken) {
          host.classList.remove('xmov-host');
          host.innerHTML = '';
          delete host.dataset.xmovOwner;
        }
        host = null;
        canvasHost = null;
        fallback = null;
        loading = null;
        chip = null;
      };
      const task = xmovReleaseChain.then(clean, clean).catch(() => undefined);
      xmovReleaseChain = task;
      return task;
    },
  };
}
