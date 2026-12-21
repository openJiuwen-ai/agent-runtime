---
id: F_20261221_1605_enterprise-web-mcp-admin
title: 企业版 Web /mcp 命令管理面配置（批次二）
type: F
author: hanxinyang
author_email: xyhan226@163.com
modules: [manager]
files:
  - applications/manager/manager_server/src/manager_server/schemas/template_schemas.py
  - applications/manager/manager_server/tests/unit_tests/manager/test_agent_template_slash_commands.py
  - applications/manager/manager_web/src/utils/agentSlashCommands.ts
  - applications/manager/manager_web/tests/agentSlashCommands.test.mjs
designs: []
design_note: 无独立 D：按需求实施。
---

# 企业版 Web /mcp 命令管理面配置（批次二）

## 改动内容

- `manager_server`（`template_schemas.py`）：`AGENT_SLASH_COMMAND_CATALOG` 增加 `mcp`（可勾选参数 `list`、`show`）；`_validate_agent_slash_commands` 新增“有参数命令至少勾选一个参数”的校验，继续拒绝未知命令/参数、非列表/非字符串、`list_tools` 与清单外参数。
- `manager_web`（`agentSlashCommands.ts`）：前端可勾选清单增加 `/mcp` 及 `list`、`show` 参数定义与中英文说明，与用户面 `BUILTIN_COMMANDS_META` 文案保持一致；`AgentSlashCommandSelect` 已有的命令/参数级联勾选与摘要展示直接支持 `/mcp`，无需改交互结构。
- 测试：后端覆盖 `mcp` 参数组合（`list`、`show`、全选）往返与保存校验、清单内容断言、非法输入 422；前端测试更新实际清单断言，并覆盖默认清单下 `mcp` 参数读写与规范化。
