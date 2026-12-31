import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { createServer } from 'vite';

const server = await createServer({
  appType: 'custom', configFile: false, server: { middlewareMode: true, ws: false },
});
after(() => server.close());
const {
  AGENT_SLASH_COMMAND_CATALOG,
  readAgentSlashCommands,
  applyAgentSlashCommands,
  getAgentSlashCommandCheckState,
  toggleAgentSlashCommand,
  toggleAgentSlashCommandArg,
  formatAgentSlashCommandsSummary,
} = await server.ssrLoadModule('/src/utils/agentSlashCommands.ts');

const COMPACT = {
  name: 'compact',
  description_i18n: {
    zh: '压缩对话历史，保留摘要以节省上下文',
    en: 'Compress conversation history into a summary to save context space',
  },
  args: [],
};
// 批次二 /mcp 的预期元数据形态，用于提前覆盖命令 + 参数级联语义。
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
const PLAN = {
  name: 'plan',
  description_i18n: {
    zh: '切换计划模式（只读规划 → 审批 → 执行）',
    en: 'Toggle plan mode (read-only planning → approval → execution)',
  },
  args: [],
};
const TEST_CATALOG = [COMPACT, MCP];

test('catalog offers compact, mcp and plan with user-facing descriptions and arguments', () => {
  assert.deepEqual(AGENT_SLASH_COMMAND_CATALOG, [COMPACT, MCP, PLAN]);
});

test('a present plan key reads as enabled and writes without arguments', () => {
  assert.deepEqual(readAgentSlashCommands({ slash_commands: { plan: [] } }), { plan: [] });
  assert.deepEqual(
    applyAgentSlashCommands({ other_setting: true }, { plan: [] }),
    { other_setting: true, slash_commands: { plan: [] } },
  );
});

test('default catalog reads and writes mcp argument selection', () => {
  assert.deepEqual(
    readAgentSlashCommands({ slash_commands: { mcp: ['show', 'list', 'list_tools'] } }),
    { mcp: ['list', 'show'] },
  );
  assert.deepEqual(
    applyAgentSlashCommands({ other_setting: true }, { compact: [], mcp: ['show'] }),
    { other_setting: true, slash_commands: { compact: [], mcp: ['show'] } },
  );
});

test('missing, empty or malformed slash_commands all read as unchecked', () => {
  for (const data of [
    undefined, null, {}, { other_setting: true },
    { slash_commands: {} }, { slash_commands: [] }, { slash_commands: 'text' },
    { slash_commands: null }, { slash_commands: 1 },
  ]) {
    assert.deepEqual(readAgentSlashCommands(data), {});
    assert.deepEqual(readAgentSlashCommands(data, TEST_CATALOG), {});
  }
});

test('a present compact key reads as enabled and normalizes its value to []', () => {
  assert.deepEqual(readAgentSlashCommands({ slash_commands: { compact: [] } }), { compact: [] });
  assert.deepEqual(readAgentSlashCommands({ slash_commands: { compact: ['legacy'] } }), { compact: [] });
});

test('reading argument commands keeps only catalog arguments in catalog order', () => {
  assert.deepEqual(
    readAgentSlashCommands(
      { slash_commands: { mcp: ['show', 'list', 'list_tools', 'bogus', 'show'], compact: [] } },
      TEST_CATALOG,
    ),
    { compact: [], mcp: ['list', 'show'] },
  );
  assert.deepEqual(readAgentSlashCommands({ slash_commands: { mcp: [] } }, TEST_CATALOG), {});
  assert.deepEqual(readAgentSlashCommands({ slash_commands: { mcp: ['list_tools'] } }, TEST_CATALOG), {});
  assert.deepEqual(readAgentSlashCommands({ slash_commands: { mcp: 'list' } }, TEST_CATALOG), {});
});

test('checking compact writes an empty argument list and keeps unknown data keys', () => {
  const data = { other_setting: { keep: true }, upload_local_skill: true };
  const next = applyAgentSlashCommands(data, { compact: [] });
  assert.deepEqual(next, { ...data, slash_commands: { compact: [] } });
  assert.deepEqual(data, { other_setting: { keep: true }, upload_local_skill: true });
});

test('unchecking compact removes the slash_commands key and keeps unknown data keys', () => {
  const data = { slash_commands: { compact: [] }, other_setting: { keep: true } };
  const next = applyAgentSlashCommands(data, {});
  assert.deepEqual(next, { other_setting: { keep: true } });
  assert.deepEqual(data, { slash_commands: { compact: [] }, other_setting: { keep: true } });
});

test('payload is rebuilt from the selection, not merged with stale command keys', () => {
  const next = applyAgentSlashCommands({ slash_commands: { mcp: ['list'] } }, { compact: [] });
  assert.deepEqual(next.slash_commands, { compact: [] });
});

test('partial argument selections are saved and empty argument commands are omitted', () => {
  const data = { other_setting: true };
  assert.deepEqual(
    applyAgentSlashCommands(data, { compact: [], mcp: ['show'] }, TEST_CATALOG),
    { other_setting: true, slash_commands: { compact: [], mcp: ['show'] } },
  );
  assert.deepEqual(
    applyAgentSlashCommands(data, { compact: [], mcp: ['show', 'list', 'list_tools', 'bogus'] }, TEST_CATALOG),
    { other_setting: true, slash_commands: { compact: [], mcp: ['list', 'show'] } },
  );
  assert.deepEqual(
    applyAgentSlashCommands({ slash_commands: { compact: [] } }, { compact: [], mcp: [] }, TEST_CATALOG),
    { slash_commands: { compact: [] } },
  );
  assert.deepEqual(
    applyAgentSlashCommands(data, { mcp: [], unknown: ['list'] }, TEST_CATALOG),
    { other_setting: true },
  );
});

test('command check state reflects unchecked, partial (indeterminate) and checked arguments', () => {
  assert.equal(getAgentSlashCommandCheckState(COMPACT, {}), 'unchecked');
  assert.equal(getAgentSlashCommandCheckState(COMPACT, { compact: [] }), 'checked');
  assert.equal(getAgentSlashCommandCheckState(MCP, {}), 'unchecked');
  assert.equal(getAgentSlashCommandCheckState(MCP, { mcp: ['list'] }), 'indeterminate');
  assert.equal(getAgentSlashCommandCheckState(MCP, { mcp: ['list', 'show'] }), 'checked');
  assert.equal(getAgentSlashCommandCheckState(MCP, { mcp: [] }), 'unchecked');
});

test('clicking a command checkbox selects all arguments from unchecked or partial, and clears from checked', () => {
  assert.deepEqual(toggleAgentSlashCommand({}, COMPACT), { compact: [] });
  assert.deepEqual(toggleAgentSlashCommand({ compact: [] }, COMPACT), {});
  assert.deepEqual(toggleAgentSlashCommand({}, MCP), { mcp: ['list', 'show'] });
  assert.deepEqual(toggleAgentSlashCommand({ mcp: ['show'] }, MCP), { mcp: ['list', 'show'] });
  assert.deepEqual(toggleAgentSlashCommand({ mcp: ['list', 'show'] }, MCP), {});
});

test('toggling arguments cascades unchecked -> partial -> checked -> key removed without mutating input', () => {
  const initial = {};
  const one = toggleAgentSlashCommandArg(initial, MCP, 'show');
  assert.deepEqual(one, { mcp: ['show'] });
  assert.deepEqual(initial, {});

  const two = toggleAgentSlashCommandArg(one, MCP, 'list');
  assert.deepEqual(two, { mcp: ['list', 'show'] });
  assert.equal(getAgentSlashCommandCheckState(MCP, two), 'checked');

  const partial = toggleAgentSlashCommandArg(two, MCP, 'list');
  assert.deepEqual(partial, { mcp: ['show'] });
  assert.equal(getAgentSlashCommandCheckState(MCP, partial), 'indeterminate');

  assert.deepEqual(toggleAgentSlashCommandArg(partial, MCP, 'show'), {});
  assert.deepEqual(toggleAgentSlashCommandArg({ mcp: ['list'] }, MCP, 'list_tools'), { mcp: ['list'] });
  assert.deepEqual(toggleAgentSlashCommandArg({ compact: [] }, COMPACT, 'list'), { compact: [] });
});

test('trigger summary shows enabled commands with their selected arguments', () => {
  assert.equal(formatAgentSlashCommandsSummary({}, TEST_CATALOG), '');
  assert.equal(formatAgentSlashCommandsSummary({ compact: [] }, TEST_CATALOG), '/compact');
  assert.equal(formatAgentSlashCommandsSummary({ mcp: ['list'] }, TEST_CATALOG), '/mcp (list)');
  assert.equal(
    formatAgentSlashCommandsSummary({ compact: [], mcp: ['list', 'show'] }, TEST_CATALOG),
    '/compact, /mcp (list, show)',
  );
});
