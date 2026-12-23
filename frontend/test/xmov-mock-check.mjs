import { chromium } from 'playwright-core';

/**
 * 不访问 XMOV 的真实服务：拦截 scenes 响应塞入一个豆包声线，并用假的
 * XingyunAvatarAgent 验证新版适配器确实把 tts_config(HSPro2 + speaker_id)
 * 传给 SDK，并走通“回答结束 → speak → speak_end”的调用链。
 */
const BASE = process.env.BASE_URL ?? 'http://127.0.0.1:5174';
const browser = await chromium.launch({ channel: 'msedge', headless: true });
const context = await browser.newContext({ viewport: { width: 1440, height: 980 } });
await context.addInitScript(() => {
  window.localStorage.setItem('xj.dh.kind', 'xmov');
  window.localStorage.setItem('xj.xmov.config', JSON.stringify({
    appId: 'fake-app', appSecret: 'fake-secret',
    gatewayServer: 'https://nebula-agent.xingyun3d.com/user/v1/ttsa_v2/session',
    ttsProviderConfig: JSON.stringify({ app_id: 'tts-app', access_token: 'tts-token' }),
  }));
  window.__xmovMock = { speaks: [] };
  class FakeXingyunAvatarAgent {
    constructor(options) {
      this.options = options;
      window.__xmovMock.options = options;
    }
    async init() {
      const options = this.options;
      setTimeout(() => options.onStatusChange?.(0), 10);
      return Promise.resolve();
    }
    speak(text, start, end) {
      window.__xmovMock.speaks.push({ text, start, end });
      const options = this.options;
      setTimeout(() => {
        options.onSpeakStateChange?.('speak_start');
        options.onVoiceStateChange?.('voice_start');
        setTimeout(() => {
          options.onSpeakStateChange?.('speak_end');
          options.onVoiceStateChange?.('voice_end');
        }, 150);
      }, 10);
      return undefined;
    }
    interrupt() { return 0; }
    idle() {}
    listen() {}
    think() {}
    destroy() { return Promise.resolve(); }
  }
  window.XingyunAvatarAgent = FakeXingyunAvatarAgent;
});

const page = await context.newPage();
const errors = [];
page.on('pageerror', (error) => errors.push(`pageerror: ${error.message}`));
page.on('console', (message) => {
  if (message.type() === 'error' && !/WebGL|Failed to load resource/.test(message.text())) errors.push(`console: ${message.text()}`);
});
await page.route('**/api/public/scenes', async (route) => {
  const response = await route.fetch();
  const scenes = await response.json();
  for (const scene of scenes) {
    scene.avatar.voice = {
      id: 'voice_mock', name: '测试声线', provider: 'doubao', model: 'seed-icl-2.0',
      speaker_id: 'S_test_voice_001', status: 'ready', xmov_provider: 'HSPro2', language: 'zh',
    };
  }
  await route.fulfill({ response, json: scenes });
});

await page.goto(`${BASE}/visitor/chat`, { waitUntil: 'networkidle' });
await page.waitForSelector('.stage-card[data-dh-kind="xmov"]');
await page.waitForFunction(() => window.__xmovMock?.options, null, { timeout: 15000 });
const ttsConfig = await page.evaluate(() => window.__xmovMock.options.tts_config);
const ttsProviderConfig = await page.evaluate(() => window.__xmovMock.options.tts_config?.provider_config);
console.log('tts_config:', JSON.stringify(ttsConfig));
const layoutDebug = await page.evaluate(() => {
  const pick = (selector) => {
    const el = document.querySelector(selector);
    if (!el) return null;
    const r = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return {
      selector, width: Math.round(r.width), height: Math.round(r.height),
      display: style.display, visibility: style.visibility, opacity: style.opacity,
      position: style.position, zIndex: style.zIndex, overflow: style.overflow,
    };
  };
  return {
    nodes: ['.stage-card', '.stage-card .stage-frame', '.dh-host', '.xmov-canvas', '.xmov-loading', '.xmov-fallback']
      .map(pick).filter(Boolean),
    childCanvas: Boolean(document.querySelector('.xmov-canvas canvas')),
    layoutConfig: window.__xmovMock.options.config?.layout,
    topAtCenter: (() => {
      const el = document.querySelector('.xmov-canvas');
      if (!el) return null;
      const r = el.getBoundingClientRect();
      const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return hit ? `${hit.tagName}.${hit.className}` : null;
    })(),
  };
});
console.log('layout:', JSON.stringify(layoutDebug));
await page.evaluate(() => window.__xmovMock.options.onMessage({ code: 30002, message: '运行期错误模拟' }));
await page.waitForTimeout(80);
const fallbackStillHiddenAfterRuntimeError = await page.locator('.xmov-fallback').first()
  .evaluate((el) => el.classList.contains('is-hidden') || getComputedStyle(el).opacity === '0');

await page.locator('.composer textarea').fill('灵山大佛有多高？');
await page.getByRole('button', { name: '发送', exact: true }).click();
await page.waitForFunction(() => window.__xmovMock.speaks.length > 0, null, { timeout: 30000 });
const speaks = await page.evaluate(() => window.__xmovMock.speaks);
console.log('speak calls:', speaks.length, speaks[0]?.text?.slice(0, 40));
const rightConfig = ttsConfig?.provider === 'HSPro2'
  && ttsConfig?.speaker_id === 'S_test_voice_001'
  && ttsProviderConfig?.access_token === 'tts-token'
  && ttsConfig?.provider_config?.cluster === 'seed-icl-2.0'
  && ttsConfig?.provider_config?.api_url === 'wss://openspeech.bytedance.com/api/v3/tts/bidirection';
const canvasLayoutReady = layoutDebug.layoutConfig?.container?.size?.[0] > 100
  && layoutDebug.layoutConfig?.container?.size?.[1] > 100;
console.log('rightConfig:', rightConfig, 'fallbackStillHiddenAfterRuntimeError:', fallbackStillHiddenAfterRuntimeError);
console.log('canvasLayoutReady:', canvasLayoutReady);

await page.waitForSelector('.stage-state');
await page.screenshot({ path: 'test-output/25-xmov-mock-speaking.png' });
await browser.close();
if (errors.length) console.log(errors.join('\n'));
process.exit(rightConfig && canvasLayoutReady && fallbackStillHiddenAfterRuntimeError
  && speaks.length > 0 && errors.length === 0 ? 0 : 1);
