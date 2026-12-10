// 步骤 7：user-web 聊天与沙箱冒烟（user1 登录）
//   发送 "你好"   → 检查正常输出
//   发送 "ls"     → 检查沙箱执行正常
//   发送 write-file 工具写文件 → 检查沙箱执行正常
//
// 用法: node user_chat.mjs [--headed]
// 依赖: ./.endpoints（先 ./run.sh discover）
import { pathToFileURL } from 'node:url';
import * as S from './lib/selectors.mjs';
import { launch, loadEndpoints, doLogin, step, clickText, settle, shot, info, ok, err, warn } from './lib/helpers.mjs';

const USER1      = process.env.USER1_NAME || 'user1';
const USER1_PASS = process.env.USER1_PASS || 'user1';
const headed = process.argv.includes('--headed');

const ERR_KEYWORDS = /error|exception|失败|错误|超时|timeout|无法|not\s+found|traceback/i;

// 完成度快照：所有 completed-work-chip（回复级/工具级/streak 级）文案的计数表。
// 不能用绝对总数判断新回复：发送新消息后 UI 重渲染可能收起上一轮已展开的工具 chip，
// 绝对总数可能不增反降（曾导致 write-file 回复已成功仍误报 90s 超时）；
// 按文案计数对比则对 chip 消失/保留两种情形都免疫
async function chipCounts(page) {
  return page.evaluate(() => {
    const counts = {};
    for (const c of document.querySelectorAll('button.completed-work-chip')) {
      const t = c.innerText.replace(/\s+/g, ' ').trim();
      counts[t] = (counts[t] || 0) + 1;
    }
    return counts;
  });
}

function countsGrew(before, now) {
  for (const [t, n] of Object.entries(now)) {
    if (n > (before[t] || 0)) return true;
  }
  return false;
}

// 提取最后一条 AI 回复文本（最后一个 "Took X.XXs" 标记之后的内容，截到时间戳行）
async function lastResponseText(page) {
  const t = await page.evaluate(() => document.body.innerText);
  const idx = t.lastIndexOf('Took ');
  if (idx < 0) return '';
  const seg = t.slice(idx).split('\n');
  const out = [];
  for (const line of seg.slice(1)) {
    if (/^\d{4}-\d{2}-\d{2}[ T]/.test(line)) break; // 时间戳行即回复结束
    out.push(line);
  }
  return out.join('\n').trim();
}

// 工具执行详情是三层折叠结构（chip "Took X.XXs" → streak "Completed N thoughts, N tool calls" →
// 工具树头 "Completed: System · Bash"），逐层点击展开，让 Tool name/Arguments/Result 进入截图；
// 采用状态机循环：每层点完等 DOM 稳定再检查下一层，全部展开后把最后一个详情滚入视口
export async function expandToolBlocks(page) {
  try {
    let chipClicked = 0, streakClicked = 0, headerClicked = 0;
    // 第一层：未展开的顶层 chip（排除 streak 子 chip）
    for (let r = 0; r < 3; r++) {
      const collapsed = page.locator('button.completed-work-chip:not([class*="streak"]):not(.is-expanded):visible');
      const n = await collapsed.count();
      if (n === 0) break;
      for (let i = 0; i < n; i++) {
        await collapsed.nth(i).click({ timeout: 5000 }).catch(() => {});
        chipClicked++;
        await page.waitForTimeout(800);
      }
    }
    // 第二层：未展开的 streak 子 chip
    for (let r = 0; r < 3; r++) {
      const collapsed = page.locator('button[class*="streak"]:not(.is-expanded):visible');
      const n = await collapsed.count();
      if (n === 0) break;
      for (let i = 0; i < n; i++) {
        await collapsed.nth(i).click({ timeout: 5000 }).catch(() => {});
        streakClicked++;
        await page.waitForTimeout(800);
      }
    }
    // 第三层：未展开的工具树头（点开显示 Tool name/Arguments/Result）
    for (let r = 0; r < 3; r++) {
      const collapsed = page.locator('button.tool-tree__header:not([aria-expanded="true"]):visible');
      const n = await collapsed.count();
      if (n === 0) break;
      for (let i = 0; i < n; i++) {
        await collapsed.nth(i).click({ timeout: 5000 }).catch(() => {});
        headerClicked++;
        await page.waitForTimeout(800);
      }
    }
    // 最后一个工具详情滚入视口
    const lastDetail = page.locator('[data-testid="chat-panel-tool-execution-details"]').last();
    const detailVisible = await lastDetail.isVisible().catch(() => false);
    if (detailVisible) {
      await lastDetail.scrollIntoViewIfNeeded().catch(() => {});
      await page.waitForTimeout(400);
    }
    const toolNameCount = await page.getByText('Tool name').count();
    info(`工具调用展开：chip ${chipClicked} / streak ${streakClicked} / 树头 ${headerClicked}（详情可见: ${detailVisible}，Tool name ${toolNameCount} 处）`);
    if (chipClicked === 0 && streakClicked === 0 && headerClicked === 0) info('本条回复无新的工具调用（模型直接回答或均已展开）');
    if (detailVisible && !toolNameCount) warn('详情面板已开但未见 Tool name，请人工核对截图');
    return headerClicked;
  } catch (e) { warn('展开工具调用详情失败（不影响主流程）:', e.message); return 0; }
}

// 发送一条消息并等待本轮回复完成
export async function sendMessage(page, text, { timeoutMs } = {}) {
  const timeout = timeoutMs ?? Number(process.env.CHAT_REPLY_TIMEOUT_MS || 120000);
  const deadline = Date.now() + timeout;
  const input = page.locator('.chat-input-editor').first();
  await input.waitFor({ state: 'visible', timeout: 15000 });
  const before = await chipCounts(page);
  await input.click();
  await page.keyboard.type(text, { delay: 30 });
  await page.waitForTimeout(300);
  await page.keyboard.press('Enter');
  // 等新回复出现（任一 chip 文案计数超过发送前），最多 timeoutMs
  while (Date.now() < deadline) {
    await page.waitForTimeout(1500);
    if (countsGrew(before, await chipCounts(page))) {
      // 等本轮流式结束：工具 chip 在流式期间陆续出现，chip 集合连续 2 次轮询
      // 不再变化（≈3s）即视为本轮完成，避免只等到第一个工具 chip 就拿半截回复
      let prev = JSON.stringify(await chipCounts(page));
      let stable = 0;
      while (Date.now() < deadline && stable < 2) {
        await page.waitForTimeout(1500);
        const cur = JSON.stringify(await chipCounts(page));
        stable = cur === prev ? stable + 1 : 0;
        prev = cur;
      }
      await page.waitForTimeout(1000); // 等文本渲染稳定
      return await lastResponseText(page);
    }
  }
  // 超时必须显式失败——页面上最后一个 Took 标记属于上一条回复，返回 lastResponseText
  // 会把上一条回复的文本当本次结果送去断言（含"文件/完成"等词即假 PASS）
  const now = await chipCounts(page);
  throw new Error(`等待 ${Math.round(timeout / 1000)}s 内未出现新回复（消息: ${text}），沙箱/对话可能未执行。`
    + `chip计数 发送前=${JSON.stringify(before)} 超时时=${JSON.stringify(now)}`);
}

function assertOutput(label, text, keywords) {
  info(`[${label}] 回复内容（前 500 字）:\n${(text||'(空)').slice(0,500)}`);
  if (!text) { err(`[${label}] FAIL：无回复内容`); return false; }
  if (ERR_KEYWORDS.test(text) && !(keywords && keywords.test(text))) {
    warn(`[${label}] 回复中疑似包含错误关键词，请人工复核`);
  }
  if (keywords && !keywords.test(text)) {
    err(`[${label}] FAIL：未命中期望关键词 ${keywords}`);
    return false;
  }
  ok(`[${label}] PASS`);
  return true;
}

async function main() {
  const ep = loadEndpoints();
  if (!ep.USER_WEB_URL) throw new Error('USER_WEB_URL 未找到，请先 ./run.sh discover');
  const { browser, page } = await launch({ headed });
  const results = [];
  try {
    await doLogin(page, ep.USER_WEB_URL, USER1, USER1_PASS, 'user1');

    // 若需要先选/进入某个集群或会话，尝试进入
    try { await clickText(page, new RegExp('jiuwenswarm-cluster')); await settle(page); } catch {}
    try { await clickText(page, /新\s*对\s*话|新\s*会话|new\s*chat/i); await settle(page); } catch {}

    await step(page, '发送「你好」', async () => {
      const r = await sendMessage(page, '你好');
      await shot(page, '你好-reply');
      results.push(['你好', assertOutput('你好', r, /(你好|您好|hi|hello|我是|有什么|帮助)/i)]);
    });


    await step(page, '发送「用 bash 工具执行 ls -la」（沙箱）', async () => {
      const r = await sendMessage(page, '用 bash 工具执行 ls -la，并展示完整的命令输出');
      await shot(page, 'ls-reply');            // 流式结束后的回复原图
      await expandToolBlocks(page);            // 三层逐级点击展开工具详情
      await shot(page, 'ls-tool-activity');    // 展开后的工具调用详情图
      // 新 UI 的工具执行以文本内联展示（Command:/Stdout:），据此确认真实调用了 bash 工具
      const detailVisible = await page.getByText(/Command:\s*ls|Stdout/).first().isVisible().catch(() => false);
      info(`工具执行输出在截图中可见: ${detailVisible}`);
      results.push(['ls', assertOutput('ls', r, /(outputs|work|metadata|Stdout|drwx|total|\.session_id)/i)]);
    });

    await step(page, '发送 write-file 工具写文件（沙箱）', async () => {
      const r = await sendMessage(page, '用 write-file 工具在当前目录写一个文件 hello.txt，内容为 hello world');
      await shot(page, 'write-file-reply');            // 流式结束后的回复原图
      await expandToolBlocks(page);                    // 三层逐级点击展开工具详情
      await shot(page, 'write-file-tool-activity');    // 展开后的工具调用详情图
      results.push(['write-file', assertOutput('write-file', r, /(hello|world|写入|已创建|created|success|完成|文件)/i)]);
    });

    await expandToolBlocks(page);
    info('结果汇总：');
    let pass = 0;
    for (const [n, p] of results) { info(`  ${p?'PASS':'FAIL'}  ${n}`); if (p) pass++; }
    info(`通过 ${pass}/${results.length}`);
    if (pass < results.length) process.exitCode = 1;
  } catch (e) {
    err('user-web 冒烟失败：', e.message);
    await shot(page, 'user-chat-error').catch(()=>{});
    process.exitCode = 1;
  } finally {
    await browser.close();
  }
}

// 仅直接执行时运行（被 import 复用时静默）
const invokedHref = process.argv[1] ? pathToFileURL(process.argv[1]).href : '';
if (import.meta.url === invokedHref) main();
