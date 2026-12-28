import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import React from 'react';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { act, create } from 'react-test-renderer';
import { createServer } from 'vite';

globalThis.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
globalThis.window = { location: { origin: 'http://localhost' }, setInterval() {}, clearInterval() {} };
globalThis.document = { documentElement: {}, addEventListener() {}, removeEventListener() {} };
const server = await createServer({
  configFile: false, server: { middlewareMode: true, hmr: false, ws: false },
  optimizeDeps: { noDiscovery: true }, esbuild: { jsx: 'automatic' }, appType: 'custom',
  // Keep modal children in the renderer tree without a browser DOM.
  ssr: { noExternal: ['react-dom', 'react-router-dom', 'react-router'], resolve: { conditions: ['module', 'import'] } },
  resolve: { alias: [
    { find: /^react-router-dom$/, replacement: join(process.cwd(), 'node_modules/react-router-dom/dist/index.mjs') },
    { find: /^react-router$/, replacement: join(process.cwd(), 'node_modules/react-router/dist/development/index.mjs') },
  ] },
  plugins: [{
    name: 'inline-portals', enforce: 'pre',
    resolveId: id => id === 'react-dom' ? '\0portals' : null,
    load: id => id === '\0portals' ? 'export const createPortal = children => children' : null,
  }],
});
after(() => server.close());
const { MemoryServicePanel } = await server.ssrLoadModule('/src/pages/instance/MemoryServicePanel.tsx');
const { default: i18n } = await server.ssrLoadModule('/src/i18n/index.ts');
await i18n.changeLanguage('zh');
const label = node => node.children.map(child => typeof child === 'string' ? child : label(child)).join('');
const basic = { group: 'runtime', type: 'integer', display: 'basic', apply: 'hot', pod_override: true };
const advanced = { ...basic, display: 'advanced' };
const formTab = '表单视图';
const nativeTab = 'YAML / JSON';
const guard = 'memory_api.security.default.params.workload_guard.params.max_concurrent';
const limiter = 'memory_api.security.default.params.rate_limiter.params.capacity';
const overrides = { target_type: 'pod', target_key: 'pod-a', ephemeral: true, pod_uid: 'uid-a', revision: 3 };
const localized = zh => ({ zh, en: zh });
const schema = {
  groups: [{ id: 'models', label: localized('模型配置') }, { id: 'runtime', label: localized('运行配置') }],
  deployment_paths: ['memory_api.kv_store'], system_defaults: {},
  properties: {
    max_concurrent: { ...basic, native_path: guard, label: localized('最大并发数'), default: 4, minimum: 1,
      help: { zh: '单个副本可同时处理的请求数。', en: 'Concurrent requests per replica.' } },
    auto_extract: { ...basic, native_path: 'memory_api.globals.auto_extract', label: localized('自动抽取记忆'), type: 'boolean', default: true },
    llm_template_id: { ...basic, native_path: 'memory_api.globals.llm_template_id', label: localized('记忆抽取模型'), type: 'string', binding: 'model_template', group: 'models' },
    embedder_template_id: { ...basic, native_path: 'memory_api.globals.embedder_template_id', label: localized('向量模型'), type: 'string', binding: 'embedding_template', group: 'models', apply: 'restart_required', pod_override: false },
    capacity: { ...advanced, native_path: limiter, label: localized('令牌桶容量'), default: 30 },
    refill_per_sec: { ...advanced, native_path: 'memory_api.security.default.params.rate_limiter.params.refill_per_sec', label: localized('令牌补充速率'), type: 'number' },
    over_fetch_factor: { ...advanced, native_path: 'memory_api.retriever.default.params.over_fetch_factor', label: localized('召回倍率') },
    min_score: { ...advanced, native_path: 'memory_api.retriever.default.params.min_score', label: localized('最低相关度'), type: 'number' },
    recall_max: { ...advanced, native_path: 'memory_api.retriever.default.params.recall_max', label: localized('召回上限') },
    rerank_max: { ...advanced, native_path: 'memory_api.retriever.default.params.rerank_max', label: localized('重排预算') },
    log_level: { ...advanced, native_path: 'memory_api.logging.level', label: localized('日志级别'), type: 'string', enum: ['DEBUG', 'INFO', 'WARNING', 'ERROR'], default: 'INFO' },
    over_fetch_floor: { ...advanced, native_path: 'memory_api.retriever.default.params.over_fetch_floor', label: localized('召回下限'), default: 60 },
    memory_types: { ...advanced, native_path: 'memory_api.retriever.default.params.memory_types', label: localized('检索类型白名单'), type: 'array', default: [] },
    rerank_enabled: { ...advanced, native_path: 'memory_api.globals.rerank_enabled', label: localized('重排组件'), type: 'boolean', default: true, apply: 'restart_required' },
  },
};
const state = {
  schema, schema_hash: 'v1', schema_consistent: true, schema_source: 'runtime', publish_allowed: true,
  online: true, release_revision: 5, expected_replicas: 3, rollout_in_progress: false,
  embedder_template_ids: [
    { template_id: 'e', template_name: 'siliconflow-bge-m3', dimension: 1024, enabled: true },
    { template_id: 'missing', template_name: 'legacy', dimension: null, enabled: true },
  ], llm_template_ids: [],
  profiles: [
    { target_type: 'cluster', target_key: 'c', revision: 1, spec: { max_concurrent: 8 } },
    { ...overrides, spec: { capacity: 6, max_concurrent: 32 } },
  ],
  pods: [
    { pod_name: 'pod-a', pod_uid: 'uid-a', ephemeral: true, ready: true, apply_state: 'synced',
      embedder: { provider: 'openai', model: 'BAAI/bge-m3', dimension: 1024 }, has_existing_vector_index: true,
      accepted_release_revision: 4, applied_release_revision: 4 },
    { pod_name: 'pod-b', pod_uid: 'uid-b', ready: true, apply_state: 'restart_required',
      accepted_release_revision: 5, applied_release_revision: 4, restart_required_fields: ['embedder.api_key'] },
  ],
  releases: [{ release_id: 'r2', release_revision: 2, target_selector: { target_type: 'cluster' }, status: 'succeeded' }],
};
const versions = { expected_schema_hash: 'v1', expected_template_versions: { 'embedding_template/e': '2026-12-24' },
  expected_impact_hash: 'impact' };
const diff = {
  schema_hash: 'v1', template_versions: versions.expected_template_versions, impact_hash: 'impact',
  counts: { hot: 1, restart_required: 0, unchanged: 1 }, diff: [], templates: [],
  pods: ['hot', 'unchanged'].map((apply, i) => ({ apply, pod_name: state.pods[i].pod_name,
    fields: [], masked_fields: i ? ['capacity'] : [], restart_required_fields: [] })),
};

async function mount(t, { conflict = false, online = true, parsed = {}, report = {}, preview = {} } = {}) {
  let view, revision = state.release_revision;
  const writes = [], parses = [];
  t.mock.method(globalThis, 'fetch', async (url, { method, body }) => {
    const { pathname, searchParams } = new URL(url);
    const reply = data => Response.json({ code: 200, data });
    if (method === 'GET') {
      if (searchParams.has('release_id')) return reply({ history: [{ ...overrides, spec: { capacity: 12 } }] });
      assert.equal(searchParams.get('include_fields'), 'true');
      const fallback = online ? {} : { schema_consistent: false, schema_source: 'cache', schema_reason: 'runtime_offline', publish_allowed: false };
      const data = { ...state, ...fallback, ...report, online, release_revision: revision };
      if (searchParams.get('limit') === '0') delete data.releases;
      return reply(data);
    }
    const change = body ? JSON.parse(body) : Object.fromEntries(searchParams);
    if (pathname === '/api/v1/clusters/c/memory-service/config/parse' && method === 'POST') {
      parses.push(JSON.parse(change.content));
      if (parsed.error) return Response.json({ detail: parsed.error }, { status: 400 });
      return reply({ schema_hash: 'v1', matched: {}, unmatched: [], deployment_paths: [], template_paths: [], blocked_credentials: [],
        hot_fields: [], restart_required_fields: [], ...parsed });
    }
    writes.push({ method, pathname, change });
    if (pathname.endsWith('/rollout-restart')) {
      report.rollout_in_progress = true;
      if (conflict) return Response.json({ detail: 'ROLLOUT_IN_PROGRESS' }, { status: 409 });
      return reply({ workload_kind: 'StatefulSet', restarted_at: '2026-12-24T08:00:00Z', restarting: true });
    }
    if (String(change.dry_run) === 'true') {
      if (preview.error) return Response.json({ detail: preview.error }, { status: 422 });
      return reply({ ...diff, ...preview, release_revision: revision });
    }
    if (conflict) {
      conflict = false;
      revision++;
      return Response.json({ detail: 'REVISION_CONFLICT' }, { status: 409 });
    }
    return reply({ release_revision: ++revision });
  });
  await act(async () => { view = create(React.createElement(MemoryServicePanel, { id: 'c' })); });
  t.after(() => act(async () => view.unmount()));
  const all = type => view.root.findAllByType(type);
  const button = text => all('button').find(node => label(node) === text || (text === '实例与灰度' && label(node).startsWith(text)));
  const field = title => all('fieldset')[0].findAll(node => typeof node.type === 'string' && node.props['aria-label'] === title)[0];
  const click = text => act(async () => { await button(text).props.onClick(); });
  const submit = () => act(async () => { all('form').at(-1).props.onSubmit({ preventDefault() {} }); });
  const change = (node, value) => act(async () => node.props.onChange({ target: { value } }));
  return { all, button, field, click, submit, writes, parses, change, text: () => label(view.root) };
}

test('表单视图默认展开两组四项，按线上值计数，恢复默认删除显式值，放弃后禁止空预览', async t => {
  const page = await mount(t);
  const disabled = () => ['放弃修改', '预览变更'].map(name => page.button(name).props.disabled);
  assert.deepEqual(disabled(), [true, true]);
  await page.submit();
  assert.equal(page.writes.length, 0);
  const sections = page.all('fieldset')[0].findAllByType('section');
  assert.match(page.all('fieldset')[0].props.className, /card w-full/);
  assert.doesNotMatch(page.all('fieldset')[0].props.className, /max-w-6xl/);
  assert.doesNotMatch(sections[0].props.className, /border-t/);
  assert.match(sections[1].props.className, /border-t pt-4/);
  assert.deepEqual(sections.map(section => label(section.findByType('h4'))),
    ['模型配置', '运行配置', '高级参数（已配置 0 / 10 项）']);
  assert.equal(page.button(formTab).props['aria-pressed'], true);
  assert.equal(page.button(nativeTab).props['aria-pressed'], false);
  assert.doesNotMatch(page.text(), /常用配置|高级配置|令牌桶容量|日志级别/);
  for (const section of sections.slice(0, 2)) {
    const grid = section.findAllByType('div').find(d => d.props.className?.includes('grid-cols-1'));
    assert.match(grid.props.className, /md:grid-cols-2/);
    assert.doesNotMatch(grid.props.className, /lg:grid-cols-3/);
    assert.equal(grid.children.length, 2);
  }
  await page.click('恢复默认');
  const input = page.field('最大并发数');
  assert.equal(input.props.value, '');
  assert.equal(input.props.placeholder, '4');
  assert.match(page.text(), /有 1 项未发布修改/);
  assert.ok(input.parent.findByProps({ 'aria-label': '已修改' }));
  assert.deepEqual(disabled(), [false, false]);
  await act(async () => page.field('自动抽取记忆').props.onClick());
  assert.match(page.text(), /有 2 项未发布修改/);
  await page.change(input, '8');
  assert.match(page.text(), /有 1 项未发布修改/);
  await page.click('放弃修改');
  assert.deepEqual(disabled(), [true, true]);
  assert.doesNotMatch(page.text(), /未发布修改/);
  await page.click('恢复默认');
  await page.submit();
  assert.deepEqual(page.writes[0].change.spec, {});
});

test('首次接管可直接按部署默认值预览空声明', async t => {
  const pods = [{ pod_name: 'pod-a', pod_uid: 'uid-a', ready: false, apply_state: 'waiting', has_existing_vector_index: false }];
  const page = await mount(t, { report: { profiles: [], pods, expected_replicas: 1 } });
  assert.equal(page.button('放弃修改').props.disabled, true);
  assert.equal(page.button('预览变更').props.disabled, false);
  await page.submit();
  assert.deepEqual(page.writes[0].change, { expected_revision: 0, spec: {}, advanced: {}, dry_run: true });
});

test('改回线上值后跟随刷新，仍有本地修改时保留版本冲突保护', async t => {
  const report = { profiles: state.profiles };
  const page = await mount(t, { report });
  const input = () => page.field('最大并发数');
  await page.change(input(), '12');
  await page.change(input(), '8');
  report.profiles = [{ ...state.profiles[0], revision: 2, spec: { max_concurrent: 16 } }];
  await page.click('刷新');
  assert.equal(input().props.value, '16');
  assert.doesNotMatch(page.text(), /未发布修改|此配置已被修改/);
  await page.change(input(), '20');
  report.profiles = [{ ...state.profiles[0], revision: 3, spec: { max_concurrent: 24 } }];
  await page.click('刷新');
  assert.equal(input().props.value, '20');
  assert.match(page.text(), /此配置已被修改/);
  assert.equal(page.button('预览变更').props.disabled, true);
  await page.click('放弃修改');
  assert.equal(input().props.value, '24');
});

test('展开高级参数后可直接编辑十项，折叠和切换视图均保留草稿', async t => {
  const page = await mount(t);
  const title = n => `高级参数（已配置 ${n} / 10 项）`;
  const toggle = page.button(title(0));
  assert.equal(toggle.props['aria-expanded'], false);
  assert.match(toggle.props.className, /\bw-fit\b/);
  assert.equal(toggle.parent.props.onClick, undefined);
  await page.click(title(0));
  assert.equal(toggle.props['aria-expanded'], true);
  const grid = page.field('令牌桶容量').parent.parent;
  assert.match(grid.props.className, /grid-cols-1 md:grid-cols-2/);
  assert.doesNotMatch(grid.props.className, /lg:grid-cols-3/);
  assert.equal(grid.children.length, 10);
  for (const [name, value] of Object.entries({
    令牌桶容量: '30', 令牌补充速率: '1.5', 召回倍率: '4', 最低相关度: '0', 召回上限: '100',
    重排预算: '60', 日志级别: 'DEBUG', 召回下限: '12', 检索类型白名单: 'fact, event',
  })) await page.change(page.field(name), value);
  await act(async () => page.field('重排组件').props.onClick());
  assert.match(page.text(), /有 10 项未发布修改/);
  await act(async () => page.field('最低相关度').parent.findByType('button').props.onClick());
  assert.ok(page.button(title(9)));
  await page.change(page.field('最低相关度'), '0');
  await page.click(title(10));
  assert.equal(toggle.props['aria-expanded'], false);
  assert.equal(page.field('重排组件'), undefined);
  await page.click(nativeTab);
  assert.equal(page.button(nativeTab).props['aria-pressed'], true);
  const editor = page.all('textarea')[0];
  assert.match(editor.props.value, /rerank_enabled: false/);
  await page.change(page.all('select').find(s => s.props.value === 'YAML'), 'JSON');
  const doc = JSON.parse(editor.props.value);
  assert.deepEqual(doc.memory_api.retriever.default.params.memory_types, ['fact', 'event']);
  doc.memory_api.logging.level = 'WARNING';
  await page.change(editor, JSON.stringify(doc));
  await page.click(formTab);
  await page.click(title(10));
  assert.equal(page.field('日志级别').props.value, 'WARNING');
  assert.equal(page.field('重排组件').props['aria-checked'], false);
  await page.submit();
  assert.deepEqual(page.writes[0].change.advanced, {
    capacity: 30, refill_per_sec: 1.5, over_fetch_factor: 4, min_score: 0, recall_max: 100,
    rerank_max: 60, log_level: 'WARNING', over_fetch_floor: 12, memory_types: ['fact', 'event'], rerank_enabled: false,
  });
});

test('往返 YAML 和 JSON 后按内容比较数组，修改基础字段保留已配置的十项高级参数', async t => {
  const saved = { capacity: 30, refill_per_sec: 1.5, over_fetch_factor: 4, min_score: 0,
    recall_max: 100, rerank_max: 60, log_level: 'DEBUG', over_fetch_floor: 12,
    memory_types: ['a', 'b'], rerank_enabled: false };
  const profiles = [{ ...state.profiles[0], spec: { ...saved, max_concurrent: 8 } }];
  const page = await mount(t, { report: { profiles } });
  assert.equal(page.button('高级参数（已配置 10 / 10 项）').props['aria-expanded'], false);
  await page.click(nativeTab);
  const editor = page.all('textarea')[0];
  assert.match(editor.props.value, /over_fetch_floor: 12/);
  await page.change(page.all('select').find(s => s.props.value === 'YAML'), 'JSON');
  const doc = JSON.parse(editor.props.value);
  const params = doc.memory_api.retriever.default.params;
  assert.deepEqual(params.memory_types, ['a', 'b']);
  params.over_fetch_floor = 18;
  await page.change(editor, JSON.stringify(doc));
  await page.click(formTab);
  assert.equal(page.field('召回下限'), undefined);
  assert.match(page.text(), /有 1 项未发布修改/);
  await page.change(page.field('最大并发数'), '16');
  await page.submit();
  const expected = { ...saved, over_fetch_floor: 18 };
  assert.deepEqual(page.writes[0].change.spec, { max_concurrent: 16 });
  assert.deepEqual(page.writes[0].change.advanced, expected);
  await page.click('确认下发');
  assert.deepEqual(page.writes[1].change.advanced, expected);
});

test('字段说明跟随语言，在线副本已接受配置、已装配或已有索引时提示向量模型锁定', async t => {
  const pod = { ...state.pods[0], has_existing_vector_index: false };
  const page = await mount(t, { report: { pods: [pod] } });
  const hint = () => label(page.field('向量模型').parent);
  assert.match(label(page.field('最大并发数').parent), /单个副本可同时处理的请求数/);
  assert.match(hint(), /已锁定.*BAAI\/bge-m3 · 1024 维.*同一模型/);
  assert.equal(page.field('向量模型').type, 'select');
  assert.ok(!page.field('向量模型').props.disabled);
  Object.assign(pod, { ready: false, apply_state: 'waiting', accepted_release_revision: 1, applied_release_revision: 0 });
  await page.click('刷新');
  assert.match(hint(), /已锁定.*BAAI\/bge-m3 · 1024 维/);
  pod.accepted_release_revision = 0;
  await page.click('刷新');
  assert.doesNotMatch(hint(), /已锁定/);
  pod.has_existing_vector_index = true;
  await page.click('刷新');
  assert.match(hint(), /已锁定/);
  pod.apply_state = 'unreachable';
  await page.click('刷新');
  assert.doesNotMatch(hint(), /已锁定/);
  await page.change(page.field('最大并发数'), '9');
  t.after(() => i18n.changeLanguage('zh'));
  await act(async () => { await i18n.changeLanguage('en'); });
  assert.ok(page.button('Form') && page.button('YAML / JSON'));
  assert.equal(page.button('Advanced parameters (0 of 10 configured)').props['aria-expanded'], false);
  assert.match(page.text(), /Concurrent requests per replica\./);
  const notice = () => label(page.all('fieldset')[0].findByProps({ role: 'status' }));
  assert.equal(notice(), '1 unsaved change');
  await act(async () => page.field('自动抽取记忆').props.onClick());
  assert.equal(notice(), '2 unsaved changes');
});

test('数组编辑保留输入中的空格和逗号，失焦和预览时去除空项', async t => {
  const page = await mount(t);
  await page.click('高级参数（已配置 0 / 10 项）');
  const input = page.field('检索类型白名单');
  for (const raw of ['fact, ', 'fact, daily ', 'fact, daily note,, ']) {
    await page.change(input, raw);
    assert.equal(input.props.value, raw);
  }
  await act(async () => input.props.onBlur());
  assert.equal(input.props.value, 'fact, daily note');
  await page.change(input, 'fact, daily note,');
  await page.submit();
  assert.deepEqual(page.writes[0].change.advanced.memory_types, ['fact', 'daily note']);
});

test('仅打开发布历史时轮询发布列表，关闭后恢复轻量查询', async t => {
  let poll;
  t.mock.method(window, 'setInterval', fn => { poll = fn; });
  const page = await mount(t);
  const query = () => new URL(fetch.mock.calls.at(-1).arguments[0]).searchParams;
  assert.equal(query().get('limit'), '0');
  assert.equal(page.button('查看快照'), undefined);
  await page.click('发布历史');
  assert.equal(query().get('limit'), '10');
  assert.equal(query().get('offset'), '0');
  assert.ok(page.button('查看快照'));
  await act(poll);
  assert.equal(query().get('limit'), '10');
  const reads = fetch.mock.calls.length;
  await act(async () => page.all('dialog')[0].props.onClose());
  assert.equal(fetch.mock.calls.length, reads);
  await act(poll);
  assert.equal(query().get('limit'), '0');
  assert.equal(page.button('查看快照'), undefined);
});

test('旧版已同步与缺少的副本计入待同步，离线只读展示重启字段', async t => {
  const page = await mount(t, { online: false });
  const summary = page.text();
  assert.doesNotMatch(summary, /已锁定/);
  assert.match(summary, /待重启 1待同步 2Runtime 离线，暂停手工发布。使用最近缓存编辑草稿/);
  await page.click('发布历史');
  assert.equal(page.button('恢复历史配置声明').props.disabled, true);
  await page.click('实例与灰度');
  assert.doesNotMatch(summary, /异常 0|R5/);
  const badge = page.all('span').find(node => label(node) === '待重启');
  assert.equal(badge.props.title, '接受 / 生效 · R5 / R4');
  assert.match(page.text(), /embedder.api_key/);
  assert.equal(page.button('预览变更').props.disabled, true);
  assert.equal(page.button('优雅重启').props.disabled, true);
  assert.equal(page.button('滚动重启'), undefined);
});

test('单副本生效时只显示进度，六列表格的版本仅在状态提示中展示', async t => {
  const synced = { ...state.pods[0], accepted_release_revision: 5, applied_release_revision: 5 };
  const page = await mount(t, { report: { pods: [synced], expected_replicas: 1 } });
  const summary = label(page.all('h2')[0].parent);
  assert.match(summary, /记忆配置● 全部已生效 \(1\/1\)/);
  assert.equal(page.all('table').length, 0);
  await page.click('实例与灰度');
  assert.equal(page.button('滚动重启'), undefined);
  assert.doesNotMatch(summary, /待同步|异常|待重启|当前配置版本|R5/);
  const table = page.all('table')[0];
  assert.deepEqual(table.findAllByType('th').map(label), ['Pod', '状态', '当前向量基线', '覆盖项', '在途 / 后台', '操作']);
  assert.equal(table.findAllByType('td').length, 6);
  assert.doesNotMatch(label(table), /R5/);
  assert.equal(table.findByProps({ title: '接受 / 生效 · R5 / R5' }).children[0], '已生效');
  await page.click('发布历史');
  assert.match(label(page.all('dialog')[0]), /R2/);
});

test('异常 Pod 按实际数量计入分母并展示失败原因', async t => {
  const failed = { ...state.pods[0], apply_state: 'apply_failed' };
  const page = await mount(t, { report: { pods: [failed, state.pods[1]], expected_replicas: 1 } });
  assert.match(page.text(), /待重启 1异常 1/);
  assert.equal(label(page.button('实例与灰度')), '实例与灰度2');
  await page.click('实例与灰度');
  assert.match(label(page.all('table')[0]), /应用失败/);
  assert.equal(page.button('滚动重启'), undefined);
});

test('优雅重启确认在轮询失败、离线或目标 Pod 消失后失效，恢复时不再弹出', async t => {
  let poll;
  t.mock.method(window, 'setInterval', fn => { poll = fn; });
  const page = await mount(t);
  await page.click('实例与灰度');
  const dialog = /优雅重启此 Pod？ pod-a/;
  for (const response of [
    Response.json({ detail: 'Unavailable' }, { status: 503 }),
    Response.json({ code: 200, data: { ...state, online: false } }),
    Response.json({ code: 200, data: { ...state, pods: [state.pods[1]] } }),
    Response.json({ code: 200, data: { ...state, pods: [{ ...state.pods[0], pod_uid: 'replacement' }] } }),
  ]) {
    await page.click('优雅重启');
    await act(poll);
    assert.match(page.text(), dialog);
    fetch.mock.mockImplementationOnce(async () => response);
    await act(poll);
    assert.doesNotMatch(page.text(), dialog);
    await act(poll);
    assert.equal(page.button('优雅重启').props.disabled, false);
    assert.doesNotMatch(page.text(), dialog);
  }
  assert.deepEqual(page.writes, []);
  await page.click('优雅重启');
  await page.click('确认');
  assert.deepEqual(page.writes, [{ method: 'POST', pathname: '/api/v1/c/memory-service/pods/pod-a/restart', change: {} }]);
});

test('多副本待重启时高亮，二次确认后无参数触发滚动并刷新到收敛', async t => {
  const report = { expected_replicas: 2 };
  const page = await mount(t, { report });
  await page.click('实例与灰度');
  assert.match(page.button('滚动重启').props.className, /\bprimary\b/);
  assert.equal(page.button('滚动重启').props.disabled, false);
  await page.click('滚动重启');
  assert.match(page.text(), /单个 Pod 灰度重启.*synced.*全量滚动/);
  assert.match(page.text(), /沿用部署时的滚动策略.*关闭页面不会中断滚动/);
  assert.match(page.text(), /在途请求.*330 秒.*优雅退出/);
  assert.doesNotMatch(page.text(), /百分比|比例|maxUnavailable|maxSurge/);
  await page.click('取消');
  assert.deepEqual(page.writes, []);
  await page.click('滚动重启');
  await page.click('确认滚动重启');
  assert.deepEqual(page.writes, [{ method: 'POST', pathname: '/api/v1/c/memory-service/rollout-restart', change: {} }]);
  const [, request] = globalThis.fetch.mock.calls.find(call => call.arguments[1].method === 'POST').arguments;
  assert.equal(request.body, undefined);
  assert.equal(page.button('滚动重启').props.disabled, true);
  assert.match(page.text(), /滚动中/);
  report.rollout_in_progress = false;
  report.pods = state.pods.map(p => ({ ...p, apply_state: 'synced', accepted_release_revision: 5, applied_release_revision: 5 }));
  await page.click('刷新');
  assert.equal(page.button('滚动重启').props.disabled, false);
  assert.doesNotMatch(page.button('滚动重启').props.className, /primary/);
  assert.match(page.text(), /全部已生效 \(2\/2\)/);
});

test('滚动冲突提示并刷新状态，保留未就绪 Pod 的恢复入口', async t => {
  const { useUiStore } = await server.ssrLoadModule('/src/stores/uiStore.ts');
  const pods = [state.pods[0], { ...state.pods[1], ready: false, apply_state: 'apply_failed' }];
  const page = await mount(t, { conflict: true, report: { pods, expected_replicas: 2 } });
  await page.click('实例与灰度');
  await page.click('滚动重启');
  await page.click('确认滚动重启');
  assert.match(useUiStore.getState().toasts.at(-1).message, /请等待滚动完成/);
  assert.equal(page.button('滚动重启').props.disabled, true);
  const restarts = page.all('button').filter(node => label(node) === '优雅重启');
  assert.deepEqual(restarts.map(node => node.props.disabled), [true, false]);
  assert.match(page.text(), /应用失败/);
});

test('向量模板预览被拒时说明如何选择兼容地址，停止发布', async t => {
  const { useUiStore } = await server.ssrLoadModule('/src/stores/uiStore.ts');
  const page = await mount(t, { preview: { error: 'UNSUPPORTED_EMBEDDER_TEMPLATE' } });
  await page.click('发布历史');
  await page.click('恢复历史配置声明');
  assert.match(useUiStore.getState().toasts.at(-1).message, /OpenAI 兼容.*DashScope/);
  assert.deepEqual(page.writes.map(item => item.change.dry_run), [true]);
});

test('取消无差异原生预览后仍保留草稿版本，防止刷新覆盖他人的修改', async t => {
  const report = { profiles: state.profiles };
  const page = await mount(t, { report, parsed: { spec: { max_concurrent: 8 } } });
  await page.click(nativeTab);
  await page.click('预览变更');
  await page.click('取消');
  report.profiles = [{ ...state.profiles[0], revision: 2, spec: { max_concurrent: 16 } }];
  await page.click('刷新');
  assert.match(page.all('textarea')[0].props.value, /max_concurrent: 8/);
  assert.match(page.text(), /此配置已被修改/);
  assert.equal(page.button('预览变更').props.disabled, true);
  await page.click('预览变更');
  assert.deepEqual(page.writes.map(r => r.change.expected_revision), [1]);
  await page.click('放弃修改');
  assert.equal(page.field('最大并发数').props.value, '16');
});

test('预览单列无法核实生效基线的副本，避免误判热生效', async t => {
  const preview = { counts: { hot: 0, restart_required: 0, unchanged: 1, restart_unknown: 1 },
    pods: [{ ...diff.pods[0], apply: 'restart_unknown' }, diff.pods[1]] };
  const page = await mount(t, { preview });
  await page.click('发布历史');
  await page.click('恢复历史配置声明');
  assert.match(page.text(), /影响 1 \/ 2 Pod.*重启需求待确认 1.*pod-a重启需求待确认/);
});

test('集群预览分离高级参数，版本冲突刷新差异并等待再次确认', async t => {
  const page = await mount(t, { conflict: true, parsed: { spec: { max_concurrent: 8, over_fetch_floor: 12 } } });
  await page.click(nativeTab);
  const editor = page.all('textarea')[0];
  assert.match(editor.props.value, /max_concurrent: 8/);
  await page.change(editor, editor.props.value + '  retriever: {default: {params: {over_fetch_floor: 12}}}\n');
  await page.click('预览变更');
  assert.doesNotMatch(page.text(), /预览变更 · R5/);
  assert.equal(page.parses[0].memory_api.retriever.default.params.over_fetch_floor, 12);
  assert.match(page.text(), /1 个 Pod 因已有覆盖保持不变/);
  assert.deepEqual(page.writes[0].change, {
    spec: { max_concurrent: 8 }, advanced: { over_fetch_floor: 12 }, expected_revision: 1, dry_run: true,
  });
  await page.click('确认下发');
  assert.deepEqual(page.writes.map(r => r.change.dry_run), [true, false, true]);
  assert.deepEqual(page.writes[1].change, { ...page.writes[0].change, ...versions,
    dry_run: false, expected_release_revision: 5 });
  await page.click('确认下发');
  assert.equal(page.writes[3].change.expected_release_revision, 6);
});

test('临时 Pod 只列出可覆盖项，撤销全部先预览并携带双版本', async t => {
  const page = await mount(t);
  await page.click('实例与灰度');
  await page.click('编辑覆盖');
  const add = page.all('select').find(node => node.props['aria-label'] === '添加覆盖项');
  const options = add.findAllByType('option').map(o => o.props.value);
  assert.ok(options.includes('log_level') && options.includes('memory_types'));
  assert.ok(!options.includes('embedder_template_id') && !options.includes('rerank_enabled'));
  const form = page.all('form').at(-1);
  assert.equal(form.findAllByType('button').find(b => label(b) === '预览变更').props.disabled, true);
  assert.doesNotMatch(label(form), /表单视图|YAML \/ JSON|高级参数/);
  await page.change(add, 'log_level');
  assert.equal(form.findByProps({ 'aria-label': '日志级别' }).props.value, 'INFO');
  await page.click('撤销全部覆盖');
  assert.deepEqual(page.writes[0].change, { expected_revision: '3', dry_run: 'true' });
  await page.click('确认下发');
  assert.deepEqual(page.writes[1], {
    method: 'DELETE', pathname: '/api/v1/c/memory-service/profiles/pod/pod-a',
    change: { expected_revision: '3', dry_run: 'false', expected_release_revision: '5',
      ...versions, expected_template_versions: JSON.stringify(versions.expected_template_versions) },
  });
});

test('单 Pod 模板清空后保留必选框，只有移除才恢复继承', async t => {
  const report = {
    profiles: [{ ...state.profiles[0], spec: { llm_template_id: 'm1' } }],
    llm_template_ids: ['m1', 'm2'].map(template_id => ({ template_id, template_name: template_id, enabled: true })),
  };
  const page = await mount(t, { report });
  await page.click('配置管理');
  assert.match(label(page.field('记忆抽取模型')), /使用部署默认值/);
  await page.click('实例与灰度');
  await page.click('编辑覆盖');
  const form = page.all('form').at(-1);
  const add = form.findByProps({ 'aria-label': '添加覆盖项' });
  const template = () => form.findByProps({ 'aria-label': '记忆抽取模型' });
  const preview = () => form.findAllByType('button').find(b => label(b) === '预览变更');
  await page.change(add, 'llm_template_id');
  assert.equal(template().props.value, 'm1');
  assert.equal(label(template().findByProps({ value: '' })), '请选择模板');
  await page.change(template(), '');
  assert.equal(template().props.value, '');
  assert.equal(template().props.required, true);
  assert.equal(preview().props.disabled, true);
  await page.submit();
  assert.equal(page.writes.length, 0);
  await page.click('移除');
  assert.equal(form.findAllByProps({ 'aria-label': '记忆抽取模型' }).length, 0);
  await page.change(add, 'llm_template_id');
  await page.change(template(), 'm2');
  await page.submit();
  assert.deepEqual(page.writes[0].change.spec, { llm_template_id: 'm2' });
});

test('未绑定模板和无默认值的覆盖项可逐项填写，清空字符串后能继续输入', async t => {
  const properties = { ...schema.properties };
  for (const key of ['auto_extract', 'log_level', 'memory_types']) {
    properties[key] = { ...properties[key], default: null };
  }
  properties.tag = { ...advanced, type: 'string', label: localized('标签'), native_path: 'memory_api.globals.tag' };
  const page = await mount(t, { report: { schema: { ...schema, properties }, profiles: [state.profiles[0]] } });
  await page.click('实例与灰度');
  await page.click('编辑覆盖');
  const form = page.all('form').at(-1);
  const field = title => form.findByProps({ 'aria-label': title });
  const add = key => page.change(field('添加覆盖项'), key);
  await add('llm_template_id');
  assert.equal(label(field('记忆抽取模型').findByType('option')), '请选择模板');
  await page.click('移除');
  for (const key of ['auto_extract', 'log_level', 'memory_types', 'tag']) await add(key);
  await page.change(field('标签'), 'old');
  await page.change(field('标签'), '');
  assert.equal(field('标签').props.value, '');
  await page.change(field('标签'), 'new');
  await page.submit();
  assert.deepEqual(page.writes[0].change.spec, { auto_extract: false });
  assert.deepEqual(page.writes[0].change.advanced, { log_level: 'DEBUG', memory_types: [], tag: 'new' });
});

test('固定 Pod 可添加高级热更新和重启项，不能覆盖向量模型', async t => {
  const page = await mount(t, { report: { pods: [state.pods[1]] } });
  await page.click('实例与灰度');
  await page.click('编辑覆盖');
  const form = page.all('form').at(-1);
  const add = form.findByProps({ 'aria-label': '添加覆盖项' });
  const options = add.findAllByType('option').map(o => o.props.value);
  assert.ok(options.includes('rerank_enabled') && !options.includes('embedder_template_id'));
  await page.change(add, 'log_level');
  await page.change(form.findByProps({ 'aria-label': '日志级别' }), 'DEBUG');
  await page.submit();
  assert.deepEqual(page.writes[0].change.advanced, { log_level: 'DEBUG' });
});

test('单 Pod 历史只回填编辑器，再用当前单条版本预览整份差异', async t => {
  const page = await mount(t);
  await page.click('发布历史');
  const restore = page.all('select').find(node => node.props['aria-label'] === '回填单 Pod 覆盖');
  await act(async () => restore.props.onChange({ target: { value: 'uid-a' } }));
  assert.equal(page.writes.length, 0);
  await page.submit();
  assert.deepEqual(page.writes[0], {
    method: 'PUT', pathname: '/api/v1/c/memory-service/profiles/pod/pod-a',
    change: { expected_revision: 3, pod_uid: 'uid-a', spec: {}, advanced: { capacity: 12 }, dry_run: true },
  });
});

test('整服务恢复预览提示所有配置层，确认时回传预览版本', async t => {
  const page = await mount(t);
  await page.click('发布历史');
  await page.click('恢复历史配置声明');
  assert.match(page.text(), /将替换集群默认及全部 Pod 覆盖/);
  await page.click('确认下发');
  assert.deepEqual(page.writes.map(r => r.change), [
    { release_id: 'r2', dry_run: true },
    { release_id: 'r2', dry_run: false, expected_release_revision: 5, ...versions },
  ]);
});

test('向量模板校验维度，修改和清空时保留其他参数与禁用态', async t => {
  const { EmbeddingTemplateModal } = await server.ssrLoadModule('/src/pages/templates/EmbeddingTemplateModal.tsx');
  const template = {
    template_id: 'e', template_name: 'Embedding', api_base: 'https://example.test/v1',
    api_key: 'example', model_id: 'one', model_provider: 'openai', enabled: false,
    parameters: { dimension: 128, batch_size: 8 },
  };
  const updates = [];
  t.mock.method(globalThis, 'fetch', async (_, { body }) => {
    updates.push(JSON.parse(body));
    return Response.json({ code: 200, data: template });
  });
  let view;
  await act(async () => {
    view = create(React.createElement(EmbeddingTemplateModal, { open: true, template, onSaved() {}, onClose() {} }));
  });
  t.after(() => act(async () => view.unmount()));
  const input = view.root.findByProps({ type: 'number' });
  assert.match(label(input.parent), /向量维度（记忆配置必填）/);
  assert.equal(input.props.value, '128');
  for (const value of ['0', '256', '']) {
    await act(async () => input.props.onChange({ target: { value } }));
    await act(async () => view.root.findByProps({ className: 'btn primary' }).props.onClick());
  }
  assert.deepEqual(updates.map(u => u.parameters), [{ dimensions: 256, batch_size: 8 }, { batch_size: 8 }]);
  assert.ok(updates.every(u => !u.enabled));
});

test('实际向量基线和未知索引状态清晰展示，缺维度模板不可选', async t => {
  const page = await mount(t);
  await page.click('实例与灰度');
  assert.match(page.text(), /BAAI\/bge-m3 · 1024 维openai · 已有索引/);
  assert.match(page.text(), /索引状态未知/);
  assert.equal(page.all('details').length, 0);
  assert.equal(page.button(nativeTab).parent.props.onClick, undefined);
  const options = page.all('option').filter(o => ['missing', 'e'].includes(o.props.value));
  assert.deepEqual(options.map(o => [label(o), o.props.disabled]), [
    ['siliconflow-bge-m3（1024 维）', false], ['legacy（未填维度，请先完善模板）', true],
  ]);
});

test('历史快照只读，离线切换 YAML 和 JSON 不触发预览或发布', async t => {
  const page = await mount(t, { online: false });
  await page.click('发布历史');
  await page.click('查看快照');
  assert.match(page.text(), /只读快照 · R2/);
  assert.match(label(page.all('pre')[0]), /capacity: 12/);
  await page.change(page.all('select').find(s => s.props.value === 'YAML'), 'JSON');
  const doc = JSON.parse(label(page.all('pre')[0]));
  assert.equal(doc.memory_api.security.default.params.rate_limiter.params.capacity, 12);
  await page.click('收起快照');
  assert.equal(page.all('pre').length, 0);
  assert.deepEqual(page.writes, []);
});

test('原生文件导入在浏览器拦截凭据，确认部署项和关联模板后才可回填，导出仅含模板引用', async t => {
  const page = await mount(t, { parsed: {
    spec: { max_concurrent: 16, rerank_enabled: false }, hot_fields: ['max_concurrent'],
    restart_required_fields: ['rerank_enabled'], deployment_paths: ['memory_api.kv_store'],
    blocked_credentials: ['memory_api.globals.embedder_api_key'], unmatched: ['embedder_template_id'],
  } });
  await page.click(nativeTab);
  const file = page.all('input').find(i => i.props.type === 'file');
  const content = `memory_api:
  globals: {embedder_api_key: plaintext, embedder_model: one, embedder_base_url: https://example.test, rerank_enabled: false}
  security: {default: {params: {workload_guard: {params: {max_concurrent: 16}}}}}
  kv_store: {password: plaintext}
`;
  await act(async () => file.props.onChange({ target: { files: [{ text: async () => content }] } }));
  await page.click('格式化');
  assert.equal(page.button('校验配置'), undefined);
  await page.click('预览变更');
  assert.doesNotMatch(JSON.stringify(page.parses), /plaintext/);
  assert.equal(page.parses[0].memory_api.globals.embedder_model, 'one');
  assert.doesNotMatch(page.text(), /热生效/);
  assert.match(page.text(), /需重启 · rerank_enabled/);
  assert.match(page.text(), /明文密钥已拦截/);
  assert.match(page.text(), /部署侧托管（本次不变更）memory_api.kv_store/);
  assert.equal(page.button('预览变更').props.disabled, true);
  const alerts = () => page.all('p').filter(p => p.props.role === 'alert').map(label);
  assert.deepEqual(alerts(), []);
  await page.click(formTab);
  assert.equal(page.all('textarea').length, 1);
  assert.deepEqual(alerts(), ['请先为未匹配的模型选择模板。']);
  await page.change(page.all('select').find(s => label(s).includes('请选择')), 'e');
  assert.deepEqual(alerts(), []);
  assert.equal(page.button('预览变更').props.disabled, true);
  await page.click('导出托管配置');
  assert.deepEqual(alerts(), ['请先确认保留部署侧托管项。']);
  await act(async () => page.all('input').find(i => i.props.type === 'checkbox').props.onChange({ target: { checked: true } }));
  assert.deepEqual(alerts(), []);
  assert.equal(page.button('预览变更').props.disabled, false);
  await page.change(page.all('select').find(s => s.props.value === 'YAML'), 'JSON');
  let output;
  t.mock.method(URL, 'createObjectURL', blob => { output = blob; return 'blob:test'; });
  document.createElement = () => ({ click() {} });
  t.after(() => { delete document.createElement; });
  await page.click('导出托管配置');
  const saved = await output.text();
  assert.doesNotMatch(saved, /plaintext|api_key|kv_store/);
  assert.equal(JSON.parse(saved).memory_api.globals.embedder_template_id, 'e');
  await page.click(formTab);
  assert.equal(page.all('input')[0].props.value, '16');
  assert.equal(page.writes.length, 0);
  await page.submit();
  assert.deepEqual(page.writes[0].change, { expected_revision: 1, dry_run: true,
    spec: { max_concurrent: 16, embedder_template_id: 'e' }, advanced: { rerank_enabled: false } });
});

test('表单改动转原生 JSON，错误路径逐项展示并保留草稿', async t => {
  const paths = ['memory_api.globals.typo', 'memory_api.retriever.unknown'];
  const page = await mount(t, { parsed: { error: { code: 'UNSUPPORTED_MEMORY_CONFIG_PATHS', paths } } });
  await page.change(page.all('input')[0], '21');
  await page.click(nativeTab);
  await page.change(page.all('select').find(s => s.props.value === 'YAML'), 'JSON');
  const editor = page.all('textarea')[0];
  assert.equal(JSON.parse(editor.props.value).memory_api.security.default.params.workload_guard.params.max_concurrent, 21);
  const json = '{"memory_api":{"globals":{"typo":true},"retriever":{"unknown":1}}}';
  await page.change(editor, json);
  await page.click('预览变更');
  for (const path of paths) assert.ok(page.text().includes(path));
  assert.equal(editor.props.value, json);
  assert.equal(page.writes.length, 0);
});

test('两类模板任意非零引用都先弹出明细，按需加载具体对象，支持详情和失败兜底跳转', async t => {
  const { MemoryRouter, useLocation } = await server.ssrLoadModule('react-router-dom');
  const { ModelReferences } = await server.ssrLoadModule('/src/pages/templates/ModelReferences.tsx');
  const cluster = { cluster_id: 'uuid-1', cluster_name: 'swarm', target_type: 'cluster', target_key: 'uuid-1' };
  const pod = { ...cluster, cluster_id: 'uuid-2', cluster_name: 'other', target_type: 'pod', target_key: 'memory-0' };
  const items = [
    { template_id: 'a', template_name: '问答助手', template_ref: { default_model: ['e'] } },
    { template_id: 'b', template_name: '文档检索', template_ref: { embedding_model: ['e'] } },
    { template_id: 'c', template_name: '无关模板', template_ref: { embedding_model: ['other'] } },
  ];
  let view, location, respond;
  const fetch = t.mock.method(globalThis, 'fetch', () => new Promise(resolve => { respond = resolve; }));
  function Probe() { location = useLocation(); return null; }
  const click = text => act(async () => view.root.findAllByType('button').find(b => label(b) === text).props.onClick());
  async function render(kind, count, refs, failed = false) {
    const row = { template_id: 'e', template_name: 'one', memory_references: refs, reference_count: count };
    const requests = fetch.mock.callCount();
    await act(async () => {
      view = create(React.createElement(MemoryRouter, null, React.createElement(Probe),
        React.createElement(ModelReferences, { kind, row })));
    });
    const mounted = view;
    t.after(() => act(async () => mounted.unmount()));
    assert.equal(label(view.root), String(count));
    assert.equal(fetch.mock.callCount(), requests);
    if (!count) return assert.equal(view.root.findAllByType('button').length, 0);
    await click(String(count));
    assert.match(label(view.root), /引用明细/);
    if (count > refs.length) {
      assert.match(label(view.root), /正在加载引用/);
      await act(async () => respond(failed ? Response.json({}, { status: 500 })
        : Response.json({ code: 200, data: { items, total: items.length } })));
    } else {
      assert.equal(fetch.mock.callCount(), requests);
      assert.doesNotMatch(label(view.root), /Agent 模板/);
    }
    assert.equal(location.pathname, '/');
    assert.doesNotMatch(label(view.root), /uuid|无关模板|（0）/);
  }
  await render('model', 0, []);
  await render('model', 1, []);
  assert.match(label(view.root), /Agent 模板（1）问答助手/);
  assert.doesNotMatch(label(view.root), /集群记忆配置/);
  await click('问答助手');
  assert.equal(location.pathname, '/agent-templates/a');
  await render('embedding', 1, [cluster]);
  await click('swarm · 集群默认');
  assert.equal(location.pathname, '/instances/uuid-1/memory-service');
  await render('embedding', 2, [cluster]);
  assert.match(label(view.root), /Agent 模板（1）文档检索集群记忆配置（1）swarm · 集群默认/);
  await click('文档检索');
  assert.equal(location.pathname, '/agent-templates/b');
  await render('model', 2, [cluster, pod]);
  assert.match(label(view.root), /集群记忆配置（2）/);
  await click('other · memory-0');
  assert.equal(location.pathname, '/instances/uuid-2/memory-service');
  await render('model', 2, []);
  assert.match(label(view.root), /问答助手其他模板引用（1）/);
  await render('embedding', 2, [cluster], true);
  assert.match(label(view.root), /无法加载引用明细.*swarm · 集群默认/);
  await click('查看 Agent 模板列表');
  assert.match(location.search, /refType=embedding&refId=e/);
});

test('AgentMemory 与其他组件共用七列监控卡片，保留 CPU 和内存环，无管理跳转', async t => {
  const { InstanceDetailPanel } = await server.ssrLoadModule('/src/pages/instance/instanceDetailPanel/instanceDetailPanel.tsx');
  const pod = { name: 'memory-0', phase: 'Running', ready: true, restarts: 0,
    cpu: '250m', cpu_limit: '1', memory: '128Mi', memory_limit: '1Gi' };
  const components = [{ type: 'agentmemory', status: 'online', pods: [pod] }];
  let view;
  await act(async () => {
    view = create(React.createElement(InstanceDetailPanel, { instance: {}, componentStatus: { components } }));
  });
  t.after(() => act(async () => view.unmount()));
  assert.match(label(view.root), /AgentMemoryonline/);
  assert.doesNotMatch(label(view.root), /记忆配置/);
  const table = view.root.findByType('table');
  assert.deepEqual(table.findAllByType('th').map(label), ['Pod 名称', 'Ready', 'Pod 状态', '启动时间', 'CPU', '内存', '重启次数']);
  assert.equal(table.findAllByProps({ className: 'resource-meter__ring' }).length, 2);
});

test('仅被记忆配置引用的模板给出正确的禁用、删除和重新启用提示', async t => {
  const { MemoryRouter } = await server.ssrLoadModule('react-router-dom');
  const { EmbeddingTemplatesPage } = await server.ssrLoadModule('/src/pages/templates/EmbeddingTemplatesPage.tsx');
  const { ModelTemplatesPage } = await server.ssrLoadModule('/src/pages/templates/ModelTemplatesPage.tsx');
  const { useUiStore } = await server.ssrLoadModule('/src/stores/uiStore.ts');
  const latest = () => useUiStore.getState().toasts.at(-1).message;
  const row = { template_id: 'm', template_name: 'one', model_id: 'one', model_type: ['default'],
    model_provider: 'OpenAI', api_base: 'https://example.test/v1?version=1', enabled: true,
    reference_count: 1, memory_references: [{ cluster_id: 'c', target_type: 'cluster', target_key: 'c' }] };
  const writes = [];
  t.mock.method(globalThis, 'fetch', async (_, { method, body }) => {
    if (method === 'GET') return Response.json({ code: 200, data: { items: [row], total: 1 } });
    const { enabled } = JSON.parse(body);
    writes.push(enabled);
    return enabled ? Response.json({ detail: 'UNSUPPORTED_LLM_TEMPLATE' }, { status: 422 })
      : Response.json({ code: 200, data: { ...row, enabled } });
  });
  for (const Page of [EmbeddingTemplatesPage, ModelTemplatesPage]) {
    let view;
    await act(async () => { view = create(React.createElement(MemoryRouter, null, React.createElement(Page))); });
    t.after(() => act(async () => view.unmount()));
    const table = view.root.findByType('tbody');
    const toggle = () => act(async () => table.findByProps({ role: 'switch' }).props.onClick());
    await act(async () => table.findAllByType('button').find(b => label(b) === '删除').props.onClick());
    assert.match(latest(), /记忆配置.*删除/);
    assert.doesNotMatch(latest(), /Agent/);
    await toggle();
    if (Page === EmbeddingTemplatesPage) {
      assert.match(latest(), /记忆配置.*禁用/);
      assert.deepEqual(writes, []);
    } else {
      assert.deepEqual(writes, [false]);
      await toggle();
      assert.deepEqual(writes, [false, true]);
      assert.equal(latest(), i18n.t('memoryService.unsupportedLlm'));
      assert.equal(table.findByProps({ role: 'switch' }).props['aria-checked'], false);
    }
  }
});

test('向量模板列表展示新旧参数的维度，未填写时提示', async t => {
  const { MemoryRouter } = await server.ssrLoadModule('react-router-dom');
  const { EmbeddingTemplatesPage } = await server.ssrLoadModule('/src/pages/templates/EmbeddingTemplatesPage.tsx');
  const items = [{ dimensions: 1024 }, { dimension: 512 }, {}].map((parameters, i) => ({
    template_id: 'e' + i, template_name: 'embedding ' + i, model_provider: 'openai', model_id: 'model',
    api_base: 'https://example.test', enabled: true, reference_count: 0, parameters,
  }));
  t.mock.method(globalThis, 'fetch', async () => Response.json({ code: 200, data: { items, total: items.length } }));
  let view;
  await act(async () => {
    view = create(React.createElement(MemoryRouter, null, React.createElement(EmbeddingTemplatesPage)));
  });
  t.after(() => act(async () => view.unmount()));
  const index = view.root.findAllByType('th').findIndex(th => label(th) === '维度');
  assert.ok(index >= 0);
  const rows = view.root.findByType('tbody').findAllByType('tr');
  assert.deepEqual(rows.map(row => label(row.findAllByType('td')[index])), ['1024', '512', '未填写']);
});

test('新增需重启字段和布尔开关由 Schema 驱动，跨 Tab 与表单、JSON、YAML 往返保留显式值', async t => {
  const properties = { ...schema.properties,
    result_floor: { ...basic, label: localized('最少结果'), unit: localized('条'), minimum: 0, maximum: 10,
      apply: 'restart_required', native_path: 'memory_api.retriever.default.params.min_results' },
  };
  const preview = { diff: [{ target_type: 'cluster', target_key: 'c', changes: [
    { field: 'log_level', action: 'reset', before: 'DEBUG', after: 'INFO' },
    { field: 'result_floor', action: 'added', before: null, after: 3 },
  ] }] };
  const profiles = [{ ...state.profiles[0], spec: { log_level: 'DEBUG' } }];
  const page = await mount(t, { report: { schema: { ...schema, properties }, profiles }, preview });
  assert.match(page.text(), /运行配置.*最少结果需重启≥ 0 ≤ 10 条/);
  assert.doesNotMatch(page.field('最少结果').parent.parent.props.className, /lg:grid-cols-3/);
  assert.equal(page.all('fieldset').length, 1);
  assert.doesNotMatch(page.text(), /热生效|默认值 —/);
  await page.click(nativeTab);
  const yaml = 'memory_api: {retriever: {default: {params: {min_results: 3, over_fetch_floor: 60}}}}';
  await page.change(page.all('textarea')[0], yaml);
  await page.click('实例与灰度');
  await page.click('配置管理');
  assert.equal(page.all('textarea')[0].props.value, yaml);
  await page.click(formTab);
  assert.equal(page.all('input').find(i => i.props['aria-label'] === '最少结果').props.value, '3');
  const toggle = page.all('button').find(b => b.props.role === 'switch');
  assert.equal(toggle.props['aria-checked'], true);
  await act(async () => toggle.props.onClick());
  await page.click(nativeTab);
  const format = page.all('select').find(s => s.props.value === 'YAML');
  await page.change(format, 'JSON');
  const expected = { memory_api: { retriever: { default: { params: { min_results: 3, over_fetch_floor: 60 } } },
    globals: { auto_extract: false } } };
  assert.deepEqual(JSON.parse(page.all('textarea')[0].props.value), expected);
  await page.change(format, 'YAML');
  const { readNative } = await server.ssrLoadModule('/src/pages/instance/memoryNative.ts');
  assert.deepEqual(readNative(page.all('textarea')[0].props.value), expected);
  await page.click(formTab);
  assert.equal(page.parses.length, 0);
  await page.submit();
  assert.deepEqual(page.writes[0].change, { dry_run: true, expected_revision: 1,
    spec: { result_floor: 3, auto_extract: false }, advanced: { over_fetch_floor: 60 } });
  assert.match(page.text(), /日志级别 · DEBUG → INFO（恢复默认）.*最少结果 · — → 3（新增）/);
});

test('轮询失败保留编辑中的 YAML，刷新成功后才允许预览', async t => {
  let poll;
  t.mock.method(window, 'setInterval', fn => { poll = fn; });
  const page = await mount(t);
  await page.click(nativeTab);
  const text = 'memory_api: {globals: {rerank_enabled: true}}';
  await page.change(page.all('textarea')[0], text);
  await page.click('发布历史');
  fetch.mock.mockImplementationOnce(async () => Response.json({ detail: 'Unavailable' }, { status: 503 }));
  await act(poll);
  assert.equal(page.all('textarea')[0].props.value, text);
  assert.match(page.text(), /刷新失败/);
  assert.equal(page.button('预览变更').props.disabled, true);
  assert.equal(page.button('恢复历史配置声明').props.disabled, true);
  await page.click('刷新');
  assert.equal(page.all('textarea')[0].props.value, text);
  assert.equal(page.button('预览变更').props.disabled, false);
});

test('混跑和缺副本可用缓存编辑，未缓存时保留已有声明并允许编辑原生草稿，均暂停发布', async t => {
  const report = { schema_consistent: false, schema_source: 'cache', schema_reason: 'mixed_versions', publish_allowed: false };
  const page = await mount(t, { report });
  assert.match(page.text(), /版本混跑，暂停手工发布/);
  await page.change(page.all('input')[0], '22');
  await page.click(nativeTab);
  assert.match(page.all('textarea')[0].props.value, /max_concurrent: 22/);
  report.schema_reason = 'missing_replicas';
  await page.click('刷新');
  assert.match(page.text(), /部分副本缺失/);
  assert.equal(page.button('预览变更').props.disabled, true);
  Object.assign(report, { schema_source: 'none', schema: null, schema_hash: null });
  await page.click('刷新');
  assert.match(page.text(), /暂无缓存.*现有声明（只读）.*max_concurrent: 8/);
  assert.match(page.all('textarea')[0].props.value, /max_concurrent: 22/);
  assert.equal(page.button(formTab).props.disabled, true);
  await page.change(page.all('textarea')[0], 'memory_api: {logging: {level: INFO}}');
  assert.equal(page.button('预览变更').props.disabled, true);
  await page.click('发布历史');
  assert.equal(page.button('恢复历史配置声明').props.disabled, true);
  Object.assign(report, state);
  await page.click('刷新');
  assert.equal(page.all('textarea')[0].props.value, 'memory_api: {logging: {level: INFO}}');
  assert.equal(page.button('预览变更').props.disabled, false);
  assert.deepEqual(page.writes, []);
});

test('未托管的非默认值带具体路径与处理说明，浏览器不改写默认段', async t => {
  const path = 'memory_api.globals.embedder_dim';
  const page = await mount(t, { parsed: { error: { code: 'UNSUPPORTED_MEMORY_CONFIG_PATHS', paths: [path],
    reasons: { [path]: 'custom_unmanaged' } } } });
  await page.click(nativeTab);
  await page.change(page.all('textarea')[0], 'memory_api: {embedder: {default: hashing}, globals: {embedder_dim: 128}}');
  await page.click('预览变更');
  assert.deepEqual(page.parses[0].memory_api, { embedder: { default: 'hashing' }, globals: { embedder_dim: 128 } });
  assert.match(page.text(), /memory_api.globals.embedder_dim · 自定义未托管配置，请保留在部署侧/);
  assert.deepEqual(page.writes, []);
});

test('配套仓完整 EE 示例经浏览器解析保留默认值，部署段仅发路径', async t => {
  const root = process.env.AGENT_MEMORY_ROOT || join(process.cwd(), '../../../../agent-memory');
  const file = join(root, 'docker/jiuwenswarm-ee/config.example.yml');
  if (!existsSync(file)) return t.skip('设置 AGENT_MEMORY_ROOT 可运行跨仓契约测试');
  const content = readFileSync(file, 'utf8');
  const { parsePayload, readNative } = await server.ssrLoadModule('/src/pages/instance/memoryNative.ts');
  const original = readNative(content);
  const expected = structuredClone(original);
  const deployment_paths = ['kv_store', 'markdown_store', 'audit', 'shadow_index', 'store_manager'].map(k => {
    expected.memory_api[k] = null;
    return 'memory_api.' + k;
  });
  const cleaned = JSON.parse(parsePayload(content, { ...schema, deployment_paths }));
  assert.deepEqual(cleaned, expected);
  assert.equal(cleaned.memory_api.globals.embedder_dim, 64);
  assert.equal(cleaned.memory_api.retriever.default.params.recall_max, 100);
});
