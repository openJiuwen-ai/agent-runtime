---
id: F_20261212_0242_swarmflow-agent-caps-required
title: Swarmflow 策略 Agent 上限必填与关系校验
type: F
author: taoliankuan123
author_email: 467460833@qq.com
modules: [manager]
files:
  - applications/manager/manager_server/src/manager_server/schemas/template_schemas.py
  - applications/manager/manager_server/tests/unit_tests/manager/test_team_swarmflow_policy.py
  - applications/manager/manager_web/src/pages/instance/instanceQuotaPanel/SwarmflowPolicyTab.tsx
  - applications/manager/manager_web/src/i18n/locales/zh.json
  - applications/manager/manager_web/src/i18n/locales/en.json
designs: []
design_note: 日常明确改动，经 jw-coding-flow 评估不命中 jw-design 触发条件（仅 manager 单模块、无跨模块数据形态变化、方案细节由需求直接给定），直接进入 jw-dev。
---

# Swarmflow 策略 Agent 上限必填与关系校验实施与决策归档

## 关联依据

- 设计：无独立设计（见 `design_note`）。
- spec：无既有 manager spec；`SwarmflowConfig` 取值契约变化（`agents_per_run`/`max_agents_total` 由可空改必填缺键兜底，新增关系校验）以本文档为记录位置。
- 日期：2026-12-12。
- 实际实施范围：manager_server `SwarmflowConfig`（`template_schemas.py`）Agent 两项上限改必填默认值并新增 model_validator 关系校验；manager_web `SwarmflowPolicyTab` 表单两项改必填（预填默认值 8/32、不可留空）、保存新增关系校验 toast；zh/en i18n 提示文案与新增 `agentsExceedTotal` 文案。`max_workflows`（同时运行工作流上限）语义不变；`swarmflow_budget`（Token 预算）的载荷语义不变，上界与留空文案有后续追加调整（见实施演进与修订）。

## 决策归属与关系

- 替代既有决策：`test_upsert_body_does_not_default_max_agents_total` 原断言「缺键必须保持 None：默认值会静默覆盖部署侧 config.yaml 的调优上限」（F_20261208_2015 时期语义）。本次按产品需求改为必填缺键兜底 8/32，旧断言删除并在测试注释中标注决策日期；旧决策中「可选上限不下发=沿用部署侧底座」的语义仅对 `swarmflow_budget` 继续有效。
- manager 无 spec 目录，本次契约变化记录于本文档，后续如建 manager spec 从此处引用。

## 实际实现与开发决策

- 后端 `SwarmflowConfig`：`agents_per_run: int = Field(default=8, ge=1, le=10_000)`、`max_agents_total: int = Field(default=32, ge=1, le=100_000)`（均由 `int | None = None` 改为非可空带默认值），新增 `model_validator(mode="after")`：`agents_per_run > max_agents_total` 时抛 `ValueError`（422 拒绝保存）。显式传 `null` 走 int_type 422，缺键则兜底默认值——与 `max_workflows`（default=16）同构。
- why：需求要求「和同时运行工作流上限一样」，`max_workflows` 的既有形态即 schema 带默认值 + 管理面表单必填预填；schema 缺键兜底使存量策略行（JSON 列无这两个键）在启用开关等任意 upsert 时自动补全为 8/32，不会因缺键被 422 卡死。
- why-not 后端严格必填（缺键 422）：存量策略行缺键时，列表页启用开关会把原样 dict 直接 PUT 回后端，严格必填会使这些行的开关操作全部失败，属回归。
- 前端：`FormState.agentsPerRun/maxAgentsTotal` 改 `number`（非可空）；`SWARMFLOW_BOUNDS` 补默认值 8/32；新建/编辑（存量行缺键）均预填默认值；`payloadFromForm` 恒下发 `agents_per_run`/`max_agents_total`，仅 `swarmflow_budget` 保留条件下发；两个输入框改必填样式（红色 *）与 `maxWorkflows` 同构的 NaN 暂存校验，去掉「留空=沿用引擎默认」placeholder；`optionalInt` 收窄为仅 `swarmflowBudget`。
- 保存校验顺序沿用既有逐字段定位（`invalidField` toast）后追加关系校验：`agentsPerRun > maxAgentsTotal` 时 toast 新增文案键 `agentsExceedTotal`，不发请求。NaN 由既有整数校验先行拦截（NaN 比较为 false，不会误触关系校验）。
- i18n：zh/en 两份 locale 同步更新两项 Hint（去掉「留空表示沿用引擎默认」）并新增 `agentsExceedTotal`；`invalidField` 文案未动（对 `swarmflow_budget` 的「可选字段留空」描述仍成立）。

## 与设计的偏差

无（无独立设计）。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-12 / swarmflow 相关后端单测 | 分支 `feat/swarmflow-agent-caps-required`（基于 develop c14651f0），Windows 本地 uv | `uv run pytest tests/unit_tests/manager/test_team_swarmflow_policy.py tests/unit_tests/manager/test_expert_package_swarmflow.py tests/unit_tests/manager/test_cluster_role_import_export.py -q` | 30 passed | 无 |
| 2026-12-12 / manager_web 类型检查 | 同上 | `npx tsc` | 通过（exit 0） | 无 |
| 2026-12-12 / locale JSON 语法 | 同上 | `node -e "JSON.parse(...)"`（zh/en） | 均解析成功 | 无 |
| 2026-12-12 / swarmflow 相关后端单测（budget 上限追加调整后复跑） | 同分支，含 budget INT32_MAX 边界用例 | 同上 pytest 命令 | 31 passed | 无 |
| 2026-12-12 / manager_web 类型检查（budget 调整后复跑） | 同分支 | `npx tsc` | 通过（exit 0） | 无 |
| 2026-12-12 / manager_web 类型检查（列表补列后复跑） | 同分支 | `npx tsc` | 通过（exit 0） | 无 |
| 2026-12-12 / swarmflow 相关后端单测（检视修复后复跑） | 同分支，含存量兼容回归用例 | 同上 pytest 命令 | 35 passed | 无 |
| 2026-12-12 / manager_web 类型检查（检视修复后复跑） | 同分支 | `npx tsc` | 通过（exit 0） | 无 |

### 可见行为、副作用与证据有效范围

- 用户可见行为：实例详情 → 配额管理 → Swarmflow 配置 → 策略弹窗中「单工作流 Agent 数上限」「Agent 总量硬上限」带红色必填标记，新建预填 8/32，清空后保存被整数校验拦截；填入上限 > 总量（如 50/32）保存时 toast「单工作流 Agent 数上限须不大于 Agent 总量硬上限」且不发请求；相等（如 32/32）可保存。
- 独立副作用：存量策略行（`swarmflow` JSON 缺这两个键）被编辑或切换启用开关后，存储与 Gateway 下发的载荷将补全为 8/32——即存量行不再表示「沿用引擎默认」，这是本次产品决策的预期迁移效果；未被编辑的存量行列表展示仍为「—」，实际生效值由引擎侧归一化决定。
- 证据为单测 + 静态类型检查；真实页面交互未人工点验，`SwarmflowPolicyTab` 无既有自动化测试，toast 文案为 i18n 运行时插值。

## 验证结论

- 已证明范围：后端 schema 缺键/显式 null 兜底 8/32、独立取值边界（0/负数 422、budget 上界 INT32_MAX 可保存且超界 422）；服务层关系校验（新建越界拒绝、相等/边界放行、存量越界原样放行、修改后仍越界拒绝）；存量 null 行与半 null 行开关放行；导入路径接受存量 null JSON；swarmflow 相关 3 个测试文件无回归；前端类型与 JSON 语法通过。
- 未覆盖或未通过的承诺：真实页面人工点验、Gateway 接收端（jiuwenswarm）对恒下发两键的端到端行为未验证（键值均在既有边界内，`_normalize_swarmflow` 按 int 接受，风险低）。
- 可支持的交付判断：满足「两项必填、默认 8/32、单工作流上限 ≤ 总量硬上限否则无法保存」的需求目标。

### 覆盖与资料同步

- 已盘点/已理解：`SwarmflowConfig` 全部使用点（仅 `TeamSwarmflowPolicyUpsertBody` 与团队策略 upsert 链路）、router 传递方式（`model_dump()` 后入库）、列表页开关复用 stored dict 的回传路径、gateway 用户面接口文档无该载荷 schema 描述（无需同步）。
- 已检视/已验证：上文验证结论所述范围。
- 实际更新资料：本文档；无既有 AGENTS/spec 需要修订。
- 明确排除：`docs/jiuwenswarm-ee/` 平台用户文档（配额管理/Swarmflow 配置 页面当前为空壳标题，本次未填充）；expert 包模板的 swarmflow 列注释（`template_models.py`）描述键白名单，语义仍准确。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 存量行（显式 null 或缺键）被 upsert 后补全为 8/32 下发；存量越界组合（如 64/32）在两项未被修改前持续生效 | 有意取舍（检视修复：避免历史数据卡死开关与无关编辑） | 运维需知悉存量行「沿用引擎默认」语义在被编辑后失效；越界行编辑弹窗保存两项前不强制新关系 | 用户在弹窗修改任一项保存时即被关系校验约束并修正；如需统一治理可另行提供批量迁移 |
| 真实页面与 Gateway 端到端未点验 | 本次验证手段限于单测与静态检查 | 风险低（载荷均在既有边界内） | 转测或联调环境人工点验保存/开关/生效链路 |
| manager 无 spec 目录，契约仅记录于 feature | 既有文档结构现状 | 后续建 spec 时从本文档引用 | manager spec 体系建立时补录 |
| Gateway 接收端对 >10_000_000 预算值的接受度未验证 | gateway（jiuwenswarm）代码不在本仓 | manager/前端已放宽至 INT32_MAX，键值仍为合法 int | 联调环境验证 gateway 对大预算值的归一化与生效 |

## 实施演进与修订

### 2026-12-12 Swarmflow_budget 上限放宽与留空文案调整

- 原结论与适用范围：`swarmflow_budget` 上界 `le=10_000_000`，留空语义统一描述为「留空=沿用引擎默认」（placeholder `unsetPlaceholder`、预算 Hint、`invalidField` 尾注）。
- 新证据与原因：用户追加需求——预算上限改为整数类型的上限；未填时文案改为「留空=无上限」。
- 最终变化：后端 `swarmflow_budget` 上界改 `le=INT32_MAX`（2147483647，复用 `common_schemas` 约定，与 priority 等整数字段一致），补边界测试；前端 `SWARMFLOW_BOUNDS.swarmflow_budget.max` 同步为 2147483647，placeholder 改用新键 `noLimitPlaceholder`（zh「留空=无上限」/ en「Empty = no limit」），预算 Hint 与 `invalidField` 尾注的留空语义同步改为「无上限」，`unsetPlaceholder` 键删除（组件内已无引用）。
- 旧结论的效力：「留空=沿用引擎默认」的展示文案撤销；「仅 budget 可选、留空不下发」的载荷语义不变，仅取值上界与展示文案变化。
- 影响与同步：`template_schemas.py`、`test_team_swarmflow_policy.py`、`SwarmflowPolicyTab.tsx`、zh/en locale、本文档；gateway 侧见遗留表。
- 验证：重跑 swarmflow 相关单测（31 passed）与 `npx tsc`（通过），见证据表追加行。

### 2026-12-12 策略列表补充「单工作流 Agent 数上限」列

- 原结论与适用范围：策略列表表格数值列仅含 max_workflows / max_agents_total / swarmflow_budget，`agents_per_run` 无展示列。
- 新证据与原因：用户指出列表展示少了该字段。
- 最终变化：`SwarmflowPolicyTab` 表格在「同时运行工作流上限」与「Agent 总量硬上限」之间新增「单工作流 Agent 数上限」列（`row.swarmflow?.agents_per_run ?? '—'`，存量缺键行显示 —），空表 colSpan 11 → 12；列顺序与表单字段顺序一致。
- 旧结论的效力：无冲突，纯展示补充，不改变任何校验或载荷行为。
- 影响与同步：仅 `SwarmflowPolicyTab.tsx` 与本文档；列头复用既有 i18n 键 `agentsPerRun`，无 locale 变化。
- 验证：`npx tsc` 复跑通过（见证据表追加行）。

### 2026-12-12 检视修复：存量行兼容（显式 null 与越界关系组合）

- 原结论与适用范围：正文假定存量行「缺这两个键」，且关系校验在 schema 层对一切入参强制（422）。
- 新证据与原因：检视两条意见核实成立——路由入库用 `model_dump()`（不带 `exclude_none`），旧 schema 会把默认 None 落成显式 `null`，存量行 JSON 形如 `{"agents_per_run": null, "max_agents_total": null}` 而非缺键；启用开关把原 dict 原样 PUT 会被 int_type 422 卡死，`core/import_export/cluster.py:443` 复用本 body 的集群导入同样失败。另存量行可能保存旧 schema 允许的越界组合（如 64/32，两项独立校验无关系约束），严格关系校验会卡死开关与无关字段编辑。
- 最终变化：`SwarmflowConfig` 新增 `mode="before"` 验证器，两项显式 null 视同缺键兜底 8/32；关系校验从 schema 移至服务层 `team_swarmflow_policy._validate_agent_caps_against_legacy`，仅当本次两项值与存量行归一化值不同且仍越界时拒绝（400，先于 Gateway 推送），存量越界行原样回传放行且两项值不变；前端 toast 同口径——两项相对存量行归一化值（null 计为兜底默认值）未改动时不拦截。测试相应替换：原「显式 null 422」用例改为「null 兜底默认值」「导入路径接受存量 null JSON」，schema 关系用例改为服务层用例（新建越界拒绝、存量越界原样放行、改动后仍越界拒绝、null 行/半 null 行开关放行）。
- 旧结论的效力：必填域、缺键兜底默认值、UI 必填样式与恒下发不变；「显式 null 与缺键语义分离（null 422）」撤销为「显式 null 与缺键同义」；「违反关系即 422 拒绝保存」修正为「实际修改两项且越界时 400 拒绝」。
- 影响与同步：`template_schemas.py`、`core/quota/team_swarmflow_policy.py`、`test_team_swarmflow_policy.py`、`SwarmflowPolicyTab.tsx`、本文档。
- 验证：重跑 swarmflow 相关单测（35 passed）与 `npx tsc`（通过），见证据表追加行。
