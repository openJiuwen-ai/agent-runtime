// Step 6: manager-web setup (admin)
//   Organization: create org and add user1
//   Import model workbook from conf/model.xlsx
//   Agent template: create, save draft, publish a version
//   Runtime template: import if needed, publish a version
//   Cluster wizard: admission, Agent bind, runtime bind, then deploy config
//
// 用法: node manager_config.mjs [--headed]
// 依赖: runs/<TS>/.endpoints（先 ./run.sh discover）
import { execFileSync, execSync } from 'node:child_process';
import { pathToFileURL } from 'node:url';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import * as S from './lib/selectors.mjs';
import { launch, loadEndpoints, doLogin, step, clickText, fillField, settle, shot, info, ok, err, dismissModal, clickNav } from './lib/helpers.mjs';

const NS        = process.env.NAMESPACE || 'jiuwenswarmtest';
const MODEL_NAME = 'jiuwenswarm-model';  // conf/model.xlsx 内 template_name
const ADMIN     = process.env.ADMIN_USER || 'admin';
const ADMIN_PASS= process.env.ADMIN_PASS || 'admin';
const USER1     = process.env.USER1_NAME || 'user1';

// 模型导入：模板在 conf/model.xlsx；运行副本写到内存盘（/dev/shm），上传后立即删除，不落盘
const MODEL_XLSX_TEMPLATE = new URL('../conf/model.xlsx', import.meta.url).pathname;
const MODEL_CRED_FILE = process.env.MODEL_CRED_FILE || new URL('../conf/model-api-key', import.meta.url).pathname;

function prepareModelXlsx() {
  const tmpDir = fs.existsSync('/dev/shm') ? '/dev/shm' : os.tmpdir();
  const dst = path.join(tmpDir, `model-${process.pid}-${Date.now()}.xlsx`);
  // MODEL_AUTH 由 run.sh 解码凭据后导出；脱离 run.sh 单独执行时在此自行解码
  const auth = process.env.MODEL_AUTH
    || execSync(`python3 "${new URL('../lib/cred_codec.py', import.meta.url).pathname}" "${MODEL_CRED_FILE}"`, { encoding: 'utf8' }).trim();
  if (!auth) throw new Error('MODEL_AUTH 为空（凭据解码失败），模型导入将被新版预检拦截');
  try {
    // umask 077：副本含明文凭据（api_key 列），从生成起即仅属主可读（/dev/shm 为 1777 世界可写）
    execSync(`umask 077; python3 "${new URL('../lib/update_model_xlsx.py', import.meta.url).pathname}" "${MODEL_XLSX_TEMPLATE}" "${dst}"`, {
      stdio: 'inherit',
      env: { ...process.env, MODEL_AUTH: auth },
    });
  } catch (e) {
    try { fs.rmSync(dst, { force: true }); } catch {}   // 生成失败也不留半成品明文副本
    throw e;
  }
  fs.chmodSync(dst, 0o600);   // 双保险：不依赖子进程 umask 是否生效
  return dst;
}


// 运行时模板导入：agentserver.json（部署工具渲染产物，运行时模板的数据源）
// 路径优先级：.deploy_dir（fetch_deploy 记录）> runs/<TS>/deploy-tool/* > DEPLOY_DIR
function resolveAgentserverJson() {
  const candidates = [];
  // 1. 本次运行目录（deploy 与 config 同一次运行时）
  const runDir = process.env.RUN_DIR || '';
  if (runDir) {
    const deployDirFile = path.join(runDir, '.deploy_dir');
    if (fs.existsSync(deployDirFile)) {
      candidates.push(path.join(fs.readFileSync(deployDirFile, 'utf8').trim(), 'conf', 'agentserver.json'));
    }
    try {
      const toolRoot = path.join(runDir, 'deploy-tool');
      for (const d of fs.readdirSync(toolRoot)) {
        candidates.push(path.join(toolRoot, d, 'conf', 'agentserver.json'));
      }
    } catch {}
  }
  // 2. 历史运行目录（runs/<TS>/deploy-tool/*，目录名时间戳倒序 = 新的优先）
  const runsRoot = runDir ? path.dirname(runDir) : path.resolve('runs');
  if (fs.existsSync(runsRoot)) {
    try {
      const subs = fs.readdirSync(runsRoot, { withFileTypes: true }).filter(d => d.isDirectory())
        .map(d => d.name).sort().reverse();
      for (const sub of subs) {
        try {
          const toolRoot = path.join(runsRoot, sub, 'deploy-tool');
          for (const d of fs.readdirSync(toolRoot)) {
            candidates.push(path.join(toolRoot, d, 'conf', 'agentserver.json'));
          }
        } catch {}
      }
    } catch {}
  }
  // 3. 预置目录
  if (process.env.DEPLOY_DIR) {
    candidates.push(path.join(process.env.DEPLOY_DIR, 'conf', 'agentserver.json'));
  }
  const f = candidates.find(c => fs.existsSync(c));
  if (!f) throw new Error('未找到 agentserver.json（部署工具 conf 目录）');
  return f;
}

// 导入完成后删除内存副本（setFiles 已把文件读入浏览器，删除安全）
function cleanupModelXlsx(file) {
  try { fs.rmSync(file, { force: true }); info('已删除内存副本:', file); } catch {}
}

// 测试资源命名（脚本内部常量，非配置项）
const ORG       = 'jiuwenswarm-org';
const AGENT_TPL = 'jiuwenswarm-agent-tpl';
const AGENT     = 'jiuwenswarm-agent';   // 四步向导"Agent资源"步的绑定名称
const CLUSTER   = 'jiuwenswarm-cluster';
const RUNTIME   = 'default';   // 部署后系统自带的默认运行时模板

const headed = process.argv.includes('--headed');

function clusterCard(page) {
  return page.locator('.cluster-card').filter({ has: page.getByRole('heading', { name: CLUSTER, exact: true }) });
}

const memoryPods = ['pod', '-l', 'app=jiuwenswarm-agent-memory', '-n', NS];

export async function configureMemory(page) {
  const { items } = JSON.parse(execFileSync('kubectl', ['get', ...memoryPods, '-o', 'json'], {
    encoding: 'utf8', timeout: 30000,
  }));
  if (!items.length) {
    info('Skipping Memory configuration because no Memory pods are deployed in', NS);
    return;
  }
  const managed = items.some(pod => pod.spec.containers.some(c => c.name === 'agent-memory'
    && c.env?.some(e => e.name === 'AGENT_RUNTIME_URL' && e.value?.trim())));
  if (!managed) {
    info('Skipping Memory configuration for standalone Memory in', NS);
    return;
  }

  await step(page, 'Memory configuration and readiness', async () => {
    await clickNav(page, S.cluster.nav);
    const card = clusterCard(page);
    const identity = await card.locator('.cluster-card__identity p').innerText({ timeout: 10000 });
    if (!identity.trim().endsWith(' · ' + NS)) {
      throw new Error(`Cluster ${CLUSTER} does not match the Memory namespace ${NS}`);
    }
    await card.getByRole('button', { name: S.cluster.workspace }).click({ timeout: 10000 });
    const id = encodeURIComponent((await page.locator('.cluster-workspace-header__id').innerText({ timeout: 10000 })).trim());
    const base = '/v1/' + id + '/memory-service';
    const panel = page.locator('.cluster-detail-page--memoryService');
    const refresh = panel.getByRole('button', { name: S.memory.refreshBtn });
    const applied = panel.getByText(S.memory.allApplied);

    // Ignore polls and post-publish reloads already in flight when the action starts.
    async function clickAndRead(button, timeout, action = 'refresh') {
      const read = action === 'refresh';
      const path = base + (read ? '/config' : '/profiles/cluster/' + id);
      const sent = new Set();
      const track = request => sent.add(request);
      page.on('request', track);
      try {
        const [response] = await Promise.all([
          page.waitForResponse(r => sent.has(r.request()) && new URL(r.url()).pathname.endsWith(path)
            && r.request().method() === (read ? 'GET' : 'PUT')
            && (read || r.request().postDataJSON().dry_run === (action === 'preview')), { timeout }),
          button.click({ timeout }),
        ]);
        const body = await response.json().catch(() => null);
        if (!response.ok() || body?.code !== 200 || !body.data) {
          const reason = typeof body?.detail === 'string' ? body.detail : body?.detail?.code ?? body?.code ?? 'invalid response';
          throw new Error(`Memory ${action} failed (HTTP ${response.status()}, ${reason})`);
        }
        return body.data;
      } finally {
        page.off('request', track);
      }
    }

    let deadline = Date.now() + 30000;
    const remaining = () => Math.max(1, deadline - Date.now());
    const nav = page.locator('.cluster-workspace-nav').getByRole('button', { name: S.memory.nav });
    let state = await clickAndRead(nav, remaining());
    while (!state.publish_allowed) {
      if (remaining() <= 2000) throw new Error(`Memory publishing blocked: ${state.schema_reason || state.status}`);
      await page.waitForTimeout(2000);
      state = await clickAndRead(refresh, remaining());
    }

    if (state.status === 'unconfigured') {
      deadline = Date.now() + 30000;
      // The editor stays in native mode if the initial read had no schema.
      const form = panel.getByRole('button', { name: S.memory.form });
      if (await form.getAttribute('aria-pressed', { timeout: remaining() }) === 'false') {
        await form.click({ timeout: remaining() });
      }
      const model = panel.locator(S.memory.llmSelect);
      await model.selectOption({ label: MODEL_NAME }, { timeout: remaining() });
      const preview = panel.getByRole('button', { name: S.memory.previewBtn });
      const change = await clickAndRead(preview, remaining(), 'preview');
      if (change.release_revision !== state.release_revision) throw new Error('Memory release changed before preview');
      const confirm = page.locator('.modal-panel .modal-footer').getByRole('button', { name: S.memory.confirmPublishBtn });
      state = await clickAndRead(confirm, 30000, 'publish');
      info('Saved Memory draft');
      await deployClusterConfig(page);
      state = await clickAndRead(refresh, 30000);
      if (!(state.release_revision > change.release_revision)) throw new Error('Memory deploy did not create a new revision');
      info('Created Memory release', state.release_revision);
    } else {
      info('Using existing Memory release', state.release_revision, state.status);
    }

    const revision = state.release_revision;
    deadline = Date.now() + 60000;
    while (state.status !== 'succeeded' || !state.publish_allowed) {
      if (state.status === 'partial_failed' || remaining() <= 2000) {
        throw new Error(`Memory release ${revision} not applied (${state.schema_reason || state.status})`);
      }
      await page.waitForTimeout(2000);
      state = await clickAndRead(refresh, remaining());
      if (state.release_revision !== revision) throw new Error(`Memory release changed while waiting for ${revision}`);
    }
    await applied.waitFor({ state: 'visible', timeout: 5000 });
    execFileSync('kubectl', ['wait', '--for=condition=Ready', ...memoryPods, '--timeout=60s'], {
      stdio: 'inherit', timeout: 65000,
    });
    await shot(page, 'memory-config-published');
  });
}

const PUBLISH_TIMEOUT_MS = Number(process.env.PUBLISH_TIMEOUT_MS || 30000);
const DEPLOY_TIMEOUT_MS = Number(process.env.DEPLOY_TIMEOUT_MS || 180000);

function sleep(ms) {
  return new Promise(resolve => setTimeout(resolve, ms));
}

function blankVersion(value) {
  return !value || S.version.none.test(String(value).trim());
}

async function headerHasPublishedVersion(page) {
  const header = page.locator('.cluster-workspace-header').first();
  if (!(await header.isVisible({ timeout: 5000 }).catch(() => false))) return false;
  const tag = header.locator('.cluster-workspace-header__title-group .tag').first();
  if (!(await tag.isVisible({ timeout: 2000 }).catch(() => false))) return false;
  return /^\d+\.\d+\.\d+$/.test((await tag.innerText()).trim());
}

async function openTemplateDetail(page, { name, exact }) {
  const matcher = name instanceof RegExp ? name : (exact ? name : new RegExp(name));
  const row = page.locator('tr').filter({ hasText: matcher }).first();
  if (await row.isVisible({ timeout: 3000 }).catch(() => false)) {
    await row.locator('button.agent-name-link, button').first().click({ timeout: 10000 });
    return;
  }
  const opener = exact && typeof name === 'string'
    ? page.getByRole('button', { name, exact: true }).first()
    : page.getByRole('button', { name: matcher }).first();
  await opener.click({ timeout: 10000 });
}

/** Save a draft if needed, then publish the first template version. */
export async function ensureTemplatePublished(page, { nav, name, exact = true }) {
  await clickNav(page, nav);
  await settle(page, 1500);
  await openTemplateDetail(page, { name, exact });
  await settle(page, 2000);
  await page.locator('.cluster-workspace-header').first().waitFor({ state: 'visible', timeout: 15000 });

  const publishBtn = page.getByRole('button', { name: S.version.publishBtn }).first();
  await publishBtn.waitFor({ state: 'visible', timeout: 10000 });
  if (await publishBtn.isDisabled()) {
    if (await headerHasPublishedVersion(page)) {
      info(`Template ${name} already has a published version`);
      return;
    }
    await page.getByRole('button', { name: S.version.saveBtn }).last().click({ timeout: 10000 });
    const saveDeadline = Date.now() + PUBLISH_TIMEOUT_MS;
    while (Date.now() < saveDeadline && await publishBtn.isDisabled()) {
      await sleep(300);
    }
    if (await publishBtn.isDisabled()) {
      throw new Error(`Template ${name} still cannot be published after saving a draft`);
    }
  }

  await publishBtn.click({ timeout: 10000 });
  const dialog = page.locator('.modal-panel').filter({ has: page.getByRole('button', { name: S.version.confirmPublish }) }).last();
  await dialog.getByRole('button', { name: S.version.confirmPublish }).click({ timeout: 10000 });
  const deadline = Date.now() + PUBLISH_TIMEOUT_MS;
  while (Date.now() < deadline) {
    if (await publishBtn.isDisabled() && await headerHasPublishedVersion(page)) {
      info(`Published template ${name}`);
      return;
    }
    await sleep(500);
  }
  throw new Error(`Template ${name} publish did not finish`);
}

function statusValue(dialogText, labels) {
  for (const label of labels) {
    const match = dialogText.match(new RegExp(label + '\\s*([^\\n]+)'));
    if (match) return match[1].trim();
  }
  return '';
}

/** Deploy the current cluster draft, or an already published version that is not effective. */
export async function deployClusterConfig(page) {
  const lastStep = page.locator('button.wizard-step', { hasText: S.cluster.lastStep }).first();
  if (await lastStep.isVisible({ timeout: 5000 }).catch(() => false)) {
    await lastStep.click({ timeout: 8000 });
    await settle(page, 2000);
  }
  const openBtn = page.getByRole('button', { name: S.version.deployBtn }).last();
  await openBtn.waitFor({ state: 'visible', timeout: 15000 });
  const enableDeadline = Date.now() + 15000;
  while (Date.now() < enableDeadline && await openBtn.isDisabled()) {
    await sleep(300);
  }
  await openBtn.click({ timeout: 10000 });
  const dialog = page.locator('.modal-panel').filter({ has: page.getByRole('tab', { name: S.version.createAndDeploy }) }).last();
  await dialog.waitFor({ state: 'visible', timeout: 15000 });
  const text = await dialog.innerText();
  const effective = statusValue(text, ['当前生效', 'Effective']);
  const draft = statusValue(text, ['草稿', 'Draft']);
  const latest = statusValue(text, ['最新发布', 'Latest']);
  const hasDraft = S.version.unpublished.test(draft);
  const hasEffective = !blankVersion(effective);
  const hasLatest = !blankVersion(latest);

  if (hasEffective && !hasDraft) {
    info(`Cluster config ${effective} is already effective`);
    await dialog.getByRole('button', { name: S.version.cancel }).click({ timeout: 8000 });
    await dialog.waitFor({ state: 'hidden', timeout: 8000 }).catch(() => {});
    return { skipped: true, version: effective };
  }

  if (hasDraft) {
    await dialog.getByRole('tab', { name: S.version.createAndDeploy }).click({ timeout: 8000 });
  } else if (hasLatest) {
    await dialog.getByRole('tab', { name: S.version.deployExisting }).click({ timeout: 8000 });
    const selected = dialog.locator('[role="option"][aria-selected="true"]').first();
    if (!(await selected.isVisible({ timeout: 3000 }).catch(() => false))) {
      await dialog.getByRole('option').first().click({ timeout: 8000 });
    }
  } else {
    throw new Error('Cluster has neither a draft nor a published version to deploy');
  }

  const deployResponse = page.waitForResponse(response => {
    const url = new URL(response.url());
    return response.request().method() === 'POST'
      && /\/config\/versions\/[^/]+\/deploy$/.test(url.pathname);
  }, { timeout: DEPLOY_TIMEOUT_MS });
  await dialog.getByRole('button', { name: S.version.deployBtn }).click({ timeout: 8000 });
  await page.getByRole('button', { name: S.version.confirmDeploy }).click({ timeout: 8000 });
  const response = await deployResponse;
  if (!response.ok()) {
    throw new Error(`Cluster config deploy failed (HTTP ${response.status()})`);
  }
  await dialog.waitFor({ state: 'hidden', timeout: 15000 }).catch(() => {});
  info('Cluster config deploy request finished');
  return { skipped: false };
}

function podReady(pod) {
  if (pod.metadata?.deletionTimestamp) return false;
  return (pod.status?.conditions || []).some(cond => cond.type === 'Ready' && cond.status === 'True');
}

/** Wait until Gateway, Runtime and at least one AgentServer pod are Ready after deploy. */
export async function waitForClusterRuntimeReady() {
  const deadline = Date.now() + DEPLOY_TIMEOUT_MS;
  const labels = [
    'app=jiuwenswarm-gateway',
    'app=jiuwenswarm-agent-runtime',
    'jiuwenswarm-component=agentserver',
  ];
  while (Date.now() < deadline) {
    let ready = true;
    for (const label of labels) {
      const payload = JSON.parse(execFileSync('kubectl', ['get', 'pod', '-l', label, '-n', NS, '-o', 'json'], {
        encoding: 'utf8', timeout: 30000,
      }));
      const items = payload.items || [];
      if (!items.length || !items.every(podReady)) {
        ready = false;
        break;
      }
    }
    if (ready) {
      info('Gateway, Runtime and AgentServer pods are Ready after config deploy');
      return;
    }
    await sleep(3000);
  }
  throw new Error('Timed out waiting for Gateway, Runtime and AgentServer pods after config deploy');
}

async function main() {
  const ep = loadEndpoints();
  if (!ep.MANAGER_WEB_URL) throw new Error('MANAGER_WEB_URL 未找到，请先 ./run.sh discover');
  const { browser, page } = await launch({ headed });
  try {
    await doLogin(page, ep.MANAGER_WEB_URL, ADMIN, ADMIN_PASS, 'admin');

    await step(page, '组织管理：新建组织并加入 user1', async () => {
      await clickNav(page, S.org.nav);
      await settle(page);       // 幂等：组织已存在则直接编辑加成员，避免重复创建
      const existing = page.locator('tr', { hasText: ORG }).first();
      const orgExists = await existing.isVisible({ timeout: 3000 }).catch(() => false);
      if (!orgExists) {
        await clickText(page, S.org.newBtn);
        await settle(page);         await fillField(page, S.org.nameField, ORG);
                await clickText(page, S.org.saveBtn);
        await settle(page, 3000); await shot(page, 'org-created');
        await dismissModal(page);
        // 创建后停留在编辑页（含成员 tab）；若不在，回列表从"编辑"进
        const memberTab = page.locator('button', { hasText: /^成员/ }).first();
        if (!(await memberTab.isVisible({ timeout: 2000 }).catch(() => false))) {
          await clickNav(page, S.org.nav);
          await settle(page);
          await page.locator('tr', { hasText: ORG }).first().locator('button', { hasText: /编辑/ }).first().click({ timeout: 8000 });
          await settle(page, 2000);
        }
      } else {
        info(`组织 ${ORG} 已存在，直接编辑加成员`);
        await existing.locator('button', { hasText: /编辑/ }).first().click({ timeout: 8000 });
        await settle(page, 2000);
      }
      // 成员 tab → + 添加成员 → 勾选 user1 → 确认
      await page.locator('button', { hasText: /^成员/ }).first().click({ timeout: 8000 });
      await settle(page, 1000);       const already = await page.locator('tr', { hasText: USER1 }).first().isVisible({ timeout: 2000 }).catch(() => false);
      if (already) {
        info('user1 已是组织成员，跳过添加');
      } else {
        await page.locator('button', { hasText: /添加成员/ }).first().click({ timeout: 8000 });
        await settle(page, 1500);
        await page.locator('label, [class*="choice"], [class*="option"], li, tr', { hasText: /User One|user1/ }).first().click({ timeout: 8000 });
        await settle(page, 800);
        await page.locator('button', { hasText: /^确认$/ }).first().click({ timeout: 8000 });
        await settle(page, 2000);
        info('user1 已加入组织');
      }
      await shot(page, 'org-member-added');
    });

    await step(page, '导入模型', async () => {
      await dismissModal(page);
      await clickNav(page, S.model.nav);
      await settle(page);
      const MODEL_XLSX = prepareModelXlsx();
      try {
        info('模型导入文件:', MODEL_XLSX);
        // 上传支持两条路径：filechooser 事件优先，隐藏 file input 兜底
        const fcPromise = page.waitForEvent('filechooser', { timeout: 8000 }).catch(() => null);
        await clickText(page, S.model.importBtn).catch(e => {
          throw new Error(`导入按钮点击失败（导入未开始）：${e.message}`);
        });
        await page.waitForTimeout(1500);   // 等待导入弹窗渲染
        const fc = await fcPromise;
        if (fc) {
          await fc.setFiles(MODEL_XLSX);
          info('通过 filechooser 上传文件');
        } else {
          await page.locator(S.model.fileInput).first().setInputFiles(MODEL_XLSX);
          info('通过 setInputFiles 上传文件');
        }
        // 副本含访问配置且 UI 在点"确认导入"时才读取文件内容；删除放 finally，成功路径仍在确认之后
        await settle(page, 1500);
        await clickText(page, S.model.confirmImport).catch(e => {
          throw new Error(`导入确认按钮未命中（导入未完成）：${e.message}`);
        });
        await settle(page, 2500);
        // 验证导入成功：列表出现 jiuwenswarm-model（断言类失败，不吞）
        const modelRow = page.locator('tr, [class*="row"]', { hasText: MODEL_NAME }).first();
        if (!(await modelRow.isVisible({ timeout: 8000 }).catch(() => false))) {
          throw new Error(`导入后列表未出现模型 ${MODEL_NAME}（导入失败）`);
        }
        await shot(page, 'model-imported');
      } finally {
        // 副本含明文凭据，任何异常路径（上传/确认/断言失败）都必须删除，不留 /dev/shm
        cleanupModelXlsx(MODEL_XLSX);
      }
    });

    await step(page, 'Agent模板：新建并关联模型', async () => {
      await dismissModal(page);
      await clickNav(page, S.agentTemplate.nav);
      await settle(page);
      const existingTpl = page.getByRole('button', { name: AGENT_TPL, exact: true }).first();
      if (await existingTpl.isVisible({ timeout: 3000 }).catch(() => false)) {
        info(`Agent模板 ${AGENT_TPL} 已存在，跳过新建`);
      } else {
        await clickText(page, S.agentTemplate.newBtn);
      await settle(page, 1500);       // 填模板名称（label"模板名称*"）
      await fillField(page, /模板名称/, AGENT_TPL);   // 字段缺失即抛，禁止空名保存
      // 默认模型多选下拉：button[aria-label="默认模型"] → popover → 勾选模型
      // popover 为 manual 类型：需再次点击 toggle 关闭，否则浮层会拦截保存按钮的点击
      // 选项列表在 popover 打开后异步拉取，就绪时间受服务端影响，需轮询等待
      const modelToggle = page.locator('button[aria-label="默认模型"]').first();
      // :visible 限定——页面有多个下拉控件的 popover，隐藏的那个也可能含同文本选项
      const modelOption = page.locator('label.dropdown-menu-option:visible', { hasText: MODEL_NAME }).first();
      await modelToggle.click({ timeout: 8000 });
      let picked = false;
      // 轮询最多 60s，等模型列表异步加载完成
      for (let i = 0; i < 30 && !picked; i++) {
        if (await modelOption.isVisible({ timeout: 2000 }).catch(() => false)) {
          await modelOption.click({ timeout: 8000 });
          picked = true;
        } else {
          await page.waitForTimeout(2000);
        }
      }
      // 无论选项勾选成败，都必须关闭 popover（浮层会拦截后续点击）
      await modelToggle.click({ timeout: 8000 }).catch(() => {});
      await settle(page, 500);
      if (!picked) throw new Error(`等待 60s 仍未在下拉中找到选项 ${MODEL_NAME}（模板将无法对话，后续步骤全部失效）`);
      await page.locator('button', { hasText: /^保存$/ }).first().click({ timeout: 8000 });
      await settle(page, 2500);
      // 验证创建成功：列表出现模板（断言类失败，不吞）
      await clickNav(page, S.agentTemplate.nav);
      await settle(page, 1500);
      const tplRow = page.locator('tr, [class*="row"]', { hasText: AGENT_TPL }).first();
      if (!(await tplRow.isVisible({ timeout: 8000 }).catch(() => false))) {
        throw new Error(`保存后列表未出现模板 ${AGENT_TPL}（Agent模板创建失败）`);
      }
      await shot(page, 'agenttpl-created');
      }
      await ensureTemplatePublished(page, { nav: S.agentTemplate.nav, name: AGENT_TPL, exact: true });
      await shot(page, 'agenttpl-published');
    });

    await step(page, '导入运行时模板', async () => {
      await dismissModal(page);
      await clickNav(page, /运行时模板|Runtime Templates/);
      const jsonPath = resolveAgentserverJson();
      info('运行时模板导入文件:', jsonPath);
      // 幂等：新版部署自带同名模板（agentserver.json 的 template_name=default），已存在则跳过，避免每日重跑堆积重名模板
      const rtRow = () => page.locator('tr, [class*="row"]', { hasText: RUNTIME }).first();
      if (await rtRow().isVisible({ timeout: 4000 }).catch(() => false)) {
        info(`运行时模板 ${RUNTIME} 已存在，跳过导入`);
        await shot(page, 'runtime-imported');
      } else {
      // 点导入 → file input 设文件 → 确认（新版 UI 上传即导入、无确认弹窗；旧版需点确认——按钮可能不存在，忽略）
      const fcPromise = page.waitForEvent('filechooser', { timeout: 6000 }).catch(() => null);
      await clickText(page, /^导入$/).catch(e => {
        throw new Error(`运行时模板导入按钮未命中（导入未开始）：${e.message}`);
      });
      await page.waitForTimeout(800);
      const fc = await fcPromise;
      if (fc) {
        await fc.setFiles(jsonPath);
        info('通过 filechooser 上传');
      } else {
        await page.locator('input[type="file"]').first().setInputFiles(jsonPath).catch(e => {
          throw new Error(`运行时模板文件上传失败：${e.message}`);
        });
      }
      await settle(page, 1200);
      await clickText(page, /确\s*认|确认导入|确\s*定/).catch(() => info('无确认弹窗（新版 UI 上传即导入）'));
      // 断言导入结果：列表出现同名模板（对"上传即导入"与"确认后导入"两种 UI 均成立）
      if (!(await rtRow().isVisible({ timeout: 20000 }).catch(() => false))) {
        throw new Error(`导入后列表未出现运行时模板 ${RUNTIME}（导入失败）`);
      }
      await settle(page, 1500); await shot(page, 'runtime-imported');
      }
      await ensureTemplatePublished(page, { nav: /运行时模板|Runtime Templates/, name: new RegExp(RUNTIME), exact: false });
      await shot(page, 'runtime-published');
    });

    await step(page, '新建集群（接入服务→准入→Agent资源→运行资源→下发配置）', async () => {
      await dismissModal(page);
      await clickNav(page, S.cluster.nav);
      await settle(page, 2000);
      // 等集群卡片渲染完成（列表异步加载，防止 clusterExists 误判为不存在）
      await page.locator('.cluster-card').first().waitFor({ state: 'visible', timeout: 10000 }).catch(() => {});
      // 幂等：集群已存在则进向导补配置；否则新建（集群列表是 article.cluster-card 卡片，不是表格行）
      const existingCluster = clusterCard(page);
      const clusterExists = await existingCluster.isVisible({ timeout: 3000 }).catch(() => false);

      const enterWizard = async () => {
        await existingCluster.getByRole('button', { name: S.cluster.workspace }).click({ timeout: 8000 });
        await settle(page, 3000);
        const wizBtn = page.locator('button:visible', { hasText: /继续配置向导|Continue guided setup/ }).first();
        await wizBtn.click({ timeout: 8000 });
        await settle(page, 3000);
        return true;
      };

      if (!clusterExists) {
        await clickText(page, S.cluster.createBtn);
        await settle(page, 2000);         // 第1步·接入服务：点"连接已有服务"卡片
        await page.locator('button.cluster-entry-method').first().click();
        await settle(page, 2000);         // 集群名（placeholder: 例如：测试集群）
        await page.locator('input[placeholder="例如：测试集群"]').fill(CLUSTER);   // 填充失败即抛，禁止空名集群
        await page.locator('#cluster-create-namespace').fill(NS, { timeout: 8000 });
        try { await page.getByText(/重置为标准地址/).first().click(); await page.waitForTimeout(500); }
        catch (e) { info(`重置地址快捷按钮未命中：${e.message}`); }
                await clickText(page, /保存并检查连接/).catch(e => {
          throw new Error(`保存并检查连接按钮未命中（集群未创建）：${e.message}`);
        });
        await settle(page, 1500);
        // 保存成功后向导可能已自动进入下一步；跳回接入服务拍锁定态（连接信息=成功证据）
        const step1Btn = page.locator('button.wizard-step', { hasText: /接入服务/ }).first();
        if (await step1Btn.isVisible({ timeout: 2000 }).catch(() => false)) {
          await step1Btn.click({ timeout: 8000 });
          await settle(page, 1500);
        }
        await shot(page, 'cluster-step1-service-connected');
      } else {
        await enterWizard();
        info(`集群 ${CLUSTER} 已存在，继续配置并在最后一步下发`);
      }

      // 判断是否已在向导内（不在则从工作台进入）
      const inWizard = await page.locator('button.wizard-step').first().isVisible({ timeout: 3000 }).catch(() => false);
      if (!inWizard) {
        await enterWizard();
        await settle(page, 3000);
      }

      // 向导侧边栏跳步；用 is-complete 判断步骤是否已保存
      const gotoStep = async (name) => {
        await page.locator('button.wizard-step', { hasText: name }).first().click({ timeout: 8000 });
        await settle(page, 2000);
      };
      // 当前步骤的"保存并…"按钮（文案随版本变化：保存并继续/保存并配置运行资源/保存并配置 Agent资源/保存并验证）
      const saveAndAdvance = async () => {
        await page.locator('button:visible', { hasText: /^保存并(?!检查连接)/ }).first().click({ timeout: 15000 });
        await settle(page, 3000);
      };

      const stepDone = async (name) => {
        const cls = await page.locator('button.wizard-step', { hasText: name }).first().getAttribute('class').catch(() => '');
        return (cls || '').includes('is-complete');
      };

      // ===== step2 集群准入：加组织 + user1 兜底 =====
      const WIZ_SEC = 'section[aria-label="集群准入配置"]';
      if (!(await stepDone(/集群准入/))) {
        await gotoStep(/集群准入/);
        await page.locator('button', { hasText: /选择用户或组织/ }).first().click({ timeout: 8000 });
        await settle(page, 1500);
        await page.locator(`${WIZ_SEC} button[role="tab"]`, { hasText: /^组织$/ }).first().click({ timeout: 8000 });
        await settle(page, 1000);
        await page.locator(`${WIZ_SEC} label.wizard-identity__choice`, { hasText: ORG }).first().click({ timeout: 8000 });
        await settle(page, 500);
        await page.locator(`${WIZ_SEC} button`, { hasText: /添加到准入列表/ }).first().click({ timeout: 8000 });
        await settle(page, 1500);
        info('组织已加入准入');
        await shot(page, 'cluster-step2-admission-added');
        await saveAndAdvance();   // 准入未保存会导致组织无法使用集群，失败即抛
      } else {
        info('step2 集群准入已完成，跳过');
      }
      
      // ===== Agent资源：radio 选 Agent模板 → 填 Agent名称 → 保存 =====
      if (!(await stepDone(/Agent资源/))) {
        await gotoStep(/Agent资源/);
        await page.locator('.wizard-resource-template label', { hasText: AGENT_TPL }).first().click({ timeout: 8000 });
        await settle(page, 500);
        const agentName = page.locator('label', { hasText: /Agent\s*名称/ }).first().locator('input');
        await agentName.fill(AGENT);
        await shot(page, 'cluster-step3-agent-filled');   // 本步配置成功后的图
        await saveAndAdvance();   // Agent 未绑定会导致对话 404，失败即抛
        info('Agent资源已保存');
      } else {
        info('Agent资源已完成，跳过');
      }

      // ===== 运行资源：radio 选运行时模板 → 填绑定名称 → 保存 =====
      if (!(await stepDone(/运行资源/))) {
        await gotoStep(/运行资源/);
        await page.locator('.wizard-resource-template label', { hasText: RUNTIME }).first().click({ timeout: 8000 });
        await settle(page, 500);
        const bindName = page.locator('label', { hasText: /绑定名称/ }).first().locator('input');
        if (await bindName.isVisible({ timeout: 3000 }).catch(() => false)) {
          const cur = await bindName.inputValue().catch(() => '');
          if (!cur) await bindName.fill('default');
        }
        await shot(page, 'cluster-step4-runtime-filled');  // 本步配置成功后的图
        await saveAndAdvance();   // 运行资源未绑定会导致对话无模型可用，失败即抛
        info('运行资源已保存');
      } else {
        info('运行资源已完成，跳过');
      }

      await gotoStep(S.cluster.lastStep);
      await shot(page, 'cluster-step5-before-deploy');
      await deployClusterConfig(page);
      await waitForClusterRuntimeReady();
      await shot(page, 'cluster-step5-config-deployed');
    });

    await configureMemory(page);
    ok('manager-web 配置全部完成');
  } catch (e) {
    err('manager-web 配置失败：', e.message);
    await shot(page, 'manager-config-error').catch(()=>{});
    process.exitCode = 1;
  } finally {
    await browser.close();
  }
}

// 仅直接执行时运行（被 import 复用时静默）
const invokedHref = process.argv[1] ? pathToFileURL(process.argv[1]).href : '';
if (import.meta.url === invokedHref) main();
