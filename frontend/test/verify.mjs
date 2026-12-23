import { chromium } from 'playwright-core';
import { mkdirSync } from 'node:fs';

const BASE = process.env.BASE_URL ?? 'http://127.0.0.1:5174';
const SHOT_DIR = 'test-output';
mkdirSync(SHOT_DIR, { recursive: true });

const errors = [];
const failures = [];

async function main() {
  const browser = await chromium.launch({ channel: 'msedge', headless: true });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.on('pageerror', (err) => errors.push(`pageerror: ${err.message}`));
  page.on('console', (msg) => {
    if (msg.type() === 'error') errors.push(`console: ${msg.text()}`);
  });
  page.on('response', (response) => {
    if (response.status() >= 400) errors.push(`HTTP ${response.status()} ${response.request().method()} ${response.url()}`);
  });

  const shot = async (name) => page.screenshot({ path: `${SHOT_DIR}/${name}.png`, fullPage: false });
  const expectText = async (text, where) => {
    const count = await page.getByText(text, { exact: false }).count();
    if (!count) failures.push(`[${where}] 缺少文本「${text}」`);
  };

  // 1. 游客端
  await page.goto(`${BASE}/visitor/welcome`, { waitUntil: 'networkidle' });
  await expectText('灵山智游', 'welcome');
  await expectText('讲解员', 'welcome');
  await shot('01-visitor-welcome');

  await page.goto(`${BASE}/visitor/chat`, { waitUntil: 'networkidle' });
  await page.waitForSelector('textarea[placeholder*="想问"]', { timeout: 15000 });
  await shot('02-visitor-chat');

  // 真实发问：走 SSE -> 后端检索/模型 -> 流式回答
  await page.fill('textarea[placeholder*="想问"]', '灵山胜境有哪些主要景点？');
  await page.getByRole('button', { name: '发送' }).click();
  await page.waitForFunction(
    () => {
      const bubbles = document.querySelectorAll('.msg.assistant .bubble');
      const last = bubbles[bubbles.length - 1];
      return bubbles.length >= 2 && !!last && !last.classList.contains('streaming') && (last.textContent ?? '').trim().length > 10;
    },
    null,
    { timeout: 120000 },
  );
  await shot('02b-visitor-chat-answer');

  await page.goto(`${BASE}/visitor/route`, { waitUntil: 'networkidle' });
  await expectText('路线', 'route');
  await page.getByRole('button', { name: /生成推荐路线/ }).click();
  await page.waitForSelector('.route-card', { timeout: 30000 });
  await shot('03-visitor-route');

  await page.goto(`${BASE}/visitor/locate`, { waitUntil: 'networkidle' });
  await expectText('定位', 'locate');
  await shot('04-visitor-locate');

  // 2. 管理后台登录
  await page.goto(`${BASE}/admin/login`, { waitUntil: 'networkidle' });
  await page.fill('input[placeholder="admin"]', 'admin');
  await page.fill('input[type="password"]', 'admin');
  await page.getByRole('button', { name: /进入后台/ }).click();
  await page.waitForURL('**/admin/dashboard', { timeout: 15000 });
  await expectText('运营总览', 'admin-dashboard');
  await shot('05-admin-dashboard');

  // 3. 后台各页
  for (const [path, name, text] of [
    ['/admin/knowledge', '06-admin-knowledge', '文档与知识块'],
    ['/admin/avatar', '07-admin-avatar', '数字人形象'],
    ['/admin/reports', '08-admin-reports', '生成报告'],
    ['/admin/screen', '09-admin-screen', '运营大屏'],
    ['/admin/system', '10-admin-system', '用户与角色'],
  ]) {
    await page.goto(`${BASE}${path}`, { waitUntil: 'networkidle' });
    await expectText(text, path);
    await shot(name);
  }

  // 4. 知识库上传弹窗（交互）
  await page.goto(`${BASE}/admin/knowledge`, { waitUntil: 'networkidle' });
  await page.getByRole('button', { name: /上传文档/ }).click();
  await expectText('上传知识文档', 'upload-modal');
  await shot('11-admin-upload-modal');
  await page.keyboard.press('Escape');

  await browser.close();
}

main()
  .then(() => {
    console.log(errors.length ? `PAGE ERRORS:\n${errors.join('\n')}` : 'NO PAGE/CONSOLE ERRORS');
    console.log(failures.length ? `TEXT FAILURES:\n${failures.join('\n')}` : 'ALL TEXT CHECKS PASSED');
    process.exit(errors.length || failures.length ? 1 : 0);
  })
  .catch((err) => {
    console.error('VERIFY FAILED:', err);
    process.exit(2);
  });
