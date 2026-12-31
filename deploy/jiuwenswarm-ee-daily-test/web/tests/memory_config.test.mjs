import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, before, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

const dir = mkdtempSync(join(tmpdir(), 'daily-memory-'));
process.env.SHOT_DIR = dir;
process.env.NAMESPACE = 'daily';
process.env.PATH = dir + ':' + process.env.PATH;
const { configureMemory } = await import('../manager_config.mjs');
writeFileSync(join(dir, 'kubectl'), `#!/bin/sh
echo "$*" >> "$SHOT_DIR/calls"
case "$1" in
  get) cat "$SHOT_DIR/pods"; exit "\${GET_RC:-0}" ;;
  wait) exit "\${WAIT_RC:-0}" ;;
  *) exit 2 ;;
esac
`, { mode: 0o700 });

let browser, bundle;
before(async () => {
  // Render the real panel with the Manager Web build dependencies, without a cluster.
  const root = new URL('../../../../applications/manager/manager_web/', import.meta.url);
  const { build } = createRequire(new URL('package.json', root))('esbuild');
  const result = await build({
    bundle: true, write: false, outfile: 'panel.js', jsx: 'automatic', define: { 'import.meta.env': '{}' },
    stdin: { resolveDir: fileURLToPath(root), loader: 'tsx', contents: `
      import { createRoot } from 'react-dom/client';
      import i18n from './src/i18n';
      import { MemoryServicePanel } from './src/pages/instance/MemoryServicePanel';
      i18n.changeLanguage(document.body.lang);
      document.querySelector('nav button').onclick = () =>
        createRoot(document.querySelector('main')).render(<MemoryServicePanel id="target" />);
    ` },
  });
  bundle = result.outputFiles[0].text;
  browser = await chromium.launch(existsSync(chromium.executablePath()) ? {} : { channel: 'chrome' });
});
after(async () => {
  await browser?.close();
  rmSync(dir, { recursive: true, force: true });
});

const memory = { name: 'agent-memory', env: [{ name: 'AGENT_RUNTIME_URL', value: 'http://runtime' }] };
const calls = () => readFileSync(join(dir, 'calls'), 'utf8').trim().split('\n');
const wait = 'wait --for=condition=Ready pod -l app=jiuwenswarm-agent-memory -n daily --timeout=60s';
function pods(...containers) {
  writeFileSync(join(dir, 'pods'), JSON.stringify({ items: containers.length ? [{ spec: { containers } }] : [] }));
  writeFileSync(join(dir, 'calls'), '');
}

test('absent and standalone Memory skip the UI, failed discovery is fatal', async () => {
  pods();
  await configureMemory(null);
  pods({ name: 'agent-memory' }, { ...memory, name: 'proxy' });
  await configureMemory(null);
  assert.deepEqual(calls(), ['get pod -l app=jiuwenswarm-agent-memory -n daily -o json']);
  process.env.GET_RC = '1';
  try { await assert.rejects(configureMemory(null), /kubectl get/); }
  finally { delete process.env.GET_RC; }
});

const schema = {
  groups: [{ id: 'models', label: { zh: '模型', en: 'Models' } }],
  properties: { llm_template_id: { group: 'models', type: 'string', display: 'basic', binding: 'model_template',
    native_path: 'memory_api.globals.llm_template_id', label: { zh: '记忆抽取模型', en: 'Extraction LLM' } } },
};
async function workspace(t, states, { en = false, reject = false } = {}) {
  pods({ name: 'proxy' }, memory);
  const page = await browser.newPage();
  t.after(() => page.close());
  const writes = [];
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  t.after(() => assert.deepEqual(errors, []));
  await page.route('**/*', route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const reply = data => route.fulfill({ json: { code: 200, data } });
    if (path === '/') return route.fulfill({ contentType: 'text/html', body: `<!doctype html><meta charset="utf-8">
      <body lang="${en ? 'en' : 'zh'}"><span class="nav-item__label">Cluster Management</span>
      <article class="cluster-card"><h2>jiuwenswarm-cluster-other</h2><button>Configuration workspace</button></article>
      <article class="cluster-card"><div class="cluster-card__identity"><h2>jiuwenswarm-cluster</h2><p>target · daily</p></div>
        <button onclick="document.querySelector('nav').hidden=false">Configuration workspace</button></article>
      <p class="cluster-workspace-header__id">target</p>
      <nav class="cluster-workspace-nav" hidden><button>${en ? 'Memory configuration' : '记忆配置'}</button></nav>
      <main class="cluster-detail-page--memoryService"></main>` });
    if (path === '/api/v1/target/memory-service/config') {
      const next = states.length > 1 ? states.shift() : states[0];
      const status = next === 'replaced' ? 'succeeded' : next;
      const synced = status === 'succeeded';
      const revision = next === 'replaced' ? 2 : ['unconfigured', 'blocked'].includes(status) ? 0 : 1;
      return reply({
        status, online: true, publish_allowed: status !== 'blocked', schema: status === 'blocked' ? null : schema,
        profiles: revision ? [{ target_type: 'cluster', target_key: 'target', revision,
          spec: writes.find(w => !w.dry_run)?.spec ?? {} }] : [],
        release_revision: revision, expected_replicas: 1, embedder_template_ids: [],
        llm_template_ids: [{ template_name: 'jiuwenswarm-model', template_id: 'm', enabled: true }],
        pods: [{ pod_name: 'pod-a', pod_uid: 'uid', apply_state: synced ? 'synced' : 'waiting',
          accepted_release_revision: revision, applied_release_revision: synced ? revision : 0 }],
      });
    }
    if (path !== '/api/v1/target/memory-service/profiles/cluster/target') return route.abort();
    const change = request.postDataJSON();
    writes.push(change);
    if (reject) return route.fulfill({ status: 422, json: { detail: 'MEMORY_BASELINE_UNKNOWN' } });
    return reply(change.dry_run
      ? { release_revision: 0, counts: { unchanged: 0 }, diff: [], templates: [], pods: [] }
      : { release_revision: 1, status: 'applying' });
  });
  await page.goto('http://localhost/');
  await page.addScriptTag({ content: bundle });
  return { page, writes };
}

test('first release waits for schema, previews the LLM, confirms once and checks Ready', async t => {
  const { page, writes } = await workspace(t, ['blocked', 'unconfigured', 'applying', 'succeeded']);
  await configureMemory(page);
  assert.deepEqual(writes.map(w => w.dry_run), [true, false]);
  assert.deepEqual(writes[1].spec, { llm_template_id: 'm' });
  assert.equal(writes[1].expected_release_revision, 0);
  assert.equal(await page.getByLabel('记忆抽取模型').inputValue(), 'm');
  assert.equal(calls().at(-1), wait);
  assert.ok(readdirSync(dir).some(file => file.endsWith('-memory-config-published.png')));
});

test('an existing release finishes without a second publish', async t => {
  const { page, writes } = await workspace(t, ['applying', 'succeeded'], { en: true });
  await configureMemory(page);
  assert.deepEqual(writes, []);
  assert.equal(calls().at(-1), wait);
});

test('a pre-publication poll returning during manual refresh cannot replace the new revision', async t => {
  const { page, writes } = await workspace(t, ['unconfigured', 'applying', 'succeeded']);
  await page.clock.install();
  await page.route('**/profiles/cluster/target', async route => {
    if (!route.request().postDataJSON().dry_run) await page.clock.fastForward(15000);
    return route.fallback();
  });
  let reads = 0, poll;
  await page.route('**/memory-service/config*', async route => {
    // Initial load, timer poll, automatic reload after publish, then manual refresh.
    reads++;
    if (reads === 2) {
      poll = route;
      return;
    }
    if (reads === 4) {
      await poll.fulfill({ json: { code: 200, data: { release_revision: 0, status: 'unconfigured' } } });
    }
    return route.fallback();
  });
  await configureMemory(page);
  assert.equal(reads, 4);
  assert.deepEqual(writes.map(w => w.dry_run), [true, false]);
  assert.equal(calls().at(-1), wait);
});

test('preview gets its own budget when the schema arrives at the deadline', async t => {
  const { page, writes } = await workspace(t, ['unconfigured', 'succeeded']);
  let now = Date.now();
  t.mock.method(Date, 'now', () => now);
  await page.route('**/memory-service/config*', route => {
    now += 29999;
    return route.fallback();
  }, { times: 1 });
  await configureMemory(page);
  assert.deepEqual(writes.map(w => w.dry_run), [true, false]);
});

test('All applied can render after the final successful refresh at the deadline', async t => {
  const { page } = await workspace(t, ['applying', 'succeeded']);
  const hidden = await page.addStyleTag({ content: 'main [aria-live="polite"] span { visibility: hidden }' });
  let now = Date.now(), reads = 0;
  t.mock.method(Date, 'now', () => now);
  await page.route('**/memory-service/config*', async route => {
    if (++reads === 2) {
      now += 59999;
      await hidden.evaluate(el => setTimeout(() => el.remove(), 300));
    }
    return route.fallback();
  });
  await configureMemory(page);
  assert.equal(calls().at(-1), wait);
});

test('an HTML gateway error identifies the action and HTTP status', async t => {
  const { page } = await workspace(t, ['unconfigured']);
  await page.route('**/profiles/cluster/target', route => route.fulfill({
    status: 502, contentType: 'text/html', body: '<h1>Bad Gateway</h1>',
  }));
  await assert.rejects(configureMemory(page), /Memory preview failed \(HTTP 502/);
  assert.equal(calls().length, 1);
});

test('All applied never bypasses the Kubernetes readiness check', async t => {
  const { page, writes } = await workspace(t, ['succeeded']);
  process.env.WAIT_RC = '1';
  try { await assert.rejects(configureMemory(page), /kubectl wait/); }
  finally { delete process.env.WAIT_RC; }
  assert.deepEqual(writes, []);
  assert.equal(calls().at(-1), wait);
});

test('baseline rejection fails the preview without publishing', async t => {
  const { page, writes } = await workspace(t, ['unconfigured'], { en: true, reject: true });
  await assert.rejects(configureMemory(page), /MEMORY_BASELINE_UNKNOWN/);
  assert.deepEqual(writes.map(w => w.dry_run), [true]);
  assert.equal(calls().length, 1);
});

test('a later release cannot satisfy the readiness check for the first publication', async t => {
  const { page, writes } = await workspace(t, ['unconfigured', 'replaced']);
  await assert.rejects(configureMemory(page), /release changed while waiting/);
  assert.deepEqual(writes.map(w => w.dry_run), [true, false]);
  assert.equal(calls().length, 1);
});

test('a failed existing release is reported without another write', async t => {
  const { page, writes } = await workspace(t, ['partial_failed']);
  await assert.rejects(configureMemory(page), /partial_failed/);
  assert.deepEqual(writes, []);
  assert.equal(calls().length, 1);
});
