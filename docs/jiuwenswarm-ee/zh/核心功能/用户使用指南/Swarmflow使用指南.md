# Swarmflow 使用指南

## 功能说明

**Swarmflow** 提供基于脚本的确定性编排能力：工作流的控制流与数据流转在一个普通 Python 脚本中声明——脚本以顶层 `META` 字典描述工作流元信息，以 `async def run(args)` 作为唯一入口函数。用户在会话中发送 query 即可发起运行：将脚本文件随 query 一并提供（或已上传至工作空间），agent 会读取脚本并按其定义执行。编排逻辑全部由脚本代码驱动，agent 不参与运行过程中的编排决策；阶段进度以消息形式转述给用户，最终结果在运行结束后自动回传至会话。

脚本由以下要素构成：顶层 `META` 字典（工作流元信息）、`async def run(args)` 入口函数（编排逻辑），以及一组内置编排原语（`agent` / `human` / `parallel` / `pipeline` 等）——在 `run(args)` 中调用原语发起执行、控制流程与传递数据。本指南依次说明脚本的编写规范与各原语的参数定义、使用方法，并在文末提供一个覆盖全部原语的完整示例脚本及可直接使用的执行 query。

---

## 1. 脚本整体结构（四部分）

```python
"""docstring：一句话说明本工作流做什么（可选但推荐）"""

import json                                        # ① 依赖库 import
from swarmflow import agent, human, phase, log     #    原语 import

META = { ... }                                     # ② 元信息（纯字面量 dict）

INFO_SCHEMA = { ... }                              # ③ JSON Schema 常量（写法见「Schema 定义」）
FIXTURE = { ... }                                  #    演示数据 / 通用辅助函数

async def run(args):                               # ④ 唯一入口：全部编排逻辑
    ...
    return {...}                                   #    返回值即最终结果，自动回灌
```

| 部分 | 必填 | 功能 |
| ---- | ---- | ---- |
| ① import | ✅ | 引入所需的依赖库与原语 |
| ② META | 是 | 工作流身份：名称、描述、阶段清单 |
| ③ 常量/Schema | 视情况 | JSON Schema（或 pydantic 模型）、演示数据、纯函数辅助 |
| ④ `run(args)` | 是 | 唯一入口。整个工作流的编排逻辑；返回值 = 最终结果 |

---

## 2. META 配置

```python
META = {
    "name": "my-workflow",                    # 必填
    "description": "示例工作流：提取 → 核验 → 汇总",   # 建议
    "phases": [                               # 可选；字符串与 dict 形态可混用
        "受理",                                #   纯字符串形态
        {"title": "核验", "description": "逐项核验"},   # dict 形态，description 可选
        {"title": "汇总"},
    ],
}
```

| 字段 | 必填 | 作用 |
| ---- | ---- | ---- |
| `name` | ✅ | **工作流名称**：续跑与结果缓存都按它定位。同一脚本修改后重新发起仍属同一工作流；改 `name` 则视为全新工作流 |
| `description` | 建议 | 启动播报与监控展示；缺失不报错，仅展示为空 |
| `phases` | ❌ | 阶段清单，启动事件与进度卡片用；元素可为**纯字符串**或 `{"title":..., "description":...}` dict，可混用；`phase()` 原语标记实际推进到的阶段 |

**硬约束**：META 必须是纯字面量——不能写函数调用、变量引用、f-string。

**注意**：META 的字段名不做校验——拼错的字段名不会报错、也不会生效，实际生效的字段就是上表三个。

---

## 3. args 传参

args 为脚本入口函数 `run(args)` 的入参，需要在 query 中提供，由脚本解析并使用。

框架侧的要求与行为：

- args 在 query 中以**字符串**形式提供，框架原样传给 `run(args)`，不做任何解析；
- args 的内容格式由脚本约定：
  - 单个参数可直接传纯文本（如 args = `"小明的生日"`，脚本直接内嵌 prompt 使用，无需 JSON）；
  - 多个结构化参数时，用 JSON 字符串提供，脚本内 `json.loads` 解析；
- 脚本内嵌套调用子工作流 `workflow(name_or_path, args)` 时，args 可直接传 dict；
- **同一工作流续跑时 args 必须与首次运行一致**，改 args 应发起新的运行。

示例——两种内容形态对应的脚本写法：

```python
# 形态一：纯文本 args（单参数）
# query 中 args 为 "小明的生日"
async def run(args):
    theme = await agent(f"为「{args}」构思一个主题")    # args 直接内嵌 prompt 使用

# 形态二：JSON 字符串 args（多参数）
# query 中 args 为 {"topic":"远程办公","days":3}
async def run(args):
    config = json.loads(args or "{}")                  # 字符串 → dict
    topic = config.get("topic", "通用调研")             # 取参数，带默认值
    ...                                                # 后续编排使用 topic / days
```

---

## 4. Schema 定义

schema 决定 `agent()` / `human()` 的返回值类型与结构化输出格式：

| schema 类型 | 返回值 | 适用场景 |
| ---- | ---- | ---- |
| JSON Schema dict | `dict` | 通用默认 |
| pydantic 模型类 | 模型实例（属性访问） | 要静态类型与属性访问 |
| `None`（不传） | 原始文本 `str` | 自由文本产出 |

### dict schema：直接传一个 JSON Schema dict

直观的完整例子：

```python
SCHEMA = {
    "type": "object",                # ① 结果必须是对象
    "properties": {                  # ② 每个字段的定义
        "customer": {"type": "string"},                          # 字符串
        "amount": {"type": "number"},                            # 数字
        "count": {"type": "integer"},                            # 整数
        "tags": {"type": "array", "items": {"type": "string"}},  # 字符串数组
        "priority": {"type": "string", "enum": ["high", "low"]}, # 枚举
        "remark": {"type": ["string", "null"]},                  # 可空：联合类型数组语法
    },
    "required": ["customer", "amount", "count", "tags", "priority", "remark"],
    "additionalProperties": False,   # ③ 禁止模型编造额外字段
}
```

顶层四个 key 的作用与省略后果：

| key | 作用 | 省略的后果 |
| ---- | ---- | ---- |
| `type: "object"` | 声明结果必须是对象 | 结果可能是任意类型 |
| `properties` | 定义字段及各字段子 schema | 没有字段约束，模型自由发挥 |
| `required` | 强制列出的字段必填 | 模型可能**省略字段** |
| `additionalProperties: False` | 禁止额外字段 | 模型可能**编造字段** |

要点：

- dict schema 的内容完全遵循 **JSON Schema 规范**，全部标准关键字（`enum`/`items`/`minimum`/`pattern`/`description`…）都可用；
- `required` 列全 + `additionalProperties: False` 是严格化写法：下游要逐字段消费结果时建议写全；省略则约束放开（仍是合法 JSON Schema）；
- 枚举用 `enum`，可空用 `["string", "null"]` 联合数组语法；
- pydantic 路径殊途同归：`model_json_schema()` 落成同一套标准 JSON Schema，两种写法行为一致。

### pydantic 模型类：返回模型实例，属性访问

```python
from typing import Literal

from pydantic import BaseModel


class Approval(BaseModel):
    decision: Literal["approve", "reject"]     # 枚举用 Literal 表达
    comment: str                               # 字符串字段
    revised_amount: float | None = None        # 可空字段给默认值 None


decision = await human("请审批……", schema=Approval, label="终审确认")
# 返回 Approval 实例，直接属性访问：
# decision.decision        → "approve" / "reject"
# decision.comment         → 审批意见
# decision.revised_amount  → 金额或 None
```

要点：

- 模型类的字段与类型注解即输出结构，枚举用 `Literal`、可空用 `X | None`；
- 返回值为模型实例，属性访问（`decision.decision`），适合字段多、层级深的结构；
- 校验失败同样自动重试；不传 `schema` 时返回原始文本 `str`。

---

## 5. options 白名单

所有执行类原语（agent / human / send / verify / session 构造）的 `options` 逐键白名单校验，**未知键直接抛错**（fail-fast，防拼写错误静默失效）：

| 键 | 语义 | 企业版当前支持 |
| ---- | ---- | ---- |
| `timeout` | 单次调用超时（秒），超时按本次调用失败处理并自动重试 | ✅ 已支持 |
| `model` | 管理员在管理面「Agent资源 → 模型」中配置、并由 Agent 模板引用的模型名称；写错直接报错 | ✅ 已支持 |
| `isolation` | `"worktree"` 在独立的工作副本中执行，产物互不影响 | 暂不支持 |
| `agent_type` | 由第三方 CLI 成员（如 `claude` / `codex`）执行，需管理员在团队配置中启用 | 暂不支持 |
| `agent_template` | 指定团队中的专家成员执行，仅具备该成员被配置的能力 | 暂不支持 |
| `builtin_model` / `effort` | 第三方 CLI 成员的模型与推理力度档位（普通 agent 调用传这两个键会直接报错） | 暂不支持 |

当前企业版支持 `timeout` 与 `model`，其余键随版本演进逐步放开。

注意：`label` / `phase` / `schema` 是**显式关键字参数**，不走 options 包。

使用例子（已支持的键）：

```python
# 指定模型 + 超时：model 为管理面「Agent资源 → 模型」中配置、由 Agent 模板引用的模型名
summary = await agent(
    "为以下内容写一段摘要：" + text,
    schema=SUMMARY,
    label="摘要员",
    options={
        "model": "fast-model",    # 管理面配置的模型名；写错直接报错
        "timeout": 60,            # 单次调用超时（秒）
    },
)
```

---

## 6. 原语总览

脚本可用的全部原语：

| 类别 | 原语 | 说明 |
| ---- | ---- | ---- |
| 单轮执行 | `agent` | 发起一次独立的 agent 任务：临时创建一个带工具的 agent，执行完整的 ReAct 循环，结束后即销毁，跨调用不留记忆。适合一步任务：提取、分类、解释、生成。脚本里用得最多 |
| | `human` | 向真人发起一次提问，流程**暂停等待**回复；回复原文经 LLM 如实格式化为 schema 结构，不编造内容。适合审批、确认、补充信息 |
| 有状态会话 | `agent_session` | 创建一个可多轮对话的 agent，它**记得之前每轮说过什么**，适合需要反复追问、逐步细化的任务。用 `send()` 一轮轮推进 |
| | `human_session` | 同上，但对话对象是真人；真人多次输入之间上下文连续。适合多轮答疑、逐项确认 |
| 编排组合 | `parallel` | 把多个异步调用**同时发起**（各分支通常是对 `agent()` / `human()` 等原语的调用，也可以是嵌套编排或脚本自己的 async 函数），等全部完成才继续往下走。某分支失败时**该分支的结果为 `None`**，其余分支照常完成，parallel 不抛异常——失败项由脚本过滤（`compact()`）或逐个检查（`is None`）处理 |
| | `pipeline` | 把一批数据（如若干文档、若干条目）依次经过多个加工阶段；每条数据**独立流转、互不等待**——一条进入第二阶段时另一条可能还在第一阶段。适合批量处理（逐份文档评审、逐条数据处理） |
| | `map_parallel` / `pmap` | 对一批数据并发应用同一个函数（每条数据一个 item），并自动规避循环变量绑定陷阱 |
| | `workflow` | 在当前脚本里调用**另一个写好的工作流脚本**，把其结果拿回来继续用（只能嵌套一层） |
| | `verify` | 对一份产出做**质量验收**：一组评审人各自独立投票/打分，汇总出通过或不通过的结论。适合产出需要质检把关后才能进入下一阶段的场景 |
| 观测/工具 | `phase` | 声明「现在进入第 X 阶段」——进度卡片与事件播报会显示它，让用户看到流程走到了哪 |
| | `log` | 输出一条过程日志，同样转述给用户，用于交代中间发生了什么 |
| | `budget` | 查询本次运行的 token 消耗情况（已花多少 / 还剩多少），用于脚本内做成本控制 |
| | `compact` / `flatten_filter` | 纯 Python 列表工具：过滤掉 `None`/空值、把嵌套列表展平一层——配合并发原语「失败返回 `None`」的返回值使用 |

各原语的完整签名、参数与行为见下章。

---

## 7. 原语详解与用例

### 7.1 agent —— 单轮任务

```python
value = await agent(prompt, *, label=None, phase=None, schema=None, options=None)
```

| 参数 | 说明 |
| ---- | ---- |
| `prompt` | 完整任务指令。下游 prompt 应**内联上游实际结果**（数据交接靠 prompt 拼接） |
| `label` | 逻辑角色名（如 "资料提取员"），进度展示用 |
| `phase` | 所属阶段（配合 META.phases / `phase()`） |
| `schema` | 结构化输出约束（见「Schema 定义」） |
| `options` | 调优参数包（见「options 白名单」），未知键 fail-fast |

具体例子——带 schema 与不带 schema 两种形态（摘自完整示例）：

```python
email_text = "发件人：finance@corp.com。客户编号 C001 申请 800000 元，发票 INV-001 与 INV-002。"
#   ↑ 待提取的原始邮件文本（示例中直接给出；实际来自 args 或上游产出）

info = await agent(
    "从以下邮件提取客户编号、金额、发票编号，利率用小数：\n" + email_text,
    schema=EXTRACTION,       # dict schema → 返回 dict，字段由 schema 决定（结构写法见「Schema 定义」）
    label="资料提取员",       # 进度展示名
    phase="受理",             # 进度归属阶段
)
if info is None:              # 重试耗尽仍失败 → None，不抛异常，必须显式处理
    return {"status": "failed", "reason": "提取失败"}

note = await agent("用一句话总结上述提取结果", label="小结员")
# 不带 schema → 返回 str（原始文本）
```

**调用外部 MCP 工具**——外部能力经连接器接入后（管理员在管理面配置预置连接器并挂到 Agent 模板，或经连接器广场 / 自定义连接器安装），即进入 agent 可用的工具集；在 prompt 中写明工具名与调用目的即可驱动调用：

```python
result = await agent(
    "使用工单系统 MCP 工具（create_ticket）创建一条工单：标题「……」，"
    "优先级 P2，指派给售后组。创建成功后把返回的工单号写进结果。",
    label="工单处理员", phase="处理",
)
```

要点：

- 工具名以模型侧看到的注册名为准——不确定时先让 agent 列出可用工具确认一次，再把名字固化到脚本；
- prompt 指明 ≠ 工具存在：对应的 MCP 未接入时，agent 只能说明找不到该工具，不会凭空执行。

行为要点：

- **一次 `agent()` 内部是一个完整的 agent 执行过程**：模型可多轮调用工具后再给出最终答案（有迭代上限）；
- **返回值由 schema 类型决定**（pydantic → 实例；dict → dict；None → str）；
- **失败返回 `None`，不抛异常**——必须显式判 None；
- 输出不符合 schema 时自动重试（把校验错误反馈给模型自纠），重试次数耗尽才返回 None；
- 调用结果自动保存，工作流中断后续跑时已完成的调用直接复用、不重新执行；
- **任务执行时可用的工具**：继承团队成员配置的通用工具（文件、shell、skill 等），不具备团队协作类工具（消息、任务板等）；使用 `agent_template` 指定专家成员时，仅具备该成员被配置的能力。

### 7.2 human —— 一次性真人问询

```python
decision = await human(prompt, *, schema=None, label=None, phase=None, options=None)
```

- 问题以卡片形式展示给用户，工作流进入等待回复状态；
- 等待真人回复期间不影响其他并发任务的执行；
- 回复先经一次意图识别（区分「审批决策」与「要求修改脚本重跑」），再转换为 schema 定义的结构（只转述、不编造）；
- 超时或真人按"跳过"→ 本次调用得 `None`。

具体例子——等真人审批决策（摘自完整示例）：

```python
# final_report：待审批的报告正文——上游整合阶段的产出（如 7.3 send 示例的 final）

decision = await human(
    f"调研报告已完成质检，请确认是否通过：\n{final_report[:500]}\n回复'批准'或'驳回：原因'。",
    schema=CONFIRM,         # 真人回复被格式化成 {decision, comment}
    label="终审确认",        # 弹窗标识与审批记录名
    phase="人工确认",        # 进度归属阶段
)
if decision is None:         # 超时或真人按了跳过
    return {"status": "pending_manual_followup"}

if decision["decision"] == "approve":
    ...                      # 批准 → 继续后续阶段
else:
    ...                      # 驳回 → decision["comment"] 里有原因
```

### 7.3 agent_session / human_session —— 有状态多轮会话

#### 7.3.1 会话构建

```python
s = agent_session(*, label=None, phase=None, instructions=None, options=None)
h = human_session(*, label=None, phase=None, instructions=None, options=None)
```

| 参数 | 说明 |
| ---- | ---- |
| `label` / `phase` | 同 `agent()` |
| `instructions` | 本会话的角色指令，整段会话生效 |
| `options` | 同 `agent()` 的 options 包 |

#### 7.3.2 send —— 推进一轮对话

向会话提交一条输入、拿这一轮的回复；上下文跨轮累积，适合需要多轮交互才能完成的任务：迭代修改、逐项确认、追问细化。

`send()` 参数：

| 参数 | 说明 |
| ---- | ---- |
| `prompt` | 本轮输入 |
| `schema` | 结构化本轮回复，规则同 `agent()` |
| `notify` | `True` 时单向推送、返回 `None`（消息仍写入会话上下文） |
| `options` | 同 `agent()` 的 options 包 |

**send 示例**——agent_session 多轮改稿（v1 → notify → v2），以及把会话产出交给评审后按结果返工；两个场景连贯演示 `send()` 的返回值与 `agent()` 返回值用法一致（内联、分支、写进最终返回）：

```python
# summary_text / merged_points：上游调研阶段的产出（见 7.4 parallel 与 7.10 flatten_filter 示例）
# DRAFT / REVIEW：JSON Schema 常量（写法见「Schema 定义」）

# ── agent_session：多轮迭代改稿，后续轮次只说改动点 ──────────
writer = agent_session(label="报告撰写员", phase="整合",
                       instructions="你是调研报告撰写员，输出精炼、结构清晰")

v1 = await writer.send(
    f"基于以下材料写一版报告初稿（500 字内）：\n摘要：{summary_text}\n要点：{merged_points}",
    schema=DRAFT,
)

await writer.send("报告面向管理层读者，请保持该受众定位。", notify=True)
#   单向通知：只把消息写进会话上下文，本轮不产生回复，下一轮 send 时可见

v2 = await writer.send("把风险部分挪到最后并压缩一半。", schema=DRAFT)
#   会话记得 v1，只说改动点即可

# ── 会话产出的后续使用：交给评审，按结果决定是否返工 ─────────
#    v2 为第 2 轮产出的第二版方案（DRAFT 结构，v2['content'] 为正文）
review = await agent(
    f"评审以下方案，指出风险：\n{v2['content']}",   # 数据交接靠 prompt 内联
    schema=REVIEW, label="方案评审员", phase="方案",
)
if review is None:
    return {"status": "failed", "reason": "评审失败"}

if review["passed"]:
    final = v2
else:
    # writer 还记得 v2 的全部上下文，直接说改哪里
    final = await writer.send(f"按评审意见修改：{review['feedback']}", schema=DRAFT)
```

#### 7.3.3 fork —— 复制独立分支

从当前对话状态复制出一个独立分支：多条线要基于**同一份上下文**走不同方向时用（如同一份草稿各探一种改法、对比两套方案）；分叉后各线独立演进、互不影响，无需重新开话并重述历史。fork 本身**不做任何方向判断**——走哪条路由脚本代码决定：对哪个子会话 `send` 什么内容，那条线就怎么演进，不 send 的线停着不动。

`fork()` 参数：

| 参数 | 说明 |
| ---- | ---- |
| `fork_mode` | 五种：`full` / `before` / `after` / `keep_before_compact_after` / `keep_after_compact_before` |
| `keep_rounds` | 按**轮数**切分（一次 `send()` = 一轮）。非 `full` 模式**必须给**，否则抛错；超出实际轮数不报错，警告并退化为 `full` |
| `label` / `phase` / `instructions` / `options` | 缺省时继承父会话对应值 |

**fork 示例**——同一份需求要对比两条技术路线：各自基于相同的上下文独立推演，最后择优。整个例子自洽，可单独运行：

```python
requirement = "搭建内部知识库检索问答服务，需支持权限隔离与离线部署"
#   ↑ 需求文档文本（示例中直接给出；实际来自 args 或上游产出）

# 打开会话，先产出方案骨架（两路线共享的前置上下文）
planner = agent_session(label="架构规划员", phase="方案设计",
                        instructions="你是资深架构师，输出结构化方案")

skeleton = await planner.send(
    f"阅读以下需求，给出实现方案骨架（模块划分与关键决策点）：\n{requirement}",
    schema=DRAFT,
)

# fork：两条技术路线各自继承「需求 + 骨架」上下文；fork 在调用点立即捕获，
# 此后 planner 的 send 不影响这两个子会话
route_a = await planner.fork(fork_mode="full", label="路线A-自研")
route_b = await planner.fork(fork_mode="full", label="路线B-采购")

plan_a = await route_a.send("沿骨架设计自研实现路线，评估工期与风险。", schema=DRAFT)
plan_b = await route_b.send("沿骨架设计采购集成路线，评估工期与风险。", schema=DRAFT)
#   两条线各自演进、互不影响，也不影响 planner

# 择优：把两份方案内联给一个单轮 agent 做对比评审
choice = await agent(
    f"对比以下两份方案，选出更优路线并说明理由：\n"
    f"【路线A-自研】\n{plan_a['content']}\n\n【路线B-采购】\n{plan_b['content']}",
    label="方案评审", phase="方案设计",
)
```

会话生命周期随 run 结束自动收尾，脚本侧无需显式关闭。

行为要点：

- 会话跨轮保留上下文，具备多轮记忆；不具备团队协作能力（消息、任务板等）；
- 每轮对话自动保存，工作流中断后续跑时已完成的轮次直接复用；
- 仅 `agent_session` 支持 fork；human 会话调用直接抛错；
- `human()` = `human_session` 开一次、问一次、即关的语法糖。

### 7.4 parallel —— fork-join 栅栏

```python
results = await parallel(thunks)
```

将一组异步调用**同时发起**（各分支通常是对 `agent()` / `human()` 等原语的调用，也可以是嵌套编排或脚本自己的 async 函数），全部完成才返回。

具体例子（摘自完整示例）——两件独立事项同时办：

```python
# topic：调研主题（args 传入）；good_conclusions：上游 map_parallel + compact 的产出（见 7.6 / 7.10）

results = await parallel([
    lambda: agent(f"基于结论 {good_conclusions} 写 200 字调研摘要。", label="摘要员"),
    lambda: agent(f"列出「{topic}」的主要风险点。", schema=SUMMARY, label="风险员"),
])
summary_text, risk_info = results            # 结果顺序与分支顺序一一对应
if summary_text is None or risk_info is None:
    log("parallel 存在失败分支，使用已完成部分继续")
```

行为要点：

- 分支失败**不抛异常**：该分支结果为 `None`，其余分支照常完成——失败项由脚本过滤（`compact()`）或逐个检查（`is None`）处理，两种模式按失败项是否在关键路径上选择。

### 7.5 pipeline —— 无栅栏流式流水线

```python
reviews = await pipeline(items, *stages)
```

pipeline 入参：

| 参数 | 说明 |
| ---- | ---- |
| `items` | 一批待加工数据（列表）。每个元素即一个 **item**——任意值（字符串、dict、路径、上游 agent 结果均可），如何消费由 stage 决定 |
| `*stages` | 按顺序执行的加工函数（可变位置参数），每个 stage 按 `stage(prev, item, i)` 被调用，返回同步值或 awaitable 均可 |

stage 的三个形参：

| 形参 | 含义 |
| ---- | ---- |
| `prev` | 上一阶段结果（首个 stage 的 `prev` = 原始 item） |
| `item` | 原始项 |
| `i` | item 序号 |

具体例子（摘自完整示例）——三个数据源经过「要点提取 → 可靠性打分」两个阶段：

```python
TOPIC = {                                   # 受理提取的输出结构：标题 / 关键词 / 数据源
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "keywords": {"type": "array", "items": {"type": "string"}},
        "sources": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "keywords", "sources"],
    "additionalProperties": False,
}

# 前置：受理阶段先提取出数据源列表（topic 为 args 传入的调研主题）
plan = await agent(
    f"为调研主题「{topic}」给出报告标题、3 个调研关键词、3 个数据源名称（虚构即可）。",
    schema=TOPIC, label="受理员", phase="受理",
)
# plan = {"title": "…", "keywords": ["…", "…", "…"],
#         "sources": ["数据源一", "数据源二", "数据源三"]}   ← 按 TOPIC schema 解析

SCORE = {                                   # stage 2 打分的输出结构
    "type": "object",
    "properties": {"score": {"type": "number"}, "reason": {"type": "string"}},
    "required": ["score", "reason"],
    "additionalProperties": False,
}

# stage 函数：入参固定为 (prev, item, i)，返回同步值或 awaitable 均可
def extract(source, _, i):
    # stage 1：prev = 原始 item（source）
    return agent(f"数据源「{source}」可提供哪些关于「{topic}」的要点？", label=f"提取-{i + 1}")

def grade(points, source, i):
    # stage 2：prev = stage 1 的返回值；item 仍是原始 source
    return agent(f"评估数据源「{source}」要点（{points}）的可靠性，打 0-1 分。",
                 schema=SCORE, label=f"评分-{i + 1}")

graded = await pipeline(
    plan["sources"],        # items：plan 中的数据源名称数组，每个元素作为一个 item
    extract,                # stage 1
    grade,                  # stage 2
)
# graded = [3 条 {score, reason}]，顺序与 items 一一对应
# 第一个数据源已进 stage 2 时第三个可能还在 stage 1（无栅栏，互不等待）
```

行为要点：

- 无栅栏：item A 到 stage 2 时 item B 可还在 stage 1；
- 某 item 任一 stage 抛异常 → **仅该 item** 结果为 `None`；
- 每条数据的每个阶段自动保存，工作流中断后续跑时按阶段粒度复用。

### 7.6 map_parallel / pmap —— 批量并发

```python
themes = await map_parallel(topics, fn)
```

对一批数据并发应用同一个函数；`pmap` 是 `map_parallel` 的别名。

具体例子（摘自完整示例）——`fn(item, i)` 两参形态与别名用法：

```python
TOPIC = {                                   # 受理提取的输出结构：标题 / 关键词 / 数据源
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "keywords": {"type": "array", "items": {"type": "string"}},
        "sources": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "keywords", "sources"],
    "additionalProperties": False,
}

# 前置：受理阶段提取关键词数组（topic 为 args 传入的调研主题）
plan = await agent(
    f"为调研主题「{topic}」给出报告标题、3 个调研关键词、3 个数据源名称（虚构即可）。",
    schema=TOPIC, label="受理员", phase="受理",
)
# plan["keywords"] = ["关键词一", "关键词二", "关键词三"]

TAKEAWAY = {                                # 每个关键词的结论结构
    "type": "object",
    "properties": {"conclusion": {"type": "string"}},
    "required": ["conclusion"],
    "additionalProperties": False,
}
POINTS = {                                  # 每个关键词的要点结构
    "type": "object",
    "properties": {"points": {"type": "array", "items": {"type": "string"}}},
    "required": ["points"],
    "additionalProperties": False,
}

# map_parallel：每个关键词并行出一句结论（fn(item, i) 两参形态）
conclusions = await map_parallel(
    plan["keywords"],
    lambda kw, i: agent(f"用一句话给出关于「{kw}」的调研结论。",
                        schema=TAKEAWAY, label=f"结论-{i + 1}"),
)

# pmap（= map_parallel 别名）：每个关键词列 2 条要点
point_results = await pmap(
    plan["keywords"],
    lambda kw, i: agent(f"给「{kw}」列 2 条要点", schema=POINTS, label=f"要点-{i + 1}"),
)
```

- `fn` 签名自动适配：`fn(item)` 或 `fn(item, i)`（按位置参数个数判定），免疫循环变量晚绑定陷阱；
- 循环里手写 `lambda: agent(...)` 有晚绑定风险——lint 会警告，改用 `map_parallel` 或 `lambda x=x:` 显式绑定。

### 7.7 workflow —— 内联子工作流

```python
result = await workflow(name_or_path, args)
```

把另一个写好的工作流脚本当子步骤调用，拿回其 `run()` 的返回值；**深度限 1 层**（子脚本里不能再 `workflow()`）。子脚本与主脚本放同一目录；路径参数**用绝对路径**——基于 `__file__` 拼装（相对路径按引擎进程的工作目录解析，而不是主脚本所在目录）。

具体例子（摘自完整示例）——主脚本调用归档子脚本：

```python
from pathlib import Path

ARCHIVE_SCRIPT = str(Path(__file__).resolve().parent / "archive_flow.py")
#   __file__ 为主脚本自身的路径，拼出同目录子脚本的绝对路径

# plan["title"]：受理阶段 agent 返回的报告标题（TOPIC schema，见 7.1 agent 示例）
# 主脚本内：归档阶段调用子脚本，args 用 JSON 字符串（也可以直接传 dict）
receipt = await workflow(ARCHIVE_SCRIPT,
                         json.dumps({"title": plan["title"]}, ensure_ascii=False))
# archive_flow.py 的 run(args) 返回值就是 receipt
```

### 7.8 verify —— 质量验收

```python
verdict = await verify(reviewers, *, threshold=0.85, label=None, phase=None, options=None)
```

对一份产出做质量验收：每个 `Reviewer` 是一次独立的结构化评审调用（并发执行），全部投票汇总为通过 / 不通过的结论。

`Reviewer` 构造（dataclass，`kind` 与 `prompt` 必填）：

| 字段 | 必填 | 说明 |
| ---- | ---- | ---- |
| `kind` | ✅ | `"verdict"`（是/否 + 理由）或 `"score"`（0-1 打分） |
| `prompt` | ✅ | 完整评审指令：写明评审维度与评判标准，并把被评审内容内联进去 |
| `label` / `options` | ❌ | 传给每次评审调用 |
| `role` | ❌ | 仅展示用（verifier / inspector / challenger），判定仅按 `kind` 区分 |

返回值 `VerifyResult`：

| 字段 | 说明 |
| ---- | ---- |
| `passed` | 整轮是否通过（bool），脚本据此分支 |
| `verdict` | 汇总结论；有评审人未投票或票形不合规时为 undecided（`None`）——**绝不静默 pass** |
| `feedback` | 各评审意见的汇总文本，未通过时拿去返工 |
| `votes` | 每个评审人的原始投票（decision / score / feedback） |

判定规则：

| 池 | 规则 |
| ---- | ---- |
| verdict 池 | 任一 fail 即整轮 fail（一票否决） |
| score 池 | 平均分 ≥ `threshold` 才 pass |
| verdict 与 score 混用 | 两池分别判定，任一池不过即整轮不过 |
| 未投票 / 畸形票 | undecided，**绝不静默 pass** |

具体例子（摘自完整示例）——先构建评审人，再作为入参验收，未通过则返工：

```python
# full_version：整合阶段产出的报告正文（fork 详版线的产出，见 7.3 fork 示例）
# writer / v2：7.3 send 示例中的会话与第 2 轮产出（返工时回会话改稿）

# 先构建评审人
structure_reviewer = Reviewer(
    kind="verdict",
    prompt=f"以下报告是否包含摘要、结论与风险三部分？回答是/否并说明。\n{full_version['content']}",
)
quality_reviewer = Reviewer(
    kind="score",
    prompt=f"为以下报告的完整性打 0-1 分。\n{full_version['content']}",
)

# 再作为入参执行验收，按结果分支
verdict = await verify(
    [structure_reviewer, quality_reviewer],
    threshold=0.8, label="报告验收", phase="质检",
)
if not verdict.passed:
    log(f"验收未通过：{verdict.feedback}")
    fixed = await writer.send(f"按验收意见修改：{verdict.feedback}", schema=DRAFT)
    final_report = fixed["content"] if fixed else v2["content"]
else:
    final_report = full_version["content"]
```

组织建议：

- **轻量验收**：1 个 verdict reviewer 即可——只把关「能不能过」；
- **关键交付**：verdict + score 组合——结构把关 + 质量打分，`threshold` 控制及格线；
- **开放式产出**：再加一个挑战者视角的 reviewer（`role="challenger"`），专门找漏洞与反例；
- verify 是**单次判定**：不通过时由脚本组织返工（改稿 / 修复），完成后**再调一次 verify** 复验——返工循环由脚本代码驱动；
- 每个 reviewer 是独立的 agent 调用（各自的结果独立保存），续跑时已完成的评审直接复用。

### 7.9 phase / log / budget —— 阶段标记、日志与预算

```python
phase("人工审批")           # 标记当前阶段，进度卡片会显示它
log("已通知审批人，等待回复")   # 诊断日志，转述给用户

budget.total                 # 本次运行的预算上限（None = 未配置）
budget.spent()               # 已消耗 token
budget.remaining()           # 剩余（无上限时 None）
```

具体例子（摘自完整示例）：

```python
# topic：args 传入的调研主题
phase("受理")
log(f"[演示] 收到调研任务：{topic}")
...
log(f"当前已消耗 token：{budget.spent()}（预算上限：{budget.total}）")
```

- `phase(title)` 与 META 的 `phases` 清单对应，建议每阶段入口先声明；
- `log(message)` 的内容会作为过程日志转述给用户，用于交代中间发生了什么。

### 7.10 compact / flatten_filter —— 列表清洗

**compact(xs) —— 滤掉列表里的 falsy 元素**（`None`、空串、`0`、`[]`、`False`）：

| 参数 | 说明 |
| ---- | ---- |
| `xs` | 一个列表，典型是并发原语的返回值 |

```python
results            # ["A 摘要", None, "C 摘要"]（parallel 三分支，中间失败）
compact(results)   # → ["A 摘要", "C 摘要"]：失败占位的 None 丢弃，顺序不变
```

**flatten_filter(xs) —— 展平一层 + 过滤**：

| 参数 | 说明 |
| ---- | ---- |
| `xs` | 一个「列表的列表」：每个元素应是一个子列表；子列表为 `None` 时跳过 |

```python
key_points                    # [["a1", "a2"], None, ["c1"]]（分支失败为 None）
flatten_filter(key_points)    # → ["a1", "a2", "c1"]
#   每个子列表的元素展平进同一层；None 子列表与 falsy 元素一并丢弃
```

具体例子（摘自完整示例）——两者在脚本中的实际配合：

```python
TOPIC = {                                   # 受理提取的输出结构：标题 / 关键词 / 数据源
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "keywords": {"type": "array", "items": {"type": "string"}},
        "sources": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "keywords", "sources"],
    "additionalProperties": False,
}

# 前置：受理阶段提取关键词数组（topic 为 args 传入的调研主题）
plan = await agent(
    f"为调研主题「{topic}」给出报告标题、3 个调研关键词、3 个数据源名称（虚构即可）。",
    schema=TOPIC, label="受理员", phase="受理",
)
# plan["keywords"] = ["关键词一", "关键词二", "关键词三"]

TAKEAWAY = {                                # 每个关键词的结论结构
    "type": "object",
    "properties": {"conclusion": {"type": "string"}},
    "required": ["conclusion"],
    "additionalProperties": False,
}
POINTS = {                                  # 每个关键词的要点结构
    "type": "object",
    "properties": {"points": {"type": "array", "items": {"type": "string"}}},
    "required": ["points"],
    "additionalProperties": False,
}

# compact：清洗 map_parallel 的结果——失败分支的 None 直接丢弃
conclusions = await map_parallel(
    plan["keywords"],
    lambda kw, i: agent(f"用一句话给出关于「{kw}」的调研结论。",
                        schema=TAKEAWAY, label=f"结论-{i + 1}"),
)
good_conclusions = compact(conclusions)

# flatten_filter：清洗 pmap 的结果——每个分支返回要点子列表，失败分支为 None
point_results = await pmap(
    plan["keywords"],
    lambda kw, i: agent(f"给「{kw}」列 2 条要点", schema=POINTS, label=f"要点-{i + 1}"),
)
merged_points = flatten_filter([r["points"] if r else None for r in point_results])
#   失败分支置 None → flatten_filter 展平一层并跳过 None 子列表
```

两个函数都是纯 Python 操作：不调用模型、不产生额外消耗。

---

## 8. 硬性约束

写脚本必须遵守（违反轻则警告、重则启动即失败）：

1. **META 纯字面量**：不能含函数调用、变量、f-string（框架强校验）；
2. **确定性**：脚本中禁用时间、随机数等非确定性调用（如 `datetime.now()`、`random`）——相关值一律通过 **args 传入**（例如把固定的业务日期作为 args 或常量写进脚本）。框架检查到会警告或拒绝启动；
3. **外部数据经原语获取**：脚本内不做网络请求 / 文件读写 / 数据库访问——需要外部数据一律通过 `agent()` / `human()` 原语获取；
4. **`agent()` 返回 None 必须显式处理**：失败不抛异常，静默 None 会污染下游；
5. **lambda 晚绑定**：推导式/循环里裸 `lambda: agent(...)` 会警告，用 `map_parallel` 或 `lambda x=x:`；
6. **依赖库需运行环境可用**：脚本 import 的依赖库需在运行环境中已安装；业务框架不经 import 进入脚本（需要的能力一律经原语/args 进入脚本）。

---

## 9. 使用示例

以下两个脚本覆盖全部原语，业务为「小调研报告」：受理 → 调研 → 整合 → 质检 → 人工确认 → 归档。两个文件放**同一目录**（主脚本经 `workflow()` 用基于 `__file__` 拼装的绝对路径引用子脚本）。

### 9.1 主脚本 all_primitives_demo.py

```python
"""全原语演示：小调研报告的受理 → 调研 → 整合 → 质检 → 人工确认 → 归档。

使用：与 archive_flow.py 放同一目录，随 query 提供给 agent 运行，
args 传 JSON 字符串，如 {"topic":"远程办公效率工具"}。
"""

import json
from pathlib import Path

from swarmflow import (
    agent, agent_session, budget, compact, flatten_filter, human,
    human_session, log, map_parallel, parallel, phase, pipeline, pmap,
    verify, workflow, Reviewer,
)

# 子脚本绝对路径：workflow() 的相对路径按引擎进程工作目录解析，
# 用 __file__ 拼装主脚本同目录下子脚本的绝对路径，不依赖运行时 CWD。
ARCHIVE_SCRIPT = str(Path(__file__).resolve().parent / "archive_flow.py")


META = {
    "name": "all-primitives-demo",
    "description": "全原语演示：调研报告的生成、质检与人工确认",
    "phases": [
        {"title": "受理"},
        {"title": "调研"},
        {"title": "整合"},
        {"title": "质检"},
        {"title": "人工确认"},
        {"title": "归档"},
    ],
}


TOPIC = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "keywords": {"type": "array", "items": {"type": "string"}},
        "sources": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "keywords", "sources"],
    "additionalProperties": False,
}
SCORE = {
    "type": "object",
    "properties": {"score": {"type": "number"}, "reason": {"type": "string"}},
    "required": ["score", "reason"],
    "additionalProperties": False,
}
TAKEAWAY = {
    "type": "object",
    "properties": {"conclusion": {"type": "string"}},
    "required": ["conclusion"],
    "additionalProperties": False,
}
SUMMARY = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "risks": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary", "risks"],
    "additionalProperties": False,
}
POINTS = {
    "type": "object",
    "properties": {"points": {"type": "array", "items": {"type": "string"}}},
    "required": ["points"],
    "additionalProperties": False,
}
DRAFT = {
    "type": "object",
    "properties": {"content": {"type": "string"}},
    "required": ["content"],
    "additionalProperties": False,
}
CONFIRM = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["approve", "reject"]},
        "comment": {"type": "string"},
    },
    "required": ["decision", "comment"],
    "additionalProperties": False,
}
PREF = {
    "type": "object",
    "properties": {"style": {"type": "string"}},
    "required": ["style"],
    "additionalProperties": False,
}


async def run(args):
    config = json.loads(args or "{}")
    if not isinstance(config, dict) or set(config) - {"topic"}:
        raise ValueError("args只支持topic")
    topic = config.get("topic", "远程办公效率工具")

    # ── 受理 ── agent + options + log ─────────────────────────────
    phase("受理")
    log(f"[演示] 收到调研任务：{topic}")
    plan = await agent(
        f"为调研主题「{topic}」给出报告标题、3 个调研关键词、3 个数据源名称（虚构即可）。",
        schema=TOPIC, label="受理员", phase="受理",
        options={"timeout": 60},          # options：单次调用超时（秒）
    )
    if plan is None:
        return {"status": "failed", "reason": "受理提取失败"}

    # ── 调研 ── pipeline / map_parallel / pmap / parallel / compact / flatten_filter
    phase("调研")

    # pipeline：每个数据源独立经过「要点提取 → 可靠性打分」两个阶段
    def extract(source, _, i):
        # stage 1：prev = 原始 item（source）
        return agent(f"数据源「{source}」可提供哪些关于「{topic}」的要点？", label=f"提取-{i + 1}")

    def grade(points, source, i):
        # stage 2：prev = stage 1 的返回值；item 仍是原始 source
        return agent(f"评估数据源「{source}」要点（{points}）的可靠性，打 0-1 分。",
                     schema=SCORE, label=f"评分-{i + 1}")

    graded = await pipeline(plan["sources"], extract, grade)

    # map_parallel：每个关键词并行出一句结论（fn(item, i) 两参形态）
    conclusions = await map_parallel(
        plan["keywords"],
        lambda kw, i: agent(f"用一句话给出关于「{kw}」的调研结论。",
                            schema=TAKEAWAY, label=f"结论-{i + 1}"),
    )
    good_conclusions = compact(conclusions)      # 失败分支的 None 直接丢弃

    # pmap（= map_parallel 别名）：每个关键词列 2 条要点
    point_results = await pmap(
        plan["keywords"],
        lambda kw, i: agent(f"给「{kw}」列 2 条要点", schema=POINTS, label=f"要点-{i + 1}"),
    )
    merged_points = flatten_filter([r["points"] if r else None for r in point_results])
    #   失败分支置 None → flatten_filter 展平一层并跳过 None 子列表

    # parallel：两件独立事项同时办（摘要用无 schema 文本 / 风险用 schema）
    results = await parallel([
        lambda: agent(f"基于结论 {good_conclusions} 写 200 字调研摘要。", label="摘要员"),
        lambda: agent(f"列出「{topic}」的主要风险点。", schema=SUMMARY, label="风险员"),
    ])
    summary_text, risk_info = results            # 失败的一方是 None
    if summary_text is None or risk_info is None:
        log("parallel 存在失败分支，使用已完成部分继续")

    # ── 整合 ── agent_session(send 多轮 / notify) / budget / fork ──────────
    phase("整合")
    writer = agent_session(label="报告撰写员", phase="整合",
                           instructions="你是调研报告撰写员，输出精炼、结构清晰")
    v1 = await writer.send(
        f"基于以下材料写一版报告初稿（500 字内）：\n摘要：{summary_text}\n"
        f"风险：{risk_info['risks'] if risk_info else '无'}\n要点：{merged_points}",
        schema=DRAFT,
    )
    if v1 is None:
        return {"status": "failed", "reason": "初稿生成失败"}

    await writer.send("报告面向管理层读者，请保持该受众定位。", notify=True)
    #   单向通知：只写进会话上下文，本轮不产生回复

    v2 = await writer.send("把风险部分挪到最后并压缩一半。", schema=DRAFT)
    #   会话记得 v1，只说改动点
    if v2 is None:                        # 压缩轮失败降级，沿用初稿继续
        v2 = v1

    log(f"当前已消耗 token：{budget.spent()}（预算上限：{budget.total}）")

    # fork：从同一上下文分出两条独立线
    detailed = await writer.fork(fork_mode="full", label="详版线")
    brief = await writer.fork(fork_mode="full", label="精简线")
    full_version = await detailed.send("在当前稿基础上扩写到 800 字，补充细节。", schema=DRAFT)
    if full_version is None:              # 扩写轮失败降级，沿用压缩版参与质检与定稿
        full_version = v2
    brief_version = await brief.send("在当前稿基础上压缩成 150 字执行摘要。", schema=DRAFT)
    #   精简线失败（None）不影响主流程，仅在最终返回处判空降级

    # ── 质检 ── verify + Reviewer ─────────────────────────────────
    phase("质检")
    verdict = await verify(
        [
            Reviewer(kind="verdict",
                     prompt=f"以下报告是否包含摘要、结论与风险三部分？回答是/否并说明。\n{full_version['content']}"),
            Reviewer(kind="score",
                     prompt=f"为以下报告的完整性打 0-1 分。\n{full_version['content']}"),
        ],
        threshold=0.8, label="报告验收", phase="质检",
    )
    if not verdict.passed:
        log(f"验收未通过：{verdict.feedback}")
        fixed = await writer.send(f"按验收意见修改：{verdict.feedback}", schema=DRAFT)
        final_report = fixed["content"] if fixed else v2["content"]
    else:
        final_report = full_version["content"]

    # ── 人工确认 ── human / human_session ─────────────────────────
    phase("人工确认")
    decision = await human(
        f"调研报告已完成质检，请确认是否通过：\n{final_report[:500]}\n"
        "回复'批准'或'驳回：原因'。",
        schema=CONFIRM, label="终审确认", phase="人工确认",
    )
    if decision is None:                          # 超时 / 真人跳过
        return {"status": "pending_manual_followup", "report": final_report}

    if decision["decision"] == "reject":
        talk = human_session(label="返工沟通", phase="人工确认")
        detail = await talk.send(f"驳回原因「{decision['comment']}」具体指哪一部分？", schema=PREF)
        fmt = await talk.send("明白，你希望报告采用什么呈现方式？", schema=PREF)
        #   第 2 轮时真人可看到第 1 轮的往来；真人跳过 / 超时的轮次为 None，取值前判空
        log(f"返工沟通：{detail['style'] if detail else '未回复'} / "
            f"{fmt['style'] if fmt else '未回复'}")
        return {"status": "rejected", "report": final_report, "followup": [detail, fmt]}

    # ── 归档 ── workflow（嵌套子工作流，深度限 1 层）──────────────────
    phase("归档")
    receipt = await workflow(ARCHIVE_SCRIPT,
                             json.dumps({"title": plan["title"]}, ensure_ascii=False))
    #   子脚本与主脚本放同一目录，经 ARCHIVE_SCRIPT 绝对路径引用；其 run(args) 的返回值就是 receipt

    log("[演示] 全流程完成")
    return {
        "status": "completed",
        "title": plan["title"],
        "final_report": final_report,
        # 精简线失败时 brief_version 为 None：判空降级，不让异常冲掉已完成的审批与归档
        "brief_version": brief_version["content"] if brief_version else None,
        "sources_graded": graded,
        "conclusions": [c["conclusion"] for c in good_conclusions],
        "review": {"passed": verdict.passed, "feedback": verdict.feedback},
        "human_decision": decision,
        "archive_receipt": receipt,
    }
```

### 9.2 子脚本 archive_flow.py

```python
"""归档子工作流：生成归档摘要与回执（由主脚本 all_primitives_demo.py 经 workflow() 调用）。"""

import json
from swarmflow import agent, log, phase


META = {
    "name": "all-primitives-demo-archive",
    "description": "归档子流程：为报告生成归档摘要与回执",
}

RECEIPT = {
    "type": "object",
    "properties": {
        "archive_id": {"type": "string"},
        "digest": {"type": "string"},
    },
    "required": ["archive_id", "digest"],
    "additionalProperties": False,
}


async def run(args):
    config = json.loads(args or "{}")
    title = config.get("title", "未命名报告") if isinstance(config, dict) else "未命名报告"

    phase("归档")
    log(f"[演示] 归档报告：{title}")
    receipt = await agent(
        f"为报告「{title}」生成一个归档编号（格式 ARCH-加 4 位数字）和一句话归档摘要。",
        schema=RECEIPT, label="归档员", phase="归档",
    )
    if receipt is None:
        return {"status": "failed", "reason": "归档失败"}
    return {"status": "archived", **receipt}
```

### 9.3 可执行 query

准备好两个脚本后，用以下 query 发起运行：

```text
请使用 swarmflow 执行一次演示工作流：使用给定的 all_primitives_demo.py 与 archive_flow.py 两个脚本（保持同目录，archive_flow.py 是主脚本引用的子脚本，缺了它最后阶段会失败），运行主脚本 all_primitives_demo.py，args 为 {"topic":"远程办公效率工具"}；发起新工作流，不使用旧 run_id 续跑；不要改写脚本；不要代替我审批，人工确认弹窗等待我本人回复；若无法读取脚本内容，请明确提示我上传，不要假装已读取或运行；不循环轮询，等待最终结果自动回传后转述。
```

