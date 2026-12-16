---
id: F_20261215_1728_react-template-remove-basic-entries
title: React 模板表单裁剪基础与上下文引擎配置入口
type: F
author: taoliankuan123
author_email: 467460833@qq.com
modules: [manager]
files:
  - applications/manager/manager_web/src/pages/templates/reactForm.ts
  - applications/manager/manager_web/src/pages/templates/ReactBodyEditor.tsx
  - applications/manager/manager_web/src/i18n/locales/zh.json
  - applications/manager/manager_web/src/i18n/locales/en.json
designs: []
design_note: 管理面明确裁剪任务，经 jw-coding-flow 评估不命中 jw-design 触发条件（仅删除 web 表单入口，不新增能力、不改公开契约、不跨模块、无 schema/持久化变化），直接进入 jw-dev。
---

# React 模板表单裁剪基础与上下文引擎配置入口实施与决策归档

## 关联依据

- 设计：无独立设计（见 `design_note`）。
- spec：无契约变化；Manager 后端对 react 模板 `body` 一直是 `dict[str, Any]` 整体透传（`template_schemas.py` `ReactTemplateCreateBody`），本次未改后端。
- 日期：2026-12-15。
- 实际实施范围：manager_web React 模板表单不再提供 13 个配置入口。
  - 基础分组（4 个）：启用任务循环（`enable_task_loop`）、read_file 图片输入（`enable_read_image_multimodal`）、`stream_chunk_threshold`、`stream_character_threshold`。保留主Agent名、Skill 模式、单轮循环等待上限、主Agent轮次上限。
  - 上下文引擎分组（6 个）：启用 tiktoken 精确计数（`enable_tiktoken_counter`）、词表离线（`tokenizer_offline`）、词表缓存目录（`tokenizer_cache_dir`）、模型级上下文窗口映射（`model_context_window_tokens`）、模型词表映射（`tokenizer_registry`）、上下文词表映射（`tokenizer_spec`）。保留启用上下文引擎、启用卸载重载、上下文窗口上限及各压缩器子组。
  - 会话记忆子组（3 个）：笔记记录路径（`session_memory_path`）、记录模式（`update_mode`）、direct_replace 重试次数（`direct_replace_max_retries`）。保留启用、触发上下文上限、笔记字符数上限、memory 的 `update_trigger_context_ratio` 及其余键 JSON。

## 决策归属与关系

- 前次相关工作：`feat/enterprise-react-template-frontend-20261204` / `F_20261208_2015_swarmflow-numeric-field-hint` 同属 react/模板表单组件族，但无与本字段集相关的既有决策记录（已检索 agent-docs），本次为新建。
- 产品决策来源：这些项不在管理面开发，配置由运行时自身默认值兜底（省略键语义，与 `reactForm.ts` 既有设计一致）。
- 两批裁剪（基础 4 项、上下文引擎 6 项）为同一分支同一逻辑变更，合并本记录维护。

## 上下文与跨边界影响（按需）

- Manager 后端 `body` 无键级校验（仅 `validate_react_model_refs` 校验模型引用），唯一引用被删键的后端文件是 `test_react_template.py`（持久化往返示例 body），不依赖表单，无需改动。
- 已存模板 body 中被删键的历史值透传路径：顶层键（基础分组 4 项）落入顶层 `extraJson`（自定义 JSON）；`context_engine_config` 内 6 项落入上下文引擎的「其余键」JSON（`ce.extraJson`）；`session_memory_compressor_config` 内 `session_memory_path` 落入该子组「其余键」JSON（`sessionMemory.extraJson`），编辑保存均不丢失；`reservedReactExtraFields` 与分组冲突校验不再涉及这些键，用户可在对应 JSON 区直接编辑。推断依据为 `reactBodyToFormState`/`contextEngineBodyToForm`/`sessionMemoryBodyToForm` 的 splitKnown→rest 透传机制，已核对源码。
- 新建模板保存时不再写入这些键（省略键），由 AgentServer 运行时默认值兜底。
- 上下文引擎「其余键」提示文案更新：说明词表与模型窗口映射键现在在该 JSON 区编辑。

## 实际实现与开发决策

- `reactForm.ts`：
  - 基础分组：从 `ReactFormState`、`STRUCTURED_KEYS`、`NUMBER_STRUCTURED_KEYS`、`createDefaultReactFormState`、`reactBodyToFormState`、`reactFormStateToBody` 移除 4 字段；`BOOL_STRUCTURED_KEYS` 两键全删，整个集合及其在 `reservedReactExtraFields`、`reactBodyToFormState` 标量透传分支中的引用一并移除。
  - 上下文引擎：从 `ContextEngineFormState`、`defaultContextEngine`、`CONTEXT_ENGINE_FLAT_KEYS`、`contextEngineBodyToForm`（含 6 个 preserve 分支）、`contextEngineFormToBody` 移除 6 字段；这些键移出 FLAT_KEYS 后自然落入 `groups.rest` → 上下文引擎 extraJson 透传，无需额外 preserve。
  - 会话记忆：从 `SessionMemoryCompressorFormState`、`defaultContextEngine` 的 sessionMemory 默认值、`SESSION_MEMORY_FLAT_KEYS`、`sessionMemoryBodyToForm` 返回值、`sessionMemoryFormToBody` 写入移除 `session_memory_path`；移出 FLAT_KEYS 后整键（含任意形态值）落入子组 extraJson 透传。另从 `MEMORY_FLAT_KEYS`、memory 子对象转换（2 个 preserve 分支与赋值）、`sessionMemoryFormToBody` memory 写入、接口与默认值中移除 `update_mode` 与 `direct_replace_max_retries`；两键移出 MEMORY_FLAT_KEYS 后落入 memory 子对象「其余键」JSON（`memoryExtraJson`）透传。
- `ReactBodyEditor.tsx`：删除基础分组 4 个输入控件及 `multimodalValue` 派生变量；删除上下文引擎分组 6 个输入控件（两个三态、一个目录输入、三个 JSON 映射）；`reactExtraJsonError` 的分组级 JSON 校验列表同步移除 3 个已删 JSON 字段引用。
- i18n：zh/en 删除基础分组 8 个键、上下文引擎 5 个键（`contextEngineTiktokenCounter`、`contextEngineTokenizerOffline`、`contextEngineModelContextWindowTokens`、`contextEngineTokenizerRegistry`、`contextEngineTokenizerCacheDir`）与会话记忆 3 个键（`sessionMemoryPath`、`sessionMemoryUpdateMode`、`sessionMemoryDirectReplaceRetries`）；`contextEngineExtraHint` 更新为提示词表/模型窗口映射键在其余键 JSON 区编辑；`unconfigured` 等其余键仍被其它字段使用，保留。
- why：复用既有"结构化键集 + extraJson 透传"机制，删除入口即完事，历史数据天然保底；why-not 后端同步删字段：后端本就无这些字段的概念，删了反而制造无意义 diff。

## 与设计的偏差

无（无独立设计）。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-15 / manager_web 类型检查（第一批后） | 分支 `feat/react-template-remove-config-entries-20261215`（基于 develop 8381fa06），Windows 本地 | `npx tsc --noEmit -p tsconfig.json` | 通过，无错误 | 无 |
| 2026-12-15 / 残留引用核查（第二批后） | 同上 | `grep` 源码目录搜 10 个键的 camel/snake 形态及 `tokenizer`/`tiktoken`/`model_context_window`/`BOOL_STRUCTURED_KEYS` | 仅剩 `contextEngineExtraHint` 提示文案的有意提及，代码引用零匹配 | 无 |
| 2026-12-15 / manager_web 全量 node --test 前后对照（三份） | 同上 | `npm test` 改动后两轮与 stash 后 develop 基线对照 | 三次均 199 tests / 195 pass / 4 fail，失败集合一致：`clusterCard`、`matchExprEditor`、`wizardDeploymentStatus`、`serviceConfigExportImport`（initContainer 断言） | 4 个失败为 develop 既有失败，与本次改动无文件交集 |
| 2026-12-16 / 类型检查 + 全量测试（第三批后） | 同上（累计三批裁剪） | `npx tsc --noEmit`；`npm test`；grep `sessionMemoryPath`/`session_memory_path` | TSC 通过；199/195/4 失败集合不变；残留引用零匹配 | 无 |
| 2026-12-16 / 类型检查 + 全量测试（第四批后） | 同上（累计四批裁剪） | `npx tsc --noEmit`；`npm test`；grep `update_mode`/`direct_replace_max_retries`（camel/snake） | TSC 通过；199/195/4 失败集合不变；残留引用零匹配 | 无 |
| 2026-12-16 / 类型检查 + 全量测试（开关改两态后） | 同上 | `npx tsc --noEmit`；`npm test`；grep `triState|TriStateField` | TSC 通过；199/195/4 失败集合不变；残留引用零匹配 | 开关 UI 未在真实页面人工点验 |
| 2026-12-16 / 类型检查 + 全量测试（skill_mode 下拉后） | 同上 | `npx tsc --noEmit`；`npm test` | TSC 通过；199/195/4 失败集合不变 | 下拉与枚举透传未在真实页面人工点验 |
| 2026-12-16 / 类型检查 + 全量测试（上下文引擎默认开后） | 同上 | `npx tsc --noEmit`；`npm test` | TSC 通过；199/195/4 失败集合不变 | 无 |
| 2026-12-16 / 类型检查 + 全量测试（数字必填化后） | 同上 | `npx tsc --noEmit`；`npm test` | TSC 通过；199/195/4 失败集合不变 | 必填字段交互（非法输入不提交/失焦恢复）未在真实页面人工点验 |
| 2026-12-16 / 检视修复验证：新增 reactFormRoundTrip 4 用例 | 同上（rebase 至 develop 48ef99be 后） | `npx tsc --noEmit`；`npm test`（192/188/4） | TSC 通过；4 新用例全部通过：默认 body 契约、历史非对象分组值透传、分组内非接管形态值保留、合规值完整往返 | 失败集合为 develop 既有 4 个，无回归 |
| 2026-12-16 / 保存校验改造验证：reactFormRoundTrip 5 用例 | 同上 | `npx tsc --noEmit`；`npm test`（193/189/4）；单跑 `node --test tests/reactFormRoundTrip.test.mjs` 定位断言差异 | TSC 通过；清空定位/兜底写回用例捕获 round_level 兜底 bug 并已修正 | 保存拦截 toast 的真实页面交互未人工点验 |

### 可见行为、副作用与证据有效范围

- 用户可见行为：React 模板新建/编辑表单不再出现上述 10 个输入；已存模板这些键的历史值分别在顶层「自定义 JSON」区（基础 4 项）与上下文引擎「其余键」区（6 项）可见可编辑，保存原样带回 body。入口为管理面 React 模板编辑页。
- 证据为静态类型检查与既有测试无回归对照，未在真实页面人工点验；组件无既有自动化测试，透传行为依赖 `reactForm.ts` 运行时逻辑。

## 验证结论

- 已证明范围：类型检查通过；全量测试无新增失败；无残留代码引用；历史键透传路径（顶层与 context_engine_config 内）经源码核对。
- 未覆盖或未通过的承诺：真实页面未人工点验（含历史值落入对应 JSON 区的实际渲染）。
- 可支持的交付判断：满足"删除这些配置入口、管理面不再开发这些项"的目标；建议转测时页面点验基础分组与上下文引擎分组布局及自定义 JSON 透传。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| `test_react_template.py` 示例 body 仍含 enable_task_loop / stream_*_threshold 键 | 示例键与表单无关，改了是无意义 diff | 后端往返语义不受影响 | 如后续后端引入 body 键级校验时一并清理 |
| develop 既有 4 个测试失败 | 与本次无关，未修复 | 见基线对照记录 | 由对应负责人按既有失败分别处理 |

## 实施演进与修订（发生时填写）

### 2026-12-15 扩大裁剪范围：追加上下文引擎 6 项

- 原结论与适用范围：首批仅裁剪基础分组 4 项（任务循环/图片输入/两个流式阈值）。
- 新证据与原因：用户追加要求删除上下文引擎分组的 tiktoken 计数、词表离线、词表缓存目录及三个映射 JSON 输入。
- 最终变化：同一分支追加第二批删除；上下文引擎结构化建模收敛为 enabled / context_window_tokens / enable_reload + 压缩器子组；被删 6 键经 `ce.extraJson` 透传，「其余键」提示文案同步更新。
- 旧结论的效力：首批的透传机制结论继续有效，本记录已合并维护两批范围。
- 影响与同步：`reactExtraJsonError` 校验列表、i18n（zh/en 各删 5 键）、F 记录同步更新；后端仍零改动。
- 验证：`npx tsc` 通过；`npm test` 199/195/4，失败集合与 develop 基线一致，无回归；残留引用 grep 零匹配。

### 2026-12-16 追加会话记忆子组 1 项：session_memory_path

- 原结论与适用范围：前两批后上下文引擎各压缩器子组字段未动。
- 新证据与原因：用户追加要求删除会话记忆的笔记记录路径输入。
- 最终变化：`session_memory_path` 从会话记忆子组移除，结构化建模收敛为 enabled / trigger_context_ratio / max_notes_chars + memory 子对象；该键落入子组「其余键」JSON（`sessionMemory.extraJson`）透传，i18n 删 `sessionMemoryPath` 键。
- 旧结论的效力：透传机制结论继续有效。
- 影响与同步：F 记录合并第三批范围；后端仍零改动。
- 验证：`npx tsc` 通过；`npm test` 199/195/4，失败集合与基线一致，无回归；grep `session_memory_path`（camel/snake）零匹配。

### 2026-12-16 追加 memory 子对象 2 项：update_mode / direct_replace_max_retries

- 原结论与适用范围：第三批后 memory 子对象仍结构化 3 键。
- 新证据与原因：用户追加要求删除记录模式与 direct_replace 重试次数输入。
- 最终变化：memory 子对象结构化建模收敛为仅 `update_trigger_context_ratio`；`update_mode` / `direct_replace_max_retries` 移出 `MEMORY_FLAT_KEYS`，落入 memory「其余键」JSON（`memoryExtraJson`）透传；i18n 删 `sessionMemoryUpdateMode` / `sessionMemoryDirectReplaceRetries` 键。
- 旧结论的效力：透传机制结论继续有效。
- 影响与同步：F 记录合并第四批范围；后端仍零改动。
- 验证：`npx tsc` 通过；`npm test` 199/195/4，失败集合与基线一致，无回归；grep 两键 camel/snake 形态零匹配。

### 2026-12-16 布尔开关改两态开关组件，默认关（语义变更）

- 原结论与适用范围：前四批后布尔字段仍为三态（null=未配置省略键），UI 为下拉选择。仅适用于本表单布尔键，数值键不受影响。
- 新证据与原因：用户要求布尔开关改为开关样式、默认值设为关，并确认语义为「关 = 显式写入 false」（非省略键）；参考高级配置「启用渐进式工具优化」的开关实现（`components/Switch.tsx` + `AdvancedConfigModal` 的 label 包裹模式）。
- 最终变化：
  - 类型：`ReactSubagentEntry.enabled`、`CompressionRecallFormState.enabled`、`SessionMemoryCompressorFormState.enabled`、`ContextEngineFormState.enabled/enableReload`、`ReactFormState.subagentRuntimeEnabled` 由 `boolean | null` 改为 `boolean`。
  - 解析：body 中缺省/`null` 按 `asTriBool(...) ?? false` 归一化为关；非布尔形态（如字符串 `"yes"`）仍按既有 preserve 机制透传到对应 extraJson。
  - 写入：6 个布尔键在 formToBody 中无条件显式写入（开=true，关=false）；新建模板 body 固定包含 `subagent_runtime.enabled`、`context_engine_config.enabled/enable_reload`、`compression_recall_config.enabled`、`session_memory_compressor_config.enabled`、三个默认 subagent 的 `enabled`，均为 false。
  - UI：新增本地 `SwitchField`（复用 `Switch` 组件），替换 `TriStateField` 全部 6 处使用并删除该组件；i18n 删 `triStateUnset/triStateOn/triStateOff`。
- 旧结论的效力：「未配置 = 省略键」仅对数值键继续成立；布尔键语义被本条局部替代。
- 影响与同步：已有模板编辑保存时，原缺省/`null` 的布尔键会被固化为 false（一次性正常化）；运行时若某布尔键默认开（如上下文引擎），新模板将默认关闭它——为用户确认的产品决策。
- 验证：`npx tsc` 通过；`npm test` 199/195/4，失败集合与基线一致，无回归；grep `triState|TriStateField` 零匹配。

### 2026-12-16 skill_mode 改受限下拉（仅 all / auto_list）

- 原结论与适用范围：skill_mode 为自由文本输入，任意字符串可写。
- 新证据与原因：用户要求 skill_mode 改下拉框，仅支持 `all` 与 `auto_list`（管理面不开放其它取值）。
- 最终变化：
  - `reactForm.ts` 新增 `REACT_SKILL_MODES = ['all', 'auto_list']` 与 `ReactSkillMode` 类型；`ReactFormState.skillMode` 收敛为该联合类型。
  - 解析：body 值不在枚举内（含缺省/null）按默认 `all` 显示；非枚举历史值经顶层 rest 透传到自定义 JSON 不丢数据（保存时被下拉选中值覆盖）；`reservedReactExtraFields` 对 skill_mode 增加形态感知，仅枚举值判为结构化冲突。
  - 写入：`body.skill_mode` 始终显式写入下拉选中值（原为非空才写）。
  - UI：基础分组文本输入改为 select，选项文本为原始枚举值，无新增 i18n 键。
- 旧结论的效力：skill_mode 的字符串自由编辑语义被本条局部替代；其余键不受影响。
- 影响与同步：已有模板中 skill_mode 为其它值（如历史自定义值）的，编辑保存后会被写为下拉选中值（all/auto_list），原值可在自定义 JSON 中查看。
- 验证：`npx tsc` 通过；`npm test` 199/195/4，失败集合与基线一致，无回归。

### 2026-12-16 上下文引擎总开关 enabled 默认开（布尔默认关的例外）

- 原结论与适用范围：批次「布尔开关改两态」确立全部布尔键默认关；本条仅对 `context_engine_config.enabled` 局部替代。
- 新证据与原因：用户确认上下文引擎总开关默认应为开（true）。
- 最终变化：`defaultContextEngine().enabled = true`（新建模板显式写入 true）；`contextEngineBodyToForm` 中缺省/`null` 按 `asTriBool(...) ?? true` 显示为开（保存时显式写入）。`enableReload` 及其它布尔键默认关不变；body 显式 `enabled: false` 仍被尊重。
- 旧结论的效力：「布尔默认关」对其余 5 个布尔键继续有效，仅本键例外。
- 影响与同步：已有模板中 `enabled` 缺省的，编辑保存后会被显式写为 true。
- 验证：`npx tsc` 通过；`npm test` 199/195/4，失败集合与基线一致，无回归。

### 2026-12-16 有运行时出厂值的数字字段改必填带默认（语义变更）

- 原结论与适用范围：此前全部数字字段「留空 = 省略键，运行时兜底」。本条仅对有出厂默认值的 17 个数字字段替代该语义；4 个无运行时数字默认的字段保持可选。
- 新证据与原因：用户要求数字字段改为带默认值的必填，默认值参考 jiuwenswarm 运行时 `resources/config.yaml::react`；经核实 config.yaml 与运行时源码（`agents/swarm/config_specs.py`、`common/task_loop_config.py`），4 个字段无数字默认（`completion_timeout` null=不限时、主 Agent `max_iterations` 不配无上限、子Agent轮次继承主 Agent/1000、`max_notes_chars` 消费方在外部 agent-core 无法本地核实），经用户确认这 4 个保持可选（留空 = 省略键）。
- 最终变化：
  - 新增 `RUNTIME_DEFAULTS`（reactForm.ts）：context_window_tokens 262144、chunk_size_tokens 3000、chunk_overlap_tokens 500、add_message_threshold_ratio 0.1、ttl_seconds 300、ttl_context_occupancy_ratio 0.5、ttl_message_threshold_ratio 0.05、session_memory trigger 0.8、memory.update_trigger 0.1、压缩器 trigger 0.8 / min_target 0.1（三组共用）、keep_recent_messages current_round 4 / round_level 0。
  - 17 个数字字段类型 `number | null` → `number`；解析缺省/空值回退出厂默认（非数字形态仍经 preserve 透传）；formToBody 无条件显式写入。`roundCompressorBodyToForm` 增加 keepRecentDefault 参数（两组默认不同）。
  - UI 新增 `NumberField`（必填，非法输入不提交、失焦恢复当前值，不可清空），替换 17 处；`NumberOrNullField` 保留给 4 个可选字段。
- 旧结论的效力：「留空 = 省略键」对 4 个可选数字字段与自定义 JSON 透传继续成立。
- 影响与同步：新建模板 body 固化这 17 个键的出厂值；已有模板缺省键在编辑保存后补写默认值——运行时升级若调整出厂默认，旧模板仍按模板固化值生效（避免漂移，亦为代价）。
- 验证：`npx tsc` 通过；`npm test` 199/195/4，失败集合与基线一致，无回归。

### 2026-12-16 删除 max_notes_chars；context_window_tokens 回退可选

- 原结论与适用范围：批次「数字必填化」中 max_notes_chars 为可选数字字段、context_window_tokens 为必填默认 262144。
- 新证据与原因：用户要求删除 `max_notes_chars`，并把 Context window tokens 默认改为空（留空 = 省略键，运行时按模型配置或 256K 兜底）。
- 最终变化：
  - 会话记忆删除 `max_notes_chars`（第 14 个被删配置入口）：接口、默认值、`SESSION_MEMORY_FLAT_KEYS`、body↔form 转换、UI 输入框、i18n（zh/en `sessionMemoryMaxNotesChars`）全部移除；历史值经子组「其余键」JSON 透传。
  - `context_window_tokens` 退出必填集合：类型回退 `number | null`，`RUNTIME_DEFAULTS` 移除该项，解析缺省为 null，formToBody 留空省略；必填数字字段由 17 个减为 16 个。
- 旧结论的效力：「数字必填化」对其余 16 个字段继续成立；本条局部替代上述两项。
- 影响与同步：已有模板中 `max_notes_chars` 的值编辑保存后落入会话记忆其余键 JSON；`context_window_tokens` 缺省的不再被补写 262144。
- 验证：grep 两键零残留；`npx tsc` 通过；`npm test` 199/195/4，失败集合与基线一致，无回归。

### 2026-12-16 检视修复：分组与标量写回守卫（数据丢失回归）

- 原结论与适用范围：批次「布尔开关改两态」「数字必填化」后，`enabled`/必填数字键无条件写入使各分组对象恒非空，`reactFormStateToBody` 及各 formToBody 中原有的「非空才写入」守卫恒真；历史 body 中非接管形态值（非对象 `subagent_runtime`/`subagents`/`context_engine_config`、非 record 子组与 `memory`、非布尔/非数字标量、非枚举 `skill_mode`）虽经解析侧 preserve 保留进 extraJson，保存时被恒真写入静默覆盖——检视（atomgit-bot，Medium）确认为本 diff 引入的数据丢失回归。
- 新证据与原因：检视意见指出写回路径与 preserve 保留路径自相矛盾；经核对改动前后代码确认成立（原守卫在未配置时保留历史值，两态化后恒真写入覆盖）。
- 最终变化：新增 `writeIfAbsent` 写回守卫（目标对象已含同键时不覆盖，与 preserve 对称），应用于全部无条件写回点——顶层 3 个分组键与 `skill_mode`、子Agent条目 `enabled`、上下文引擎 `enabled`/`enable_reload` 与 6 个子组、各压缩器子组的必填数字键与 `enabled`、会话记忆 `trigger_context_ratio`/`memory`/`memory.update_trigger_context_ratio`。保留值在对应自定义 JSON 区可见；合规值（含手工在 JSON 区输入的合法值）仍由结构化写回覆盖，不受影响。
- 旧结论的效力：「布尔/必填数字始终显式写入」对正常模板继续成立（同键无保留值时照常写入）；仅当同键存在保留的历史非接管形态值时让位于原值。
- 影响与同步：无新增 i18n；新增 `tests/reactFormRoundTrip.test.mjs`（4 用例，vite ssrLoadModule 模式）固化行为：默认 body 契约、历史非对象分组值透传、分组内非接管形态值保留、合规值完整往返。skill_mode 解析侧注释同步修正。
- 验证：`npx tsc` 通过；`npm test` 192/188/4（含新增 4 用例通过），失败集合为 develop 既有 4 个，无回归。

### 2026-12-16 必填数字字段改保存时校验拦截（修复逐字删除残留截断值）

- 原结论与适用范围：批次「数字必填化」的 NumberField 采用「合法即提交 + 失焦恢复」，逐字退格删除默认值时中间态（如 500→50→5）被实时提交，清空后残留截断值 5 并写入 body——用户确认该问题存在。
- 新证据与原因：用户要求改为「每个有默认值的数字字段都必填，不填保存不了」，参考 Swarmflow 策略表单（`SwarmflowPolicyTab.tsx`）的「允许暂空 + 保存统一校验拦截」模式。
- 最终变化：
  - 16 个必填数字字段类型回退 `number | null`（null = 用户清空，加载时缺省仍回退出厂默认）；`NumberField` 组件删除，统一使用 `NumberOrNullField`（空/非法输入提交 null，失焦恢复当前值——清空后不再残留截断值），placeholder 显示出厂默认值。
  - `reactForm.ts` 新增 `REQUIRED_NUMERIC_FIELDS` 登记表与 `firstMissingRequiredNumeric(form)`（返回 {labelKey, parentKey?}，三组压缩器共用文案键以 parentKey 区分）；`ReactTemplateModal.submit` 在 extraJsonError 校验后调用，命中即 toast `fieldRequired`（"请填写{{field}}"）拦截保存，未新增 i18n 键。
  - formToBody 16 处写回以出厂默认兜底（防御性，正常流程不会触达）；`roundCompressorFormToBody` 增加 keepRecentDefault 参数修正 round_level 兜底值（原误用 current_round 的 4，应为 0，由新测试捕获）。
- 旧结论的效力：「必填带默认、显式写入 body」继续成立；「非法输入不提交、失焦恢复」的输入期行为被本条替代为「暂存 null、保存拦截」。
- 影响与同步：用户清空必填字段后可自由离开输入框（不再被恢复），保存时得到明确到字段名的拦截提示；`RUNTIME_DEFAULTS` 改为导出供 placeholder 引用。
- 验证：`npx tsc` 通过；`npm test` 193/189/4（新增「清空定位 + 兜底写回」用例，捕获并修正 round_level 兜底 bug），失败集合为 develop 既有 4 个，无回归。
