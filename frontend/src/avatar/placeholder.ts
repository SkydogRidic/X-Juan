import type {
  AvatarSceneContext,
  AvatarState,
  DigitalHumanAdapter,
  Emotion,
  SpeakPayload,
} from './types';

/**
 * 内置「数字人接入预留位」渲染器：
 * 纯 Canvas 2D 绘制的 2D 讲解员示意形象 —— 支持待机呼吸/眨眼、聆听前倾、
 * 思考三点、播报口型（文本时长估算 + 口型模拟）、基础表情。
 *
 * 这是占位实现，不代表最终数字人效果；真实方案（Live2D / 视频流 / 3D）
 * 实现 `DigitalHumanAdapter` 后在 `registry.ts` 注册即可替换。
 */
export function createPlaceholderAvatar(options: { speed?: number } = {}): DigitalHumanAdapter {
  let canvas: HTMLCanvasElement | null = null;
  let ctx: CanvasRenderingContext2D | null = null;
  let raf = 0;
  let destroyed = false;
  let mounted = false;

  let state: AvatarState = 'idle';
  let emotion: Emotion = 'neutral';
  let speed = options.speed ?? 1;
  let scene: AvatarSceneContext | null = null;

  let start = 0;
  let blinkAt = 1200;
  let blinkStart = -1;
  let blinkDuration = 130;
  let mouthLevel = 0;
  let nextMouthAt = 0;
  let speakingUntil = 0;
  let speakText = '';
  let speakStart = 0;
  let speakResolve: (() => void) | null = null;

  const textures = {
    skin: '#f4d8c3',
    skinShade: '#e8c3a8',
    hair: '#2b2a33',
    hairShade: '#3d3b47',
    robe: '#0f6b5c',
    robeDark: '#0a5447',
    robeLight: '#e9f4ef',
    gold: '#c69749',
    ink: '#20272b',
    glow: 'rgba(35, 190, 160, 0.35)',
  };

  function sizeCanvas() {
    if (!canvas || !ctx) return;
    const rect = canvas.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.max(1, Math.round(rect.width * dpr));
    canvas.height = Math.max(1, Math.round(rect.height * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  function headTilt(now: number): number {
    if (state === 'listening') return Math.sin(now / 700) * 1.2 - 2;
    if (state === 'thinking') return Math.sin(now / 1200) * 1.6;
    return Math.sin(now / 2600) * 0.6;
  }

  function drawBody(w: number, h: number, now: number, tilt: number) {
    if (!ctx) return;
    const cx = w / 2;
    const baseY = h * 0.6;
    const breath = Math.sin(now / 1400) * 1.5;

    // 光晕
    const glow = ctx.createRadialGradient(cx, h * 0.46, 10, cx, h * 0.46, h * 0.5);
    glow.addColorStop(0, textures.glow);
    glow.addColorStop(1, 'rgba(35, 190, 160, 0)');
    ctx.fillStyle = glow;
    ctx.beginPath();
    ctx.arc(cx, h * 0.46, h * 0.5, 0, Math.PI * 2);
    ctx.fill();

    // 底座光环
    ctx.save();
    ctx.globalAlpha = 0.5;
    ctx.strokeStyle = 'rgba(15, 107, 92, 0.25)';
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.ellipse(cx, h * 0.93, w * 0.16, h * 0.025, 0, 0, Math.PI * 2);
    ctx.stroke();
    ctx.restore();

    // 站姿 robe（梯形）
    ctx.save();
    ctx.beginPath();
    ctx.moveTo(cx - w * 0.13, baseY + breath);
    ctx.quadraticCurveTo(cx - w * 0.2, baseY + h * 0.18, cx - w * 0.22, h * 0.9);
    ctx.lineTo(cx + w * 0.22, h * 0.9);
    ctx.quadraticCurveTo(cx + w * 0.2, baseY + h * 0.18, cx + w * 0.13, baseY + breath);
    ctx.closePath();
    const robeGrad = ctx.createLinearGradient(cx, baseY, cx, h * 0.9);
    robeGrad.addColorStop(0, textures.robe);
    robeGrad.addColorStop(0.6, textures.robeDark);
    robeGrad.addColorStop(1, '#083c33');
    ctx.fillStyle = robeGrad;
    ctx.fill();

    // 衣领
    ctx.strokeStyle = 'rgba(233, 244, 239, 0.55)';
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    ctx.moveTo(cx - w * 0.06, baseY + 4);
    ctx.lineTo(cx, baseY + h * 0.07);
    ctx.lineTo(cx + w * 0.06, baseY + 4);
    ctx.stroke();

    // 腰封
    ctx.fillStyle = 'rgba(198, 151, 73, 0.85)';
    ctx.fillRect(cx - w * 0.09, baseY + h * 0.11, w * 0.18, 2.4);

    // 小徽章
    ctx.beginPath();
    ctx.arc(cx + w * 0.075, baseY + h * 0.045, 3.2, 0, Math.PI * 2);
    ctx.fillStyle = textures.gold;
    ctx.fill();
    ctx.restore();

    drawHead(w, h, now, tilt, breath);
  }

  function drawHead(w: number, h: number, now: number, tilt: number, breath: number) {
    if (!ctx) return;
    const cx = w / 2;
    const cy = h * 0.44 + breath + tilt * 1.4;
    const rx = Math.min(w * 0.12, h * 0.145);
    const ry = rx * 1.16;

    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate((tilt * Math.PI) / 180);

    // 后发
    ctx.beginPath();
    ctx.ellipse(0, ry * 0.18, rx * 1.05, ry * 1.12, 0, 0, Math.PI * 2);
    ctx.fillStyle = textures.hair;
    ctx.fill();

    // 发髻
    ctx.beginPath();
    ctx.arc(0, -ry * 1.02, rx * 0.34, 0, Math.PI * 2);
    ctx.fillStyle = textures.hairShade;
    ctx.fill();
    ctx.beginPath();
    ctx.arc(0, -ry * 1.02, rx * 0.16, 0, Math.PI * 2);
    ctx.fillStyle = textures.gold;
    ctx.fill();

    // 脸
    ctx.beginPath();
    ctx.ellipse(0, 0, rx * 0.86, ry * 0.92, 0, 0, Math.PI * 2);
    ctx.fillStyle = textures.skin;
    ctx.fill();

    // 前发（刘海）
    ctx.beginPath();
    ctx.ellipse(0, -ry * 0.5, rx * 0.9, ry * 0.42, 0, Math.PI, 0);
    ctx.fillStyle = textures.hair;
    ctx.fill();
    ctx.beginPath();
    ctx.moveTo(-rx * 0.76, -ry * 0.2);
    ctx.quadraticCurveTo(-rx * 0.95, ry * 0.3, -rx * 0.7, ry * 0.62);
    ctx.lineTo(-rx * 0.66, -ry * 0.1);
    ctx.closePath();
    ctx.fillStyle = textures.hair;
    ctx.fill();

    // 腮红
    ctx.globalAlpha = 0.35;
    ctx.fillStyle = '#e7978c';
    ctx.beginPath();
    ctx.ellipse(-rx * 0.52, ry * 0.18, rx * 0.2, rx * 0.1, 0, 0, Math.PI * 2);
    ctx.fill();
    ctx.beginPath();
    ctx.ellipse(rx * 0.52, ry * 0.18, rx * 0.2, rx * 0.1, 0, 0, Math.PI * 2);
    ctx.fill();
    ctx.globalAlpha = 1;

    // 眉毛
    const browY = -ry * 0.2;
    const browTilt = emotion === 'angry' ? 0.12 : emotion === 'sad' ? -0.1 : 0;
    ctx.strokeStyle = textures.ink;
    ctx.lineWidth = Math.max(1.4, rx * 0.045);
    ctx.beginPath();
    ctx.moveTo(-rx * 0.5, browY - rx * 0.1 + browTilt * rx);
    ctx.lineTo(-rx * 0.18, browY + browTilt * rx * 0.4);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(rx * 0.5, browY - rx * 0.1 + browTilt * rx);
    ctx.lineTo(rx * 0.18, browY + browTilt * rx * 0.4);
    ctx.stroke();

    // 眼睛（眨眼）
    const blink = blinkElapsed(now);
    const eyeOpen = Math.max(0.06, 1 - blink);
    const eyeY = -ry * 0.02;
    const eyeRx = rx * 0.17;
    const eyeRy = rx * 0.2 * eyeOpen;
    ctx.fillStyle = textures.ink;
    for (const dx of [-rx * 0.36, rx * 0.36]) {
      ctx.beginPath();
      ctx.ellipse(dx, eyeY, eyeRx, eyeRy, 0, 0, Math.PI * 2);
      ctx.fill();
      if (eyeOpen > 0.45 && emotion !== 'happy') {
        ctx.fillStyle = 'rgba(255,255,255,0.85)';
        ctx.beginPath();
        ctx.arc(dx + eyeRx * 0.35, eyeY - eyeRy * 0.4, eyeRx * 0.24, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = textures.ink;
      }
    }

    // 嘴（口型等级 + 表情）
    const mouthY = ry * 0.42;
    const m = mouthLevel;
    const width = rx * (0.34 + m * 0.1);
    const height = rx * (0.06 + m * 0.24);
    ctx.fillStyle = '#b9483c';
    if (emotion === 'happy') {
      ctx.strokeStyle = '#b9483c';
      ctx.lineWidth = Math.max(1.6, rx * 0.05);
      ctx.beginPath();
      ctx.arc(0, mouthY - rx * 0.04, width * 0.6, 0.15 * Math.PI, 0.85 * Math.PI);
      ctx.stroke();
    } else if (emotion === 'sad' || emotion === 'angry') {
      ctx.strokeStyle = '#a04a3f';
      ctx.lineWidth = Math.max(1.6, rx * 0.05);
      ctx.beginPath();
      ctx.arc(0, mouthY + rx * 0.18, width * 0.6, 1.15 * Math.PI, 1.85 * Math.PI);
      ctx.stroke();
    } else if (emotion === 'surprised') {
      ctx.beginPath();
      ctx.ellipse(0, mouthY, rx * 0.09, rx * 0.12, 0, 0, Math.PI * 2);
      ctx.fill();
    } else if (m > 0.02) {
      ctx.beginPath();
      ctx.ellipse(0, mouthY, width, height, 0, 0, Math.PI * 2);
      ctx.fill();
    } else {
      ctx.strokeStyle = '#a04a3f';
      ctx.lineWidth = Math.max(1.4, rx * 0.04);
      ctx.beginPath();
      ctx.arc(0, mouthY - rx * 0.08, width * 0.55, 0.2 * Math.PI, 0.8 * Math.PI);
      ctx.stroke();
    }

    ctx.restore();

    // 状态特效
    if (state === 'listening') {
      ctx.save();
      ctx.strokeStyle = 'rgba(15, 107, 92, 0.35)';
      ctx.lineWidth = 2;
      const pulse = (Math.sin(now / 260) + 1) / 2;
      ctx.beginPath();
      ctx.arc(cx, cy, rx * (1.35 + pulse * 0.25), 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
    }
    if (state === 'thinking') {
      for (let i = 0; i < 3; i += 1) {
        const phase = (now / 380 + i * 0.6) % 3;
        const alpha = phase < 1 ? 0.2 + phase * 0.8 : phase < 2 ? 1 - (phase - 1) : 0.15;
        ctx.save();
        ctx.globalAlpha = Math.max(0.08, alpha);
        ctx.fillStyle = textures.robeDark;
        ctx.beginPath();
        ctx.arc(cx - rx * 0.55 + i * rx * 0.55, cy - ry * 1.55, Math.max(2.2, rx * 0.09), 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      }
    }
    if (state === 'speaking') {
      ctx.save();
      ctx.globalAlpha = 0.6;
      ctx.strokeStyle = 'rgba(198, 151, 73, 0.45)';
      ctx.lineWidth = 1.4;
      const rings = 2;
      for (let i = 0; i < rings; i += 1) {
        const t = ((now / 900 + i / rings) % 1);
        ctx.beginPath();
        ctx.arc(cx, cy + ry * 0.2, rx * (1.2 + t * 0.7), 0, Math.PI * 2);
        ctx.globalAlpha = 0.45 * (1 - t);
        ctx.stroke();
      }
      ctx.restore();
    }
  }

  function blinkElapsed(now: number): number {
    if (blinkStart < 0) return 0;
    const t = (now - blinkStart) / blinkDuration;
    if (t <= 0 || t >= 1) return 0;
    return Math.sin(t * Math.PI);
  }

  function tick(now: number) {
    if (destroyed || !ctx || !canvas) return;
    const rect = canvas.getBoundingClientRect();
    const w = rect.width;
    const h = rect.height;
    if (w < 10 || h < 10) {
      raf = requestAnimationFrame(tick);
      return;
    }

    if (now > blinkAt && blinkStart < 0) {
      blinkStart = now;
      blinkAt = now + 2600 + Math.random() * 2600;
    }
    if (blinkStart >= 0 && now - blinkStart > blinkDuration) blinkStart = -1;

    if (state === 'speaking') {
      if (now > speakingUntil) {
        state = 'idle';
        mouthLevel = 0;
        speakResolve?.();
        speakResolve = null;
      } else if (now >= nextMouthAt) {
        const energy = 0.35 + 0.65 * Math.abs(Math.sin(now / 130 + Math.sin(now / 700)));
        mouthLevel = Math.round(energy * 3) / 3;
        if (Math.random() < 0.18) mouthLevel = 0;
        nextMouthAt = now + 80 + Math.random() * 70;
      }
    } else {
      mouthLevel = 0;
    }

    ctx.clearRect(0, 0, w, h);
    const tilt = headTilt(now);
    drawBody(w, h, now, tilt);

    raf = requestAnimationFrame(tick);
  }

  return {
    kind: 'placeholder',
    async mount(container, context) {
      if (destroyed) throw new Error('数字人适配器已销毁');
      scene = context;
      canvas = document.createElement('canvas');
      canvas.className = 'dh-canvas';
      canvas.setAttribute('role', 'img');
      canvas.setAttribute('aria-label', `${context.avatarName}（数字人接入预留位）`);
      container.appendChild(canvas);
      ctx = canvas.getContext('2d');
      sizeCanvas();
      window.addEventListener('resize', sizeCanvas);
      mounted = true;
      start = performance.now();
      blinkAt = start + 900;
      raf = requestAnimationFrame(tick);
    },
    setState(next) {
      state = next;
      if (next !== 'speaking') {
        mouthLevel = 0;
      }
    },
    setEmotion(next) {
      emotion = next;
    },
    speak(payload: SpeakPayload) {
      if (!mounted) return Promise.resolve();
      speakText = payload.text;
      speakStart = performance.now();
      const sp = Math.max(0.8, Math.min(1.5, payload.speed ?? speed));
      const duration = Math.min(18000, Math.max(900, (payload.text.length / (7.5 * sp)) * 1000));
      speakingUntil = speakStart + duration;
      state = 'speaking';
      nextMouthAt = 0;
      payload.onPlaybackStart?.();
      return new Promise<void>((resolve) => {
        speakResolve = resolve;
      });
    },
    stopSpeaking() {
      if (state === 'speaking') {
        state = 'idle';
        mouthLevel = 0;
      }
      speakResolve?.();
      speakResolve = null;
    },
    destroy() {
      destroyed = true;
      mounted = false;
      cancelAnimationFrame(raf);
      window.removeEventListener('resize', sizeCanvas);
      speakResolve?.();
      speakResolve = null;
      canvas?.remove();
      canvas = null;
      ctx = null;
      speakText = '';
    },
  };
}
