import { createPlaceholderAvatar } from './placeholder';
import { createLive2dAvatar } from './live2d';
import { createXmovAvatar, xmovConfigured } from './xmov';
import type { DigitalHumanAdapter, DigitalHumanFactory } from './types';

/**
 * 数字人渲染器注册表。
 *
 * 接入真实数字人方案：
 * 1. 新建 `src/avatar/your-provider.ts`，实现 `DigitalHumanAdapter`；
 * 2. 在下方 `providers` 中注册（例如 `live2d: createLive2dAvatar`）；
 * 3. 通过环境变量 `VITE_DIGITAL_HUMAN=live2d`、运行时 `writeRuntimeKind('live2d')` 或调用处
 *    `createDigitalHuman('live2d')` 切换。
 *
 * 业务组件只依赖接口，不感知具体方案；后端接口无需变化。
 */
const providers: Record<string, DigitalHumanFactory> = {
  placeholder: (options) => createPlaceholderAvatar({ speed: options.speed }),
  xmov: () => createXmovAvatar({}),
  live2d: () => createLive2dAvatar(),
};

/** 运行时切换用的 localStorage key，联调台写、注册表读（优先级低于显式传入的 kind）。 */
const KIND_STORAGE_KEY = 'xj.dh.kind';

export interface DigitalHumanKindInfo {
  kind: string;
  label: string;
  note: string;
}

export const DIGITAL_HUMAN_KINDS: DigitalHumanKindInfo[] = [
  { kind: 'placeholder', label: '内置 Canvas 占位讲解员', note: '零依赖、离线可用，用于跑通链路' },
  { kind: 'xmov', label: 'XMOV 云 3D 数字人', note: '需 AppID / AppSecret / 网关，需联外网' },
  { kind: 'live2d', label: 'Live2D 官方 Haru（接待版本）', note: '官方女性接待员、自动眨眼/呼吸/物理与动作；TTS 驱动口型' },
];

export function readRuntimeKind(): string | null {
  try {
    const value = window.localStorage.getItem(KIND_STORAGE_KEY);
    // 旧版本在游客浏览器里存过 light2d；旧 27 层模型手臂错位，统一迁移到新 Live2D。
    if (value === 'light2d') return 'live2d';
    return value && providers[value] ? value : null;
  } catch {
    return null;
  }
}

export function writeRuntimeKind(kind: string | null): void {
  try {
    if (kind) window.localStorage.setItem(KIND_STORAGE_KEY, kind);
    else window.localStorage.removeItem(KIND_STORAGE_KEY);
  } catch {
    /* ignore */
  }
}

/**
 * 解析最终生效的渲染器：显式入参 > 运行时切换 > 环境变量 > 自动。
 * 自动模式有 XMOV 凭据就优先 3D；没有就使用本地的 2D 分层讲解员。
 */
export function resolveDigitalHumanKind(kind?: string, voiceProvider?: string | null): string {
  const requested = kind ?? readRuntimeKind() ?? (import.meta.env.VITE_DIGITAL_HUMAN as string | undefined);
  if (requested && providers[requested]) return requested;
  if (!requested || requested === 'auto') {
    // 本机开源声线生成的是外部音频，XMOV Web SDK 不能直接拿外部音频驱动口型，
    // 所以绑定开源声线时无论有没有 XMOV 凭据都走本地 Live2D 适配器。
    return xmovConfigured() && !(voiceProvider || '').startsWith('local_') ? 'xmov' : 'live2d';
  }
  return 'placeholder';
}

export function digitalHumanKindLabel(kind: string): string {
  return DIGITAL_HUMAN_KINDS.find((item) => item.kind === kind)?.label ?? kind;
}

export function registerDigitalHuman(kind: string, factory: DigitalHumanFactory): void {
  providers[kind] = factory;
}

export function listDigitalHumans(): string[] {
  return Object.keys(providers);
}

export function createDigitalHuman(
  kind?: string,
  options: { speed?: number; voiceProvider?: string | null } = {},
): DigitalHumanAdapter {
  const requested = kind ?? readRuntimeKind() ?? (import.meta.env.VITE_DIGITAL_HUMAN as string | undefined);
  if (!requested || requested === 'auto') {
    return createDigitalHuman(
      xmovConfigured() && !(options.voiceProvider || '').startsWith('local_') ? 'xmov' : 'live2d',
      options,
    );
  }
  const factory = providers[requested] ?? providers.placeholder;
  if (!factory) throw new Error('没有可用的数字人渲染器');
  if (!providers[requested] && requested !== 'placeholder') {
    console.warn(`[digital-human] 未注册的渲染器 "${requested}"，已回退到 placeholder`);
  }
  return factory({ speed: options.speed ?? 1 });
}
