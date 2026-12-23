export type AvatarState = 'idle' | 'listening' | 'thinking' | 'rendering' | 'speaking';

export type Emotion =
  | 'neutral'
  | 'happy'
  | 'sad'
  | 'surprised'
  | 'angry'
  | 'thinking'
  | 'shy';

/** 音素/口型时间轴（毫秒）：mouth 0=闭 1=小 2=中 3=大。 */
export interface Viseme {
  t: number;
  mouth: 0 | 1 | 2 | 3;
}

/**
 * 数字人播报载荷。
 * - audioUrl：TTS 音频地址（预留；当前后端 `/voice/preview` 只返回元信息，不产音频）
 * - visemes：口型时间轴（预留；待 TTS 服务返回音素时间戳后填充）
 * 二者都缺失时，实现方应做“文本时长估算 + 口型模拟”，保证讲解态可见。
 */
export interface SpeakPayload {
  text: string;
  audioUrl?: string;
  visemes?: Viseme[];
  speed?: number;
  /** 音频已解码并真正开始播放的时机；调用方用它同步“显示文本”与“开口”。 */
  onPlaybackStart?: () => void;
}

/** 后端声线库给数字人运行时用的公开字段（不包含任何供应商密钥）。 */
export interface VoiceRuntimeConfig {
  id: string;
  name: string;
  provider: string;
  model: string;
  speaker_id: string;
  status: string;
  xmov_provider?: string;
  language?: string;
}

/** 当前场景上下文，供数字人换形象/换欢迎语。 */
export interface AvatarSceneContext {
  areaId: string;
  areaName: string;
  avatarName: string;
  welcomeText: string;
  appearance?: string;
  outfit?: string;
  voice?: VoiceRuntimeConfig | null;
}

/**
 * 数字人渲染器统一接口 —— 前端与具体数字人方案（Live2D / 视频流 / 3D / 具身终端）
 * 的唯一耦合点。接入真实方案时实现该接口并在 registry 注册即可，业务代码零改动。
 */
export interface DigitalHumanAdapter {
  readonly kind: string;
  mount(container: HTMLElement, context: AvatarSceneContext): Promise<void>;
  setState(state: AvatarState): void;
  setEmotion(emotion: Emotion): void;
  /** 播报一句话；resolve 表示播报结束（含音频/口型动画）。可被 stopSpeaking 打断。 */
  speak(payload: SpeakPayload): Promise<void>;
  stopSpeaking(): void;
  destroy(): void;
}

export type DigitalHumanFactory = (options: { speed: number }) => DigitalHumanAdapter;
