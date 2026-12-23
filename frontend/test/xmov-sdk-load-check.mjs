import { chromium } from 'playwright-core';

const browser = await chromium.launch({ channel: 'msedge', headless: true });
const page = await browser.newPage();
const errors = [];
page.on('pageerror', (error) => errors.push(error.message));
await page.goto(process.env.BASE_URL ?? 'http://127.0.0.1:5174/visitor/welcome', { waitUntil: 'networkidle' });
const result = await page.evaluate(async () => {
  try {
    await new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = 'https://media.xingyun3d.com/xingyun3d/general/litesdk/xmovAvatar_e2e@latest.js';
      script.onload = resolve;
      script.onerror = () => reject(new Error('script load error'));
      document.head.appendChild(script);
    });
    const proto = window.XingyunAvatarAgent?.prototype;
    return {
      ok: true, ctor: typeof window.XingyunAvatarAgent,
      methods: proto ? Object.getOwnPropertyNames(proto).filter((name) => name !== 'constructor') : [],
    };
  } catch (error) {
    return { ok: false, error: String(error) };
  }
});
console.log('XMOV new Agent SDK:', JSON.stringify(result));
if (errors.length) console.log('page errors:', errors);
await browser.close();
process.exit(result.ok && result.ctor === 'function' ? 0 : 1);
