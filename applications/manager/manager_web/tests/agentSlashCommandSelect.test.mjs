import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import React from 'react';
import { act, create } from 'react-test-renderer';
import { createInstance } from 'i18next';
import { I18nextProvider } from 'react-i18next';
import { createServer } from 'vite';

import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const globals = ['window', 'document', 'localStorage'];
const originals = new Map(globals.map((key) => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
globalThis.window = {
  innerHeight: 900,
  innerWidth: 1280,
  addEventListener() {},
  removeEventListener() {},
};
globalThis.document = {
  addEventListener() {},
  removeEventListener() {},
  documentElement: { lang: '' },
};
globalThis.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };

const cacheDir = await mkdtemp(join(tmpdir(), 'agent-slash-command-select-test-'));
const server = await createServer({
  cacheDir,
  optimizeDeps: { noDiscovery: true, include: [] },
  configFile: false,
  esbuild: { jsx: 'automatic' },
  server: { middlewareMode: true, hmr: false, ws: false },
  appType: 'custom',
});

const RESOURCES = {
  zh: {
    translation: {
      policies: { templateRef: { none: '不选择' } },
      agentTemplate: { slashCommandArgs: '可用参数', slashCommandToggleArgs: '展开或收起参数' },
    },
  },
  en: {
    translation: {
      policies: { templateRef: { none: 'None' } },
      agentTemplate: { slashCommandArgs: 'Available arguments', slashCommandToggleArgs: 'Expand or collapse arguments' },
    },
  },
};

const COMPACT = {
  name: 'compact',
  description_i18n: {
    zh: '压缩对话历史，保留摘要以节省上下文',
    en: 'Compress conversation history into a summary to save context space',
  },
  args: [],
};
const MCP = {
  name: 'mcp',
  description_i18n: {
    zh: '查看当前会话的 MCP 列表、启用状态与工具详情',
    en: 'View MCP servers in the current session, their enabled state, and tool details',
  },
  args: [
    {
      name: 'list',
      description_i18n: {
        zh: '查看当前会话全部可见的 MCP 列表（包含未启用项）',
        en: 'List all MCP servers visible in the current session, including disabled ones',
      },
    },
    {
      name: 'show',
      description_i18n: {
        zh: '查看已启用的 MCP；指定名称时查看详情与工具',
        en: 'View enabled MCP servers; specify a name for details and tools',
      },
    },
  ],
};
const CATALOG = [COMPACT, MCP];

const text = (node) => (typeof node === 'string' ? node : (node.children ?? []).map(text).join(''));
const byTestId = (renderer, id) => renderer.root.findAll((node) => node.props['data-testid'] === id);
const one = (renderer, id) => {
  const matches = byTestId(renderer, id);
  assert.equal(matches.length, 1, `expected one node for data-testid=${id}, got ${matches.length}`);
  return matches[0];
};
const click = async (node) => {
  await act(async () => node.props.onClick());
};

try {
  const { AgentSlashCommandSelect } = await server.ssrLoadModule('/src/components/AgentSlashCommandSelect.tsx');

  function Harness({ initialValue, catalog, onChange }) {
    const [value, setValue] = React.useState(initialValue);
    return React.createElement(AgentSlashCommandSelect, {
      label: '斜杠命令',
      catalog,
      value,
      onChange: (next) => {
        onChange(next);
        setValue(next);
      },
    });
  }

  async function mount(t, { initialValue = {}, catalog = CATALOG, lng = 'zh' } = {}) {
    const i18n = createInstance();
    await i18n.init({ lng, resources: RESOURCES, interpolation: { escapeValue: false } });
    const changes = [];
    let renderer;
    await act(async () => {
      renderer = create(React.createElement(
        I18nextProvider,
        { i18n },
        React.createElement(Harness, {
          initialValue,
          catalog,
          onChange: (next) => changes.push(next),
        }),
      ));
    });
    t.after(async () => { await act(async () => renderer.unmount()); });
    return { renderer, changes, i18n };
  }

  test('trigger summary and no-argument command rows toggle selection', async (t) => {
    const { renderer, changes } = await mount(t);
    const trigger = one(renderer, 'agent-slash-commands-trigger');
    assert.match(text(trigger), /不选择/);
    assert.equal(trigger.props['aria-expanded'], false);

    await click(trigger);
    assert.equal(one(renderer, 'agent-slash-commands-trigger').props['aria-expanded'], true);
    assert.match(text(one(renderer, 'slash-command-row-compact')), /压缩对话历史，保留摘要以节省上下文/);

    await click(one(renderer, 'slash-command-row-compact'));
    assert.deepEqual(changes.at(-1), { compact: [] });
    assert.match(text(one(renderer, 'agent-slash-commands-trigger')), /\/compact/);

    await click(one(renderer, 'slash-command-checkbox-compact'));
    assert.deepEqual(changes.at(-1), {});
    assert.match(text(one(renderer, 'agent-slash-commands-trigger')), /不选择/);
  });

  test('argument commands only toggle selection from the checkbox; row and arrow only expand/collapse', async (t) => {
    const { renderer, changes } = await mount(t, { initialValue: { mcp: ['list'] } });
    const checkbox = () => one(renderer, 'slash-command-checkbox-mcp');

    assert.equal(checkbox().props['aria-checked'], 'mixed');
    assert.equal(checkbox().findAllByProps({ 'data-state': 'indeterminate' }).length, 1);
    assert.equal(byTestId(renderer, 'slash-command-args-mcp').length, 0);

    let count = changes.length;
    await click(checkbox());
    assert.deepEqual(changes.at(-1), { mcp: ['list', 'show'] });
    assert.equal(checkbox().props['aria-checked'], true);
    assert.equal(byTestId(renderer, 'slash-command-args-mcp').length, 0, 'checkbox click must not expand arguments');

    count = changes.length;
    await click(one(renderer, 'slash-command-row-mcp'));
    assert.equal(changes.length, count, 'row click must not change selection');
    assert.equal(byTestId(renderer, 'slash-command-args-mcp').length, 1);
    assert.equal(one(renderer, 'slash-command-arg-mcp-list').props['aria-checked'], true);
    assert.equal(one(renderer, 'slash-command-arg-mcp-show').props['aria-checked'], true);

    await click(one(renderer, 'slash-command-arg-mcp-list'));
    assert.deepEqual(changes.at(-1), { mcp: ['show'] });
    assert.equal(checkbox().props['aria-checked'], 'mixed');
    assert.equal(byTestId(renderer, 'slash-command-args-mcp').length, 1, 'arg click must keep arguments expanded');
    assert.match(text(one(renderer, 'slash-command-row-mcp')), /1\/2/);

    count = changes.length;
    await click(one(renderer, 'slash-command-row-mcp'));
    assert.equal(changes.length, count);
    assert.equal(byTestId(renderer, 'slash-command-args-mcp').length, 0);
    await click(one(renderer, 'slash-command-expand-mcp'));
    assert.equal(changes.length, count, 'arrow click must not change selection');
    assert.equal(byTestId(renderer, 'slash-command-args-mcp').length, 1);

    await click(checkbox());
    assert.deepEqual(changes.at(-1), { mcp: ['list', 'show'] });
    assert.equal(byTestId(renderer, 'slash-command-args-mcp').length, 1, 'checkbox click must not collapse arguments');
    await click(one(renderer, 'slash-command-arg-mcp-list'));
    await click(one(renderer, 'slash-command-arg-mcp-show'));
    assert.deepEqual(changes.at(-1), {});
    assert.equal(checkbox().props['aria-checked'], false);
    assert.equal(byTestId(renderer, 'slash-command-args-mcp').length, 1);
  });

  test('command descriptions follow the active language and match the user-facing copy', async (t) => {
    const { renderer, i18n } = await mount(t, { lng: 'zh' });
    assert.match(text(one(renderer, 'slash-command-row-compact')), /压缩对话历史，保留摘要以节省上下文/);
    assert.match(text(one(renderer, 'slash-command-row-mcp')), /查看当前会话的 MCP 列表、启用状态与工具详情/);

    await act(async () => { await i18n.changeLanguage('en'); });
    assert.match(text(one(renderer, 'slash-command-row-compact')), /Compress conversation history into a summary to save context space/);
    assert.match(text(one(renderer, 'slash-command-row-mcp')), /View MCP servers in the current session, their enabled state, and tool details/);
    assert.match(text(one(renderer, 'agent-slash-commands-trigger')), /None/);
  });
} finally {
  await server.close();
  await rm(cacheDir, { recursive: true, force: true });
  for (const [key, descriptor] of originals) {
    if (descriptor) Object.defineProperty(globalThis, key, descriptor);
    else delete globalThis[key];
  }
}
