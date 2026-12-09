import fs from 'node:fs';
import path from 'node:path';
import { chromium } from 'playwright';

const SHOT_DIR = process.env.SHOT_DIR || './screenshots';
fs.mkdirSync(SHOT_DIR, { recursive: true });

export function log(...a) { console.log('[web]', ...a); }
export function ok(...a)  { console.log('\x1b[32m[ OK ]\x1b[0m', ...a); }
export function info(...a){ console.log('\x1b[36m[INFO]\x1b[0m', ...a); }
export function warn(...a){ console.log('\x1b[33m[WARN]\x1b[0m', ...a); }
export function err(...a) { console.log('\x1b[31m[ERR ]\x1b[0m', ...a); }

export function escapeRegExp(s) {
  return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

export async function launch({ headed = false } = {}) {
  const browser = await chromium.launch({
    headless: !headed,
    args: [
      '--no-sandbox',
      '--disable-dev-shm-usage',
      '--disable-gpu',
      '--disable-software-rasterizer',
    ],
  });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    ignoreHTTPSErrors: true,
  });
  const page = await context.newPage();
  page.setDefaultTimeout(Number(process.env.WEB_TIMEOUT_MS || 120000));
  return { browser, context, page };
}

let shotSeq = 0;        // 延迟初始化：扫描 SHOT_DIR 已有序号，跨进程连续编号（config 和 chat 不互相覆盖）
let shotSeqReady = false;
async function initShotSeq() {
  if (shotSeqReady) return;
  shotSeqReady = true;
  try {
    const files = fs.readdirSync(SHOT_DIR);
    for (const f of files) {
      const m = f.match(/^(\d+)-.*\.png$/);
      if (m) shotSeq = Math.max(shotSeq, parseInt(m[1], 10));
    }
  } catch {}
}
// CDP 会话缓存（每页一个）：用 Page.captureScreenshot 抓屏，不等待字体加载
// （playwright 自带 screenshot 会阻塞在 document.fonts.ready，字体慢时必然超时）
const cdpSessions = new WeakMap();
async function getCdp(page) {
  let s = cdpSessions.get(page);
  if (!s) { s = await page.context().newCDPSession(page); cdpSessions.set(page, s); }
  return s;
}

export async function shot(page, name) {
  await initShotSeq();
  // 最多尝试 3 次
  for (let attempt = 1; attempt <= 3; attempt++) {
    shotSeq += 1;
    const file = path.join(SHOT_DIR, `${String(shotSeq).padStart(2,'0')}-${name}.png`);
    try {
      // 优先 CDP 抓屏：立即返回，不等字体
      const cdp = await getCdp(page);
      const { data } = await Promise.race([
        cdp.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false }),
        new Promise((_, rej) => setTimeout(() => rej(new Error('CDP 截图超时')), 8000)),
      ]);
      fs.writeFileSync(file, Buffer.from(data, 'base64'));
      info('截图', file + (attempt > 1 ? `（第 ${attempt} 次尝试成功）` : ''));
      return;
    } catch (e) {
      warn(`截图失败（第 ${attempt}/3 次）`, e.message);
      fs.rmSync(file, { force: true });
      shotSeq -= 1;
      if (attempt < 3) {
        await new Promise(r => setTimeout(r, 1500));
        // CDP 会话可能已失效，换新页会话重试；末次回退 playwright screenshot（长超时）
        if (attempt >= 2) {
          try {
            await page.screenshot({ path: path.join(SHOT_DIR, `${String(shotSeq+1).padStart(2,'0')}-${name}.png`), fullPage: false, timeout: 20000, animations: 'disabled' });
            shotSeq += 1;
            info('截图（playwright 回退）', path.join(SHOT_DIR, `${String(shotSeq).padStart(2,'0')}-${name}.png`));
            return;
          } catch (e2) { warn('playwright 回退也失败', e2.message); }
        }
      }
    }
  }
}

// 等待网络空闲（容错；SPA 持续连接时 networkidle 可能超时，不阻塞）
export async function settle(page, ms = 800) {
  try { await page.waitForLoadState('domcontentloaded', { timeout: 5000 }); } catch {}
  await page.waitForTimeout(ms);
}

// 按文本点击（优先按钮/链接 role，再退到任意可见文本）
export async function clickText(page, re, { role, exact = false } = {}) {
  const name = re instanceof RegExp ? re : new RegExp(escapeRegExp(re));
  const opts = exact ? { name, exact: true } : { name };
  let loc;
  if (role) {
    loc = page.getByRole(role, opts);
  } else {
    loc = page.getByRole('button', opts)
      .or(page.getByRole('link', opts))
      .or(page.getByRole('menuitem', opts))
      .or(page.getByText(name)).first();
  }
  await loc.first().waitFor({ state: 'visible', timeout: 10000 });
  await loc.first().click();
  return loc.first();
}

// 填表单字段：依次试多种定位策略
// 适配 JiuwenSwarm UI：`<label>显示名</label><div><input></div>`（label 与 input 是兄弟，中间隔 div）
export async function fillField(page, re, value) {
  const name = re instanceof RegExp ? re : new RegExp(escapeRegExp(re));
  const src = name instanceof RegExp ? name.source : escapeRegExp(name);

  // 策略 1：evaluate 直接定位 label 后兄弟节点的 input（最适配 JiuwenSwarm 结构）
  const handle = await page.evaluateHandle((regexSrc) => {
    const re = new RegExp(regexSrc);
    for (const label of document.querySelectorAll('label')) {
      if (!re.test(label.innerText)) continue;
      // 向后找兄弟节点内的 input
      let sib = label.nextElementSibling;
      while (sib) {
        const inp = sib.querySelector ? sib.querySelector('input, textarea') : null;
        if (inp) return inp;
        sib = sib.nextElementSibling;
      }
      // 父元素内找
      const inp = label.parentElement?.querySelector('input, textarea');
      if (inp) return inp;
    }
    return null;
  }, src);

  if (handle && handle.asElement()) {
    info('  fillField 命中策略：evaluate(label→sibling→input)');
    const loc = page.locator(':root').filter({ has: page.locator(handle.asElement()) });
    // ElementHandle 直接 fill
    await handle.asElement().fill(value);
    return handle.asElement();
  }

  // 策略 2-4 兜底
  const strategies = [
    () => page.getByLabel(name).first(),
    () => page.getByPlaceholder(name).first(),
  ];
  for (let i = 0; i < strategies.length; i++) {
    try {
      const l = strategies[i]();
      await l.waitFor({ state: 'visible', timeout: 2500 });
      info(`  fillField 命中策略 #${i+2}`);
      await l.fill(value);
      return l;
    } catch {}
  }
  throw new Error(`无法定位字段：${name}`);
}

// 在 select/下拉里选某项（点开下拉后点匹配文本）
export async function pickOption(page, triggerRe, optionRe) {
  await clickText(page, triggerRe);
  await page.waitForTimeout(300);
  await clickText(page, optionRe instanceof RegExp ? optionRe : new RegExp(escapeRegExp(optionRe)));
}

// 关闭可能存在的 modal/弹窗（确认对话框、Toast 等）
export async function dismissModal(page) {
  try {
    // 1. 点常见确认/关闭按钮（force 跳过遮挡检查；确认离开类按钮优先）
    for (const re of [/确认离开/, /放弃更改/, /离开/, /确定/, /确认/, /关闭/, /取消/]) {
      try {
        const btn = page.locator('button', { hasText: re }).first();
        if (await btn.isVisible({ timeout: 300 }).catch(() => false)) {
          await btn.click({ force: true }).catch(() => {});
          await page.waitForTimeout(250);
        }
      } catch {}
    }
    // 2. ESC 兜底
    await page.keyboard.press('Escape').catch(()=>{});
    await page.waitForTimeout(200);
    // 3. 强制隐藏所有遮罩层（最后手段，避免拦截后续点击）
    await page.evaluate(() => {
      document.querySelectorAll('.modal-mask, [class*="modal-mask"], [class*="overlay"], [class*="backdrop"]').forEach(el => {
        el.style.display = 'none';
      });
    }).catch(()=>{});
  } catch {}
}

// 点击左侧导航（span.nav-item__label 定位，比 getByRole 更稳）
export async function clickNav(page, re) {
  // force 点击：弹窗遮罩可能异步出现并拦截，force 跳过遮挡检查直接命中导航项
  await page.locator('span.nav-item__label', { hasText: re }).first().click({ timeout: 10000, force: true });
  await page.waitForTimeout(600);
}

// 读取 .endpoints
// 查找顺序：当前 RUN_DIR → runs/ 下最新含 .endpoints 的子目录 → 当前/上级目录
export function loadEndpoints() {
  const fsSync = fs;
  const candidates = [
    process.env.RUN_DIR && path.join(process.env.RUN_DIR, '.endpoints'),
  ].filter(Boolean);
  // 在 runs/ 下按修改时间倒序找最近含 .endpoints 的子目录
  const runsRoot = process.env.RUN_DIR ? path.dirname(process.env.RUN_DIR) : '../runs';
  if (fsSync.existsSync(runsRoot)) {
    try {
      const subs = fsSync.readdirSync(runsRoot, { withFileTypes: true })
        .filter(d => d.isDirectory())
        .map(d => ({ name: d.name, mtime: fsSync.statSync(path.join(runsRoot, d.name)).mtimeMs }))
        .sort((a, b) => b.mtime - a.mtime);
      for (const s of subs) {
        const p = path.join(runsRoot, s.name, '.endpoints');
        if (fsSync.existsSync(p)) candidates.push(p);
      }
    } catch {}
  }
  candidates.push('./.endpoints', '../.endpoints');
  const f = candidates.find(p => fs.existsSync(p));
  if (!f) throw new Error(`未发现 .endpoints，请先运行 ./run.sh discover`);
  const obj = {};
  for (const line of fs.readFileSync(f, 'utf8').split('\n')) {
    const m = line.match(/^(\w+)=(.*)$/);
    if (m) obj[m[1]] = m[2];
  }
  return obj;
}

// 登录
export async function doLogin(page, url, user, pass, label) {
  info(`[${label}] 打开 ${url}`);
  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 30000 });
  await page.locator('input#login-username, input#user-login-username, input[type="text"]').first().waitFor({ state: 'visible', timeout: 20000 });
  info(`[${label}] 登录 ${user}`);
  // 用 evaluate 填表单（用原生 setter 触发 React onChange）
  const filled = await page.evaluate(({ u, p }) => {
    const ui = document.querySelector('input#login-username, input#user-login-username');
    const pi = document.querySelector('input#login-password, input#user-login-password');
    if (!ui || !pi) return false;
    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
    setter.call(ui, u);
    ui.dispatchEvent(new Event('input', { bubbles: true }));
    ui.dispatchEvent(new Event('change', { bubbles: true }));
    setter.call(pi, p);
    pi.dispatchEvent(new Event('input', { bubbles: true }));
    pi.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
  }, { u: user, p: pass });
  if (!filled) throw new Error('登录表单 input 未找到');
  await page.waitForTimeout(1000);
  // 等按钮启用并用 evaluate 点击（绕过 playwright locator 问题）
  let clicked = false;
  for (let i = 0; i < 15; i++) {
    clicked = await page.evaluate(() => {
      // 尝试多种 selector 找到 submit 按钮
      const btn = document.querySelector('button.user-login-primary')
        || document.querySelector('button[type="submit"]')
        || Array.from(document.querySelectorAll('button')).find(b => b.type === 'submit');
      if (btn && !btn.disabled) { btn.click(); return true; }
      return false;
    });
    if (clicked) break;
    await page.waitForTimeout(500);
  }
  if (!clicked) {
    info('submit 按钮未启用，强制点击');
    await page.evaluate(() => {
      const btn = document.querySelector('button.user-login-primary')
        || document.querySelector('button[type="submit"]');
      if (btn) btn.click();
    });
  }
  await settle(page, 2000);
  ok(`[${label}] 登录完成`);
}

// 单步包装：截图 + 失败时给出指向 selectors.mjs 的提示
// 单步包装：成功后可自行截成功图；失败自动截 FAIL 图（含页面上的错误信息）
export async function step(page, name, fn) {
  info(`→ ${name}`);
  try {
    await fn();
    ok(`✓ ${name}`);
  } catch (e) {
    err(`✗ ${name}: ${e.message}`);
    // 失败现场截图（文件名含 FAIL，包含页面上的错误弹窗/提示）
    await shot(page, `${name.replace(/\s+/g, '-')}-fail`).catch(() => {});
    throw new Error(`步骤失败 [${name}]：${e.message}`);
  }
}
