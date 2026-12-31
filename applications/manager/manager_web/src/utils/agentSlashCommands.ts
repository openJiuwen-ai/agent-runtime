// 可勾选斜杠命令清单。与 manager_server 后端清单 AGENT_SLASH_COMMAND_CATALOG
// （template_schemas.py）保持一致。
// description_i18n 与用户面 Gateway BUILTIN_COMMANDS_META 保持一致，界面按当前语言展示，
// 避免管理面与用户面命令解释漂移。
export interface AgentSlashCommandI18nText {
  zh: string;
  en: string;
}

export interface AgentSlashCommandArg {
  name: string;
  description_i18n: AgentSlashCommandI18nText;
}

export interface AgentSlashCommandDefinition {
  name: string;
  description_i18n: AgentSlashCommandI18nText;
  args: readonly AgentSlashCommandArg[];
}

export const AGENT_SLASH_COMMAND_CATALOG: readonly AgentSlashCommandDefinition[] = [
  {
    name: 'compact',
    description_i18n: {
      zh: '压缩对话历史，保留摘要以节省上下文',
      en: 'Compress conversation history into a summary to save context space',
    },
    args: [],
  },
  {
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
  },
  {
    name: 'plan',
    description_i18n: {
      zh: '切换计划模式（只读规划 → 审批 → 执行）',
      en: 'Toggle plan mode (read-only planning → approval → execution)',
    },
    args: [],
  },
];

/** 键出现即启用；值为已勾选的参数名（无参数命令为空数组）。 */
export type AgentSlashCommandSelection = Record<string, string[]>;

export type AgentSlashCommandCheckState = 'unchecked' | 'indeterminate' | 'checked';

const DEFAULT_COMMAND_CATALOG: readonly AgentSlashCommandDefinition[] = AGENT_SLASH_COMMAND_CATALOG;

function hasOwn(record: object, key: string): boolean {
  return Object.prototype.hasOwnProperty.call(record, key);
}

// 读取语义：缺失、空对象或非对象一律按全未勾选；键出现即启用。
// 有参数命令只保留清单内参数并按清单顺序规范化；规范化后没有参数则视为未勾选。
export function readAgentSlashCommands(
  data: Record<string, unknown> | null | undefined,
  catalog: readonly AgentSlashCommandDefinition[] = DEFAULT_COMMAND_CATALOG,
): AgentSlashCommandSelection {
  const raw = data?.slash_commands;
  const commands = raw !== null && typeof raw === 'object' && !Array.isArray(raw)
    ? (raw as Record<string, unknown>)
    : {};
  const selection: AgentSlashCommandSelection = {};
  for (const command of catalog) {
    if (!hasOwn(commands, command.name)) continue;
    if (command.args.length === 0) {
      selection[command.name] = [];
      continue;
    }
    const rawArgs = commands[command.name];
    if (!Array.isArray(rawArgs)) continue;
    const selected = new Set(rawArgs.filter((arg): arg is string => typeof arg === 'string'));
    const ordered = command.args.map((arg) => arg.name).filter((name) => selected.has(name));
    if (ordered.length > 0) selection[command.name] = ordered;
  }
  return selection;
}

// 保存 payload：只根据清单与当前勾选重建；无参数命令写 []，有参数命令至少保留一个参数，
// 全部取消后删键；全部未勾选删除 slash_commands 键。保留 data 里的其他未知键。
export function applyAgentSlashCommands(
  data: Record<string, unknown>,
  selection: AgentSlashCommandSelection,
  catalog: readonly AgentSlashCommandDefinition[] = DEFAULT_COMMAND_CATALOG,
): Record<string, unknown> {
  const next = { ...data };
  const commands: Record<string, string[]> = {};
  for (const command of catalog) {
    if (!hasOwn(selection, command.name)) continue;
    if (command.args.length === 0) {
      commands[command.name] = [];
      continue;
    }
    const selected = new Set(selection[command.name]);
    const ordered = command.args.map((arg) => arg.name).filter((name) => selected.has(name));
    if (ordered.length > 0) commands[command.name] = ordered;
  }
  if (Object.keys(commands).length > 0) next.slash_commands = commands;
  else delete next.slash_commands;
  return next;
}

export function getAgentSlashCommandCheckState(
  command: AgentSlashCommandDefinition,
  selection: AgentSlashCommandSelection,
): AgentSlashCommandCheckState {
  if (!hasOwn(selection, command.name)) return 'unchecked';
  if (command.args.length === 0) return 'checked';
  const selected = new Set(selection[command.name]);
  const count = command.args.filter((arg) => selected.has(arg.name)).length;
  if (count === 0) return 'unchecked';
  if (count === command.args.length) return 'checked';
  return 'indeterminate';
}

// 点击命令复选框：未选/半选 -> 全选该命令全部参数（无参命令写 []）；全选 -> 取消并删键。
export function toggleAgentSlashCommand(
  selection: AgentSlashCommandSelection,
  command: AgentSlashCommandDefinition,
): AgentSlashCommandSelection {
  const state = getAgentSlashCommandCheckState(command, selection);
  const next = { ...selection };
  if (state === 'checked') delete next[command.name];
  else next[command.name] = command.args.map((arg) => arg.name);
  return next;
}

// 勾选参数：无 -> 部分（indeterminate）-> 全部（checked）；全部取消后删除命令键。
export function toggleAgentSlashCommandArg(
  selection: AgentSlashCommandSelection,
  command: AgentSlashCommandDefinition,
  argName: string,
): AgentSlashCommandSelection {
  if (!command.args.some((arg) => arg.name === argName)) return selection;
  const selected = new Set(selection[command.name] ?? []);
  if (selected.has(argName)) selected.delete(argName);
  else selected.add(argName);
  const ordered = command.args.map((arg) => arg.name).filter((name) => selected.has(name));
  const next = { ...selection };
  if (ordered.length === 0) delete next[command.name];
  else next[command.name] = ordered;
  return next;
}

export function formatAgentSlashCommandsSummary(
  selection: AgentSlashCommandSelection,
  catalog: readonly AgentSlashCommandDefinition[] = DEFAULT_COMMAND_CATALOG,
): string {
  return catalog.flatMap((command) => {
    if (!hasOwn(selection, command.name)) return [];
    if (command.args.length === 0) return [`/${command.name}`];
    const selected = new Set(selection[command.name]);
    const args = command.args.map((arg) => arg.name).filter((name) => selected.has(name));
    return args.length > 0 ? [`/${command.name} (${args.join(', ')})`] : [];
  }).join(', ');
}
