import * as PIXI from 'pixi.js';
import { Live2DModel } from 'pixi-live2d-display/cubism4';
import { apiBase } from '../api/http';
import type {
  AvatarSceneContext, AvatarState, DigitalHumanAdapter, Emotion, SpeakPayload,
} from './types';

/**
 * 官方 Live2D 示例「Haru（受付版本）」。
 *
 * 来源：https://www.live2d.com/en/learn/sample/haru-receptionist/
 * 模型：Live2D Inc.；许可：Live2D Free Material License（见 public/avatar/live2d/haru-greeter/ReadMe.txt）。
 * 这个模型有完整的脸部/身体变形器、物理头发、自动眨眼与 26 段官方 motion，不再使用之前
 * 27 张透明 PNG 手动拼出来的手臂层。口型由后端 TTS 音频实时能量驱动，说话时切官方动作。
 */

Live2DModel.registerTicker(PIXI.Ticker);

const MODEL_URL = '/avatar/live2d/haru-greeter/haru_greeter_t05.model3.json';
const SILENCE_GATE = 0.018;
const MOUTH_RANGE = 0.065;
const IDLE_MOTION_INDEX = 0;
const SPEAK_MOTION_COUNT = 26;

export function createLive2dAvatar(): DigitalHumanAdapter {
  let host: HTMLElement | null = null;
  let canvas: HTMLCanvasElement | null = null;
  let chip: HTMLDivElement | null = null;
  let app: PIXI.Application | null = null;
  let model: Live2DModel | null = null;
  let sceneContext: AvatarSceneContext | null = null;
  let resizeObserver: ResizeObserver | null = null;
  let destroyed = false;
  let ready = false;
  let naturalWidth = 1;
  let naturalHeight = 1;
  let currentState: AvatarState = 'idle';
  let currentEmotion: Emotion = 'neutral';
  let energy = 0;
  let mouthValue = 0;
  let mouthState = 'closed';
  let lastMouthState = 'closed';
  let currentMotion = IDLE_MOTION_INDEX;

  let audioContext: AudioContext | null = null;
  let activeSource: AudioBufferSourceNode | null = null;
  let activeAnalyser: AnalyserNode | null = null;
  let samples: Float32Array<ArrayBuffer> | null = null;
  let fetchAbort: AbortController | null = null;
  let speakSeq = 0;
  let settle: { resolve: () => void; reject: (error: Error) => void } | null = null;

  const setChip = (text: string, tone: 'busy' | 'online' | 'warn' = 'online') => {
    if (!chip) return;
    chip.textContent = text;
    chip.dataset.tone = tone;
  };

  const report = () => {
    if (!canvas) return;
    canvas.dataset.mouthState = mouthState;
    canvas.dataset.audioEnergy = energy.toFixed(4);
    canvas.dataset.mouth = mouthValue.toFixed(3);
    canvas.dataset.action = currentMotion === IDLE_MOTION_INDEX ? 'idle' : `haru_m${String(currentMotion).padStart(2, '0')}`;
    if (activeAnalyser) canvas.dataset.rendererReady = 'true';
  };

  const ensureAudioContext = (): AudioContext => {
    if (!audioContext) {
      const Ctor = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
      if (!Ctor) throw new Error('浏览器不支持 Web Audio，无法驱动 Live2D 口型');
      audioContext = new Ctor();
    }
    return audioContext;
  };

  const setMouthParameter = (value: number) => {
    if (!model) return;
    const internal = model.internalModel as unknown as {
      lipSync: boolean;
      coreModel?: {
        setParameterValueById?: (id: string, value: number) => void;
        getParameterValueById?: (id: string) => number;
      };
    };
    internal.coreModel?.setParameterValueById?.('ParamMouthOpenY', value);
    const applied = internal.coreModel?.getParameterValueById?.('ParamMouthOpenY');
    if (canvas && typeof applied === 'number') canvas.dataset.mouthParam = applied.toFixed(3);
  };

  const startIdleMotion = () => {
    currentMotion = IDLE_MOTION_INDEX;
    if (!model) return;
    void model.motion('', IDLE_MOTION_INDEX, 1).catch(() => undefined);
  };

  const startSpeakingMotion = () => {
    if (!model) return;
    const index = 1 + Math.floor(Math.random() * SPEAK_MOTION_COUNT);
    currentMotion = index;
    void model.motion('', index, 2).catch(() => undefined);
  };

  const haltPlayback = () => {
    speakSeq += 1;
    fetchAbort?.abort();
    fetchAbort = null;
    activeAnalyser = null;
    if (activeSource) {
      activeSource.onended = null;
      try {
        activeSource.stop();
      } catch {
        /* already stopped */
      }
      activeSource = null;
    }
    const current = settle;
    settle = null;
    current?.resolve();
    energy = 0;
    mouthValue = 0;
    mouthState = 'closed';
    setMouthParameter(0);
    currentState = 'idle';
    report();
  };

  const finishSpeech = (seq: number) => {
    if (seq !== speakSeq) return;
    const current = settle;
    settle = null;
    activeSource = null;
    activeAnalyser = null;
    energy = 0;
    mouthValue = 0;
    mouthState = 'closed';
    setMouthParameter(0);
    currentState = 'idle';
    startIdleMotion();
    setChip('Live2D 讲解员在线', 'online');
    report();
    current?.resolve();
  };

  const layout = () => {
    if (!app || !model || !host) return;
    const width = Math.max(1, app.renderer.width / app.renderer.resolution);
    const height = Math.max(1, app.renderer.height / app.renderer.resolution);
    model.anchor.set(0.5, 1);
    const scale = Math.min((width * 0.98) / naturalWidth, (height * 0.98) / naturalHeight);
    model.scale.set(scale);
    model.position.set(width / 2, height - 2);
  };

  const resize = () => {
    if (!host || !app || !model) return;
    const rect = host.getBoundingClientRect();
    const width = Math.max(1, Math.floor(rect.width || 1));
    const height = Math.max(1, Math.floor(rect.height || 1));
    app.renderer.resize(width, height);
    layout();
    report();
  };

  const tick = () => {
    if (!app || !model || destroyed) return;
    let raw = 0;
    if (activeAnalyser) {
      if (!samples || samples.length !== activeAnalyser.fftSize) samples = new Float32Array(activeAnalyser.fftSize);
      activeAnalyser.getFloatTimeDomainData(samples);
      let sum = 0;
      for (let index = 0; index < samples.length; index += 1) sum += samples[index] * samples[index];
      raw = Math.sqrt(sum / samples.length);
    }
    const target = raw < SILENCE_GATE ? 0 : raw;
    energy += (target - energy) * (target > energy ? 0.24 : 0.11);
    const nextMouth = Math.min(1, Math.max(0, (energy - SILENCE_GATE) / MOUTH_RANGE));
    mouthValue = nextMouth;
    const nextState = energy < SILENCE_GATE ? 'closed' : energy < 0.045 ? 'small' : energy < 0.085 ? 'medium' : 'large';
    mouthState = nextState;
    if (nextState !== lastMouthState) lastMouthState = nextState;
    setMouthParameter(mouthValue);
    report();
  };

  return {
    kind: 'live2d',

    async mount(container: HTMLElement, scene: AvatarSceneContext): Promise<void> {
      destroyed = false;
      host = container;
      sceneContext = scene;
      container.classList.add('live2d-host', 'xmov-host');
      container.innerHTML = '';
      canvas = document.createElement('canvas');
      canvas.className = 'live2d-canvas';
      canvas.setAttribute('aria-label', `${scene.avatarName} Live2D 数字人`);
      chip = document.createElement('div');
      chip.className = 'xmov-chip';
      setChip('Live2D 形象加载中…', 'busy');
      container.append(canvas, chip);
      const rect = container.getBoundingClientRect();
      const width = Math.max(1, Math.floor(rect.width || 1));
      const height = Math.max(1, Math.floor(rect.height || 1));
      const resolution = Math.min(2, Math.max(1, window.devicePixelRatio || 1));
      app = new PIXI.Application({
        view: canvas, width, height, backgroundAlpha: 0, antialias: true,
        autoDensity: true, resolution, sharedTicker: true,
      });
      try {
        const loaded = await Live2DModel.from(MODEL_URL, { autoInteract: false });
        if (destroyed) {
          loaded.destroy();
          return;
        }
        model = loaded;
        // 口型完全由我们的 TTS 能量驱动，关闭库自带的随机口型/唇形参数。
        const internal = model.internalModel as unknown as { lipSync: boolean };
        internal.lipSync = false;
        app.stage.addChild(model);
        naturalWidth = Math.max(1, model.width);
        naturalHeight = Math.max(1, model.height);
        layout();
        startIdleMotion();
        if (typeof ResizeObserver !== 'undefined') {
          resizeObserver = new ResizeObserver(resize);
          resizeObserver.observe(container);
        }
        app.ticker.add(tick);
        ready = true;
        canvas.dataset.rendererReady = 'true';
        setChip('Live2D 讲解员在线', 'online');
        report();
        if (currentState === 'thinking') setMouthParameter(0);
      } catch (error) {
        setChip(`Live2D 加载失败：${error instanceof Error ? error.message.slice(0, 80) : '未知错误'}`, 'warn');
        if (canvas) canvas.dataset.rendererError = '1';
      }
    },

    setState(state: AvatarState): void {
      currentState = state;
      if (state === 'idle' && !activeAnalyser && ready) startIdleMotion();
    },

    setEmotion(emotion: Emotion): void {
      currentEmotion = emotion;
      void currentEmotion;
    },

    async speak(payload: SpeakPayload): Promise<void> {
      const text = (payload.text ?? '').trim();
      if (!text || destroyed) return;
      haltPlayback();
      const seq = speakSeq;
      currentState = 'rendering';
      setChip('Live2D 声音渲染中…', 'busy');
      report();

      await new Promise<void>((resolve, reject) => {
        settle = { resolve, reject };
        void (async () => {
          try {
            const controller = new AbortController();
            fetchAbort = controller;
            const response = await fetch(`${apiBase()}/api/public/voice/audio`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({
                area_id: sceneContext?.areaId ?? '',
                text,
                speed: payload.speed && payload.speed > 0 ? payload.speed : 1,
              }),
              signal: controller.signal,
            });
            if (!response.ok) {
              let detail = `声音合成失败（HTTP ${response.status}）`;
              try {
                const body = (await response.json()) as { detail?: string };
                if (body.detail) detail = body.detail;
              } catch {
                /* response is not JSON */
              }
              throw new Error(detail);
            }
            const data = await response.arrayBuffer();
            if (seq !== speakSeq) return;
            const audio = ensureAudioContext();
            const buffer = await audio.decodeAudioData(data.slice(0));
            if (seq !== speakSeq) return;
            if (audio.state === 'suspended') await audio.resume();
            const source = audio.createBufferSource();
            const analyserNode = audio.createAnalyser();
            analyserNode.fftSize = 1024;
            analyserNode.smoothingTimeConstant = 0;
            source.buffer = buffer;
            source.connect(analyserNode);
            analyserNode.connect(audio.destination);
            activeSource = source;
            activeAnalyser = analyserNode;
            samples = new Float32Array(analyserNode.fftSize);
            source.onended = () => finishSpeech(seq);
            source.start();
            currentState = 'speaking';
            startSpeakingMotion();
            setChip('Live2D 讲解中…', 'busy');
            report();
            payload.onPlaybackStart?.();
          } catch (error) {
            if (seq !== speakSeq) return;
            activeSource = null;
            activeAnalyser = null;
            currentState = 'idle';
            setChip(`Live2D 声音暂不可用：${error instanceof Error ? error.message.slice(0, 80) : '未知错误'}`, 'warn');
            const current = settle;
            settle = null;
            current?.reject(error instanceof Error ? error : new Error(String(error)));
          }
        })();
      });
    },

    stopSpeaking(): void {
      haltPlayback();
      if (ready) {
        startIdleMotion();
        setChip('Live2D 讲解员在线', 'online');
      }
    },

    destroy(): void {
      destroyed = true;
      haltPlayback();
      resizeObserver?.disconnect();
      resizeObserver = null;
      if (app) {
        try { app.ticker.remove(tick); } catch { /* ignore */ }
      }
      if (model) {
        model.destroy();
        model = null;
      }
      if (app) {
        app.destroy(true, { children: true, texture: true, baseTexture: true });
        app = null;
      }
      if (audioContext) {
        void audioContext.close().catch(() => undefined);
        audioContext = null;
      }
      if (host) {
        host.classList.remove('live2d-host', 'xmov-host');
        host.innerHTML = '';
      }
      host = null;
      canvas = null;
      chip = null;
      sceneContext = null;
      ready = false;
    },
  };
}
