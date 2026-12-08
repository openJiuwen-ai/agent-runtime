---
id: F_20261208_2015_swarmflow-numeric-field-hint
title: Swarmflow 策略数字上限分字段校验提示
type: F
author: taoliankuan123
author_email: 467460833@qq.com
modules: [manager]
files:
  - applications/manager/manager_web/src/pages/instance/instanceQuotaPanel/SwarmflowPolicyTab.tsx
  - applications/manager/manager_web/src/i18n/locales/zh.json
  - applications/manager/manager_web/src/i18n/locales/en.json
designs: []
design_note: 日常明确修复，经 jw-coding-flow 评估不命中 jw-design 触发条件（单组件提示优化，不新增公开能力、不跨模块、无 schema 变化），直接进入 jw-dev。
---

# Swarmflow 策略数字上限分字段校验提示实施与决策归档

## 关联依据

- 设计：无独立设计（见 `design_note`）。
- spec：无契约变化；`SwarmflowConfig` 后端取值约束（`template_schemas.py` 的 `ge/le`）保持不变。
- 日期：2026-12-08。
- 实际实施范围：manager_web `SwarmflowPolicyTab` 保存校验由四字段合并单分支改为逐字段定位，toast 携带具体字段名与取值范围；zh/en 文案 `invalidPayload` 替换为 `invalidField`（含 `{{field}}/{{min}}/{{max}}` 插值）。校验规则本身（整数、1–10000 / 1–10000 / 1–100000 / 1–10000000）不变。

## 决策归属与关系

- `agent-docs` 内无 swarmflow 相关既有记录（已检索），本次为新建。
- 提示风格沿用本组件既有先例：`priority` 已有独立提示 `invalidPriority`，本次将四个数字上限对齐为分字段提示。

## 实际实现与开发决策

- 问题现象：策略弹窗中 `max_workflows`（必填）、`agents_per_run` / `max_agents_total` / `swarmflow_budget`（可选）任一为非正整数（0、负数、小数、NaN、越界）时，保存只弹同一条泛化 toast「上限须为整数，且在允许范围内…」，不指明是哪个配置项配错。HTML `type="number"` 的 `min/max/step` 不阻止手动键入非法值，该场景真实可达。
- 做法：`save` 内构建四个字段的 `{label, value, min, max}` 检查表，`find` 第一个非法项（`value != null && (!Number.isInteger(value) || value < min || value > max)`），命中即 toast `invalidField`，参数为字段展示名与上下界；删除原合并校验与 `optionalInvalid` 辅助函数。
- why：字段名与边界已在 `SWARMFLOW_BOUNDS` 与既有 label 键中存在，逐字段定位是零新增状态的最小改动；toast 方案与该页面其余校验（`fieldRequired`、`invalidPriority`）一致。
- why-not 输入框即时错误态：需要新增错误态样式与触发时机，超出本次"指出错误字段"的必要范围，留作遗留。

## 与设计的偏差

无（无独立设计）。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-08 / manager_web 类型检查 | 分支 `fix/swarmflow-field-error-hint`（基于 develop b6ae293c），Windows 本地 node v24.18.0 | `npx tsc` | 通过 | 无 |
| 2026-12-08 / manager_web 全量 node --test | 同上 | `npm test`（改动后）与 develop 基线（stash 改动后）对照 | 两次均为 199 tests / 194 pass / 5 fail，失败集合一致：`clusterCard`、`matchExprEditor`、`wizardDeploymentStatus`（react-test-renderer 未安装）、`agentTemplateCatalog`（BASE URL undefined）、`serviceConfigExportImport` initContainer 断言 | 5 个失败为 develop 既有失败，与本次改动无文件交集；未新增针对本组件的自动化测试 |

### 可见行为、副作用与证据有效范围

- 用户可见行为：在策略弹窗将四个数字上限任一填为 0 / 负数 / 小数（如 1.5）后保存，toast 由泛化文案变为「〈字段名〉须为 〈min〉–〈max〉 之间的整数…」（en 同构）；可选字段留空仍合法（null 不校验，沿用引擎默认）。行为入口为实例详情 → 配额管理 → Swarmflow 配置 → 策略弹窗保存。
- 证据为静态类型检查与既有测试无回归对照，未在真实页面人工点验；`SwarmflowPolicyTab` 组件无既有自动化测试，toast 文案键为 i18n 运行时插值。

## 验证结论

- 已证明范围：类型检查通过；改动前后测试通过数一致（194），未引入回归；i18n 键替换在 zh/en 两份 locale 同步完成，组件内无 `invalidPayload` 残留引用（已 grep）。
- 未覆盖或未通过的承诺：真实页面交互未人工点验；本组件无新增单元测试。
- 可支持的交付判断：满足「非法时提示具体配置项」的修复目标；插值文案在两种语言下的最终渲染依赖 i18next 运行时，建议转测时页面点验。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 输入框无即时错误态（红框/字段级文案），错误提示仍集中在保存时 toast | 有意取舍，本次只做最小必要改动 | 用户需点保存才能看到具体错误字段 | 后续如做表单错误态统一改造，可复用本检查表结构 |
| develop 基线存在 5 个既有测试失败（依赖缺失 / 既有断言） | 既有问题，超出本次范围 | 不影响本改动；本地 `npm test` 无法全绿 | 修复 react-test-renderer 安装与相关用例后重跑全量 |
