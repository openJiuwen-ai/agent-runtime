---
id: F_20261216_1257_enterprise-web-compact-admin
title: 企业版 Web /compact 命令管理面配置（批次一）
type: F
author: hanxinyang
author_email: xyhan226@163.com
modules: [manager]
files:
  - applications/manager/manager_server/src/manager_server/schemas/template_schemas.py
  - applications/manager/manager_server/tests/unit_tests/manager/test_agent_template_slash_commands.py
  - applications/manager/manager_web/src/components/AgentCapabilityCards.css
  - applications/manager/manager_web/src/components/AgentSlashCommandSelect.tsx
  - applications/manager/manager_web/src/i18n/locales/en.json
  - applications/manager/manager_web/src/i18n/locales/zh.json
  - applications/manager/manager_web/src/pages/templates/AgentTemplateModal.tsx
  - applications/manager/manager_web/src/utils/agentSlashCommands.ts
  - applications/manager/manager_web/tests/agentSlashCommands.test.mjs
  - applications/manager/manager_web/tests/agentSlashCommandSelect.test.mjs
designs: []
design_note: 无独立 D：按需求实施。
---

# 企业版 Web /compact 命令管理面配置（批次一）

## 改动内容

- `manager_server`（`template_schemas.py`）：新增 `AGENT_SLASH_COMMAND_CATALOG = {"compact": ()}` 与 `_validate_agent_slash_commands`，挂入 `validate_agent_template_data`。模板创建/更新（POST/PATCH `/api/v1/agent-templates`）在请求体解析期校验 `slash_commands`：未知命令/参数、参数非列表或含非字符串、`list_tools`、清单外参数一律 422 拒绝；字段缺失按全未勾选；空对象合法；集群导入/导出复用同一校验入口。
- `manager_web`：`AgentTemplateModal.tsx` 新增「斜杠命令」区块（批次一仅 compact 开关，`optionalSelectedCount` 计入 `slash_compact`）；新增 `utils/agentSlashCommands.ts`（前端清单与 `readAgentSlashCommands` / `applyAgentSlashCommands`：勾选写 `{"compact": []}`，全未勾选删键，展开旧 data 保留未知键）。
- i18n：zh/en 的 `agentTemplate` 下新增 `slashCommands` / `slashCommandsHint` / `slashCompact` / `slashCompactHint`。
- 测试：`test_agent_template_slash_commands.py`（保存校验、往返、清空、存量与空对象、非法输入 422 等）、`agentSlashCommands.test.mjs`（前端清单读写）。

## UI 改造：斜杠命令改为可展开多选下拉（2026-12-17）

按用户确认的方案 B（行内缩进展开二级参数列表）与交互改造管理面配置 UI：

- `AgentSlashCommandSelect.tsx`：复用「扩展配置 · 可选」的 `.select` 触发器 + `.dropdown-menu-surface` 面板格式；所有命令放进同一下拉框，触发器展示当前选择摘要（无选择时显示「不选择」）。
- 交互语义：
  - 无参数命令（如 `/compact`）：整行或前方复选框点击都切换命令勾选。
  - 有参数命令（批次二 `/mcp` 等）：只有前方复选框切换命令勾选；点击命令行主体或右侧箭头只展开/收起参数列表，不改变勾选状态。命令复选框未选/半选（indeterminate）时点击变为全选全部参数，全选时点击取消并删键；参数逐个勾选，全部取消后删除命令键。
  - 部分选中参数时命令复选框显示 indeterminate 样式与 `已选/总数` 标记，保存为已选参数列表（如 `{"mcp": ["list"]}`）；无参数命令保存 `{"compact": []}`。
- `agentSlashCommands.ts`：前端清单改为带 `description_i18n` 与 `args` 的命令定义（当前仍仅 `compact`，与 `manager_server` 的 `AGENT_SLASH_COMMAND_CATALOG` 一致）；新增命令/参数状态、级联切换与摘要纯函数，`readAgentSlashCommands` / `applyAgentSlashCommands` 支持参数级读写与规范化。
- 文案对齐：命令解释改用用户面 Gateway `BUILTIN_COMMANDS_META.compact.description_i18n`（中英文逐字一致），界面按当前语言展示；原设计 4.6 中管理面独立的 `/compact` 文案与用户面不一致，按用户要求以用户面为准。移除旧 `slashCompact` / `slashCompactHint` 开关文案，新增 `slashCommandArgs` / `slashCommandToggleArgs`。
- `AgentTemplateModal.tsx`：表单状态由 `slash_compact` 布尔改为 `slash_commands` 选择对象；`optionalSelectedCount` 按已启用命令数计数；保存经 `applyAgentSlashCommands` 写回。
- 测试与验证：
  - `node --test tests/agentSlashCommands.test.mjs tests/agentSlashCommandSelect.test.mjs`：15 项通过，覆盖清单/读写/保存、参数级联与半选/全选/删键语义、仅复选框改勾选而整行与箭头只展开收起、中英文命令解释与用户面一致。
  - `node node_modules/typescript/bin/tsc --noEmit` 通过；`node node_modules/vite/bin/vite.js build` 构建通过。
  - 批次二加入 `/mcp` 时需同步前端命令定义（含 args 与 `description_i18n`）、`manager_server` 校验清单与 Gateway `BUILTIN_COMMANDS_META` / `WEB_COMMAND_ARGS`；组件与纯函数已用模拟 `mcp` 清单测试，无需再改交互结构。
