import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, before, test } from 'node:test';
import { chromium } from 'playwright';

const dir = mkdtempSync(join(tmpdir(), 'daily-config-deploy-'));
process.env.SHOT_DIR = dir;
process.env.NAMESPACE = 'daily';
process.env.PATH = dir + ':' + process.env.PATH;
process.env.PUBLISH_TIMEOUT_MS = '8000';
process.env.DEPLOY_TIMEOUT_MS = '8000';
const {
  ensureTemplatePublished,
  deployClusterConfig,
  waitForClusterRuntimeReady,
} = await import('../manager_config.mjs');

writeFileSync(join(dir, 'kubectl'), `#!/bin/sh
echo "$*" >> "$SHOT_DIR/calls"
args="$*"
case "$args" in
  *app=jiuwenswarm-gateway*) cat "$SHOT_DIR/pods-gateway"; exit "\${GET_RC:-0}" ;;
  *app=jiuwenswarm-agent-runtime*) cat "$SHOT_DIR/pods-runtime"; exit "\${GET_RC:-0}" ;;
  *jiuwenswarm-component=agentserver*) cat "$SHOT_DIR/pods-agentserver"; exit "\${GET_RC:-0}" ;;
  *) echo "unexpected kubectl $args" >&2; exit 2 ;;
esac
`, { mode: 0o700 });

let browser;
before(async () => {
  browser = await chromium.launch(existsSync(chromium.executablePath()) ? {} : { channel: 'chrome' });
});
after(async () => {
  await browser?.close();
  rmSync(dir, { recursive: true, force: true });
});

const readyPod = { metadata: {}, status: { conditions: [{ type: 'Ready', status: 'True' }] } };
function writePods({ gateway = true, runtime = true, agentserver = true } = {}) {
  const payload = ready => JSON.stringify({ items: ready ? [readyPod] : [] });
  writeFileSync(join(dir, 'pods-gateway'), payload(gateway));
  writeFileSync(join(dir, 'pods-runtime'), payload(runtime));
  writeFileSync(join(dir, 'pods-agentserver'), payload(agentserver));
  writeFileSync(join(dir, 'calls'), '');
}

function templatePage({ published = false, en = false } = {}) {
  const nav = en ? 'Agent Templates' : 'Agent模板';
  const save = en ? 'Save' : '保存';
  const publish = en ? 'Publish version' : '发布版本';
  const confirm = en ? 'Confirm publish' : '确认发布';
  const draft = en ? 'Draft' : '草稿';
  return `<!doctype html><meta charset="utf-8"><body>
    <span class="nav-item__label">${nav}</span>
    <table><tbody id="list" hidden>
      <tr><td><button class="agent-name-link">jiuwenswarm-agent-tpl</button></td></tr>
    </tbody></table>
    <header class="cluster-workspace-header" hidden>
      <div class="cluster-workspace-header__title-group">
        <h1>jiuwenswarm-agent-tpl</h1>
        <span class="tag shrink-0" id="version-tag" ${published ? '' : 'hidden'}>${published ? '1.0.0' : draft}</span>
      </div>
      <button id="publish" ${published ? 'disabled' : 'disabled'}>${publish}</button>
      <button id="save">${save}</button>
    </header>
    <div class="modal-panel" id="publish-dialog" hidden>
      <button id="confirm-publish">${confirm}</button>
    </div>
    <script>
      const list = document.getElementById('list');
      const header = document.querySelector('.cluster-workspace-header');
      const tag = document.getElementById('version-tag');
      const publishBtn = document.getElementById('publish');
      const saveBtn = document.getElementById('save');
      const dialog = document.getElementById('publish-dialog');
      window.saved = 0;
      window.published = ${published ? 'true' : 'false'};
      document.querySelector('.nav-item__label').onclick = () => { list.hidden = false; header.hidden = true; };
      document.querySelector('.agent-name-link').onclick = () => { list.hidden = true; header.hidden = false; };
      saveBtn.onclick = () => {
        window.saved += 1;
        tag.hidden = false;
        tag.textContent = ${JSON.stringify(draft)};
        publishBtn.disabled = false;
      };
      publishBtn.onclick = () => { dialog.hidden = false; };
      document.getElementById('confirm-publish').onclick = () => {
        window.published = true;
        dialog.hidden = true;
        tag.hidden = false;
        tag.textContent = '1.0.0';
        publishBtn.disabled = true;
      };
    </script>
  </body>`;
}

function deployPage({ effective = '—', latest = '—', draft = '未发布', en = false } = {}) {
  const last = en ? 'Check and deploy config' : '检查和下发配置';
  const deploy = en ? 'Deploy config' : '下发配置';
  const create = en ? 'Create a version and deploy' : '新建版本并下发';
  const existing = en ? 'Deploy an existing version' : '下发已有版本';
  const confirm = en ? 'Confirm deploy' : '确认下发';
  const cancel = en ? 'Cancel' : '取消';
  const labels = en
    ? { effective: 'Effective', latest: 'Latest', draft: 'Draft' }
    : { effective: '当前生效', latest: '最新发布', draft: '草稿' };
  return `<!doctype html><meta charset="utf-8"><body>
    <button class="wizard-step" type="button">${last}</button>
    <button id="open-deploy" type="button">${deploy}</button>
    <div class="modal-panel" id="deploy-dialog" hidden>
      <div>${labels.effective}</div><strong>${effective}</strong>
      <div>${labels.latest}</div><strong>${latest}</strong>
      <div>${labels.draft}</div><strong>${draft}</strong>
      <div role="tablist">
        <button role="tab" type="button" id="tab-existing">${existing}</button>
        <button role="tab" type="button" id="tab-new">${create}</button>
      </div>
      <div role="listbox">
        <button role="option" type="button" aria-selected="true">1.0.0</button>
      </div>
      <button type="button" id="cancel">${cancel}</button>
      <button type="button" id="dialog-deploy">${deploy}</button>
    </div>
    <div class="modal-panel" id="confirm-dialog" hidden>
      <button type="button" id="confirm-deploy">${confirm}</button>
    </div>
    <script>
      const dialog = document.getElementById('deploy-dialog');
      const confirmDialog = document.getElementById('confirm-dialog');
      window.mode = '';
      window.cancelled = false;
      window.deployed = false;
      document.getElementById('open-deploy').onclick = () => { dialog.hidden = false; };
      document.getElementById('tab-new').onclick = () => { window.mode = 'new'; };
      document.getElementById('tab-existing').onclick = () => { window.mode = 'existing'; };
      document.getElementById('cancel').onclick = () => { window.cancelled = true; dialog.hidden = true; };
      document.getElementById('dialog-deploy').onclick = () => { confirmDialog.hidden = false; };
      document.getElementById('confirm-deploy').onclick = async () => {
        confirmDialog.hidden = true;
        const version = window.mode === 'existing' ? '1.0.0' : '1.0.0';
        const response = await fetch('/api/v1/instances/cluster-1/config/versions/' + version + '/deploy', { method: 'POST' });
        if (!response.ok) throw new Error('deploy failed');
        window.deployed = true;
        dialog.hidden = true;
      };
    </script>
  </body>`;
}

async function openHtml(t, html) {
  const page = await browser.newPage();
  t.after(() => page.close());
  await page.route('**/*', async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/' || path === '') {
      return route.fulfill({ contentType: 'text/html', body: html });
    }
    if (request.method() === 'POST' && /\/config\/versions\/[^/]+\/deploy$/.test(path)) {
      return route.fulfill({ json: { code: 200, data: { version: '1.0.0' } } });
    }
    return route.abort();
  });
  await page.goto('http://daily.test/');
  return page;
}

test('unpublished Agent template is saved as a draft and then published', async t => {
  const page = await openHtml(t, templatePage());
  await ensureTemplatePublished(page, { nav: /Agent\s*模板/, name: 'jiuwenswarm-agent-tpl', exact: true });
  assert.equal(await page.evaluate(() => window.saved), 1);
  assert.equal(await page.evaluate(() => window.published), true);
  assert.equal(await page.locator('.tag').innerText(), '1.0.0');
});

test('already published template skips save and publish', async t => {
  const page = await openHtml(t, templatePage({ published: true, en: true }));
  await ensureTemplatePublished(page, { nav: /Agent Templates/, name: 'jiuwenswarm-agent-tpl', exact: true });
  assert.equal(await page.evaluate(() => window.saved), 0);
  assert.equal(await page.evaluate(() => window.published), true);
});

test('a cluster draft is published as a new version and deployed', async t => {
  const page = await openHtml(t, deployPage({ effective: '—', latest: '—', draft: '未发布' }));
  const result = await deployClusterConfig(page);
  assert.equal(result.skipped, false);
  assert.equal(await page.evaluate(() => window.mode), 'new');
  assert.equal(await page.evaluate(() => window.deployed), true);
});

test('an already effective cluster version is left unchanged', async t => {
  const page = await openHtml(t, deployPage({ effective: '1.0.0', latest: '1.0.0', draft: '—', en: true }));
  const result = await deployClusterConfig(page);
  assert.equal(result.skipped, true);
  assert.equal(result.version, '1.0.0');
  assert.equal(await page.evaluate(() => window.cancelled), true);
  assert.equal(await page.evaluate(() => window.deployed), false);
});

test('a published cluster version that is not effective is deployed', async t => {
  const page = await openHtml(t, deployPage({ effective: '—', latest: '1.0.0', draft: '—' }));
  const result = await deployClusterConfig(page);
  assert.equal(result.skipped, false);
  assert.equal(await page.evaluate(() => window.mode), 'existing');
  assert.equal(await page.evaluate(() => window.deployed), true);
});

test('cluster deploy waits until Gateway, Runtime and AgentServer pods are Ready', async () => {
  writePods();
  await waitForClusterRuntimeReady();
  const calls = readFileSync(join(dir, 'calls'), 'utf8');
  assert.match(calls, /app=jiuwenswarm-gateway/);
  assert.match(calls, /app=jiuwenswarm-agent-runtime/);
  assert.match(calls, /jiuwenswarm-component=agentserver/);
});

test('missing AgentServer pods keep the daily config step waiting until timeout', async () => {
  writePods({ agentserver: false });
  const started = Date.now();
  await assert.rejects(waitForClusterRuntimeReady(), /Timed out waiting for Gateway, Runtime and AgentServer/);
  assert.ok(Date.now() - started >= 3000);
});
