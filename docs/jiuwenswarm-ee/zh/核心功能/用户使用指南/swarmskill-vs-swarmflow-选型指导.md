# SwarmSkill vs SwarmFlow 选型指导

## 0. 概述

- 流程靠临场判断、不确定性强 → SwarmSkill:把流程写成说明书,Leader 照着现场编排
- 流程可预测、批量并发要管住 → SwarmFlow:把流程写成代码,引擎逐行执行

---

## 1. 两种范式差异

| 维度 | SwarmSkill | SwarmFlow |
|---|---|---|
| **载体** | SKILL.md + workflow.md + bind.md + roles/*.md(自然语言契约) | Python flow 脚本 + META phases 声明(四算子 DSL) |
| **编排者** | Leader LLM:读说明书 → build_team → spawn_teammate → create_task 派工 → 审核结论 | 确定性引擎:逐行执行 flow 代码,LLM/人只是节点算子 |
| **核心原语** | 角色(Role)+ 任务(Task)+ ask_user(人审)+ send_message | `agent()`(单次任务)/ `agent_session()`(多轮会话)/ `human()`(单次人审)/ `human_session()`(多轮人审)+ `phase()` / `log()` |
| **分支/循环/并行** | LLM 按说明临场决策(软约定) | 代码写死:for / parallel / 嵌套 phase(硬路径) |
| **人审保障** | 契约约定"必须 ask_user"(模型遵守,理论上可被绕) | `human()` 算子是流程结构本身,**不回复就不往下走** |
| **执行一致性** | 同输入可能不同路径(取决于模型理解) | 同代码同路径,可重放、可回归对比 |
| **可观测性** | 会话消息流 + 角色结果文件(JSON + 证据) | WorkflowRun 状态机:phases / agents / progress 事件(AGENT_STARTED、human_prompt、human_replied),前端有流程级监控 |
| **资源治理** | bind.md 约束(team_size、max_parallel——软约束) | 三层并发 governor(L1 单 Leader 并发 run 数 / L2 单 run agent 数 / L3 总 agent 硬上限)+ team 级 token 预算(swarmflow_budget)——**硬约束** |
| **企业管控** | 无专门策略层 | 集群级 team_swarmflow_policy(allowed / default_enabled / 各级上限 / budget;按 user/group/bot 匹配;fail-closed) |
| **变更成本** | 改 markdown,即改即生效 | 改代码,要测试和回归;不想手写也可以用 swarmskill-creator 从 swarm-skill 的 markdown 生成 flow 脚本 |
| **平台默认态** | 默认可用 | `enable_swarmflow` 默认 **false**,需显式开启且过企业策略 |

---

## 2. 判断流程

```
Q1 流程路径能否预先穷举?(所有分支点都可枚举)
 ├─ 否(要靠临场判断) ──────────────→ SwarmSkill
 └─ 是 → Q2

Q2 是否要求每次执行路径完全一致(合规审计/回归可比/重放)?
 ├─ 否(允许模型灵活) ─────────────→ SwarmSkill
 └─ 是 → Q3

Q3 人工确认是否必须"结构上不可绕过"?
 ├─ 只需"约定必须问"(礼貌性确认) ──→ SwarmSkill(ask_user 够用)
 └─ 必须"代码上必经"(强监管门禁) ──→ SwarmFlow(human 算子)→ Q4

Q4 是否需要精确的并发/预算控制(批量、限流、成本封顶)?
 ├─ 否(单件加工) ─────────────────→ 两者皆可,偏 SwarmSkill
 └─ 是 → SwarmFlow(governor + budget)

Q5 流程变更频率与维护者?
 ├─ 经常变 / 业务人员维护 ──────────→ SwarmSkill
 └─ 稳定 / 工程团队维护 ────────────→ SwarmFlow
```

**总结：**
```
(1)路径确定
(2)人审必须过
(3)并发要管住
只要以上三点有一个必须满足，就用swarmflow；
如果都不需要满足，SwarmSkill 就够了。
```
---

## 3. 场景速查表

### 选 SwarmFlow 的典型场景

| 场景 | 原因 |
|---|---|
| **批量流水线**:一次处理 N 封邮件 / N 张工单 / 定时巡检 | for 循环 + parallel + governor 限流,skill 做不到受控并发 |
| **强合规流程**:审批链、金融开户、监管报送 | 路径确定可重放,human 算子保证人审不可绕,每步有 WorkflowRun 留痕 |
| **成本敏感的批量任务** | swarmflow_budget 封顶 token;agents_per_run 控制单次资源 |
| **需要多轮追问的节点** | agent_session(带状态的 agent 节点,多轮交互) |
| **流程可视化监控需求** | WorkflowRun 状态机 + phases 渲染,运维看得见每个节点状态 |
| **嵌套流程/子流程编排** | 代码天然支持(nested_phase / parent_phase) |

### 选 SwarmSkill 的典型场景

| 场景 | 原因 |
|---|---|
| **单件深加工**:一次只处理一件,没有批量可并行 | max_parallel=1,flow 的并发治理没有收益;前提是路径本身也写不出来 |
| **探索型/半结构化任务** | 边看边判断(分类边界模糊、匹配失败要临场查)——写不出确定的 if |
| **长尾分支** | 分支无法穷举,说明书只需描述原则,LLM 临场应对 |
| **流程还在演化** | 改 md 即生效,试错成本低;写 flow 每次变更都是代码返工 |


## 4. 示例

### 示例一(适合 SwarmSkill):排查一个偶发的接口超时

使用**swarmskill**原因:下一步查什么,取决于上一步发现了什么。监控看不出异常就查日志，日志仍然没异常就对比变更记录

——这种场景无法穷举分支，需要靠LLM临场判断

skill 骨架(节选):

```markdown
# SKILL.md(节选)
---
name: incident-hunter
kind: swarm-skill
roles:
  - id: metric-probe        # 看监控:圈定超时的时间窗
  - id: log-detective       # 翻日志:找时间窗内的异常和上下文
  - id: code-archaeologist  # 查代码:比对这段时间合入了什么
---

# workflow.md(节选,写原则,不写死步骤)
- 沿"监控 → 日志 → 变更"三条线往下钻,先后顺序由 Leader 临场定
- 每个假设必须有证据;证据断了就换方向,不许硬猜
- 找到根因或三条线穷尽,收口出结论报告,ask_user 确认后结束

# bind.md(节选)
max_parallel_teammates: 2     # 两条线最多同时挖
total_wall_clock_budget: 30 min
```

### 示例二(适合 SwarmFlow):30 个网点的月度经营月报

使用**swarmflow**原因:每个网点的动作一模一样,每月固定跑一次,要留痕、要控成本,报表出了问题要能定位到是哪一步。

flow 骨架(节选):

```python
# scripts/workflow.py(节选,有简化)
from swarmflow import agent, human, log, map_parallel, phase

MAX_SHOPS = 30

async def run(args):
    shops = args["shops"][:MAX_SHOPS]                  # 上限写死,超了记日志
    phase("draft")
    reports = await map_parallel(shops, make_monthly_report)   # 30 个网点并行:取数、算指标、成文
    phase("review")
    ok = await human("30 份月报已生成,抽检确认后群发")   # 人不点头,一封都不发
    if ok is None or not ok.get("approved"):
        return {"status": "cancelled"}
    phase("send")
    return {"status": "complete", "count": len(reports)}
```

口径统一、可重放、每份留痕,token 有 budget 封顶。如果报表口径要改，改代码走回归——换来的是以后每一次跑结果都一样。

---

## 5. 混合模式

外层 SwarmFlow 定骨架,内层节点调 SwarmSkill:

```
flow(phase("批量收件")):
    for mailbox in mailboxes:          # 确定性:遍历
        agent(skill="arp-agent1", case=…)   # 判断力:角色内处理
    human("汇总确认", options=…)        # 结构性:终审门
```

- flow 负责:阶段划分、并行度、人审门、预算封顶
- skill 负责:单件内部的多步判断、角色协作、证据链

建议的路线:
1. 先用 SwarmSkill 把业务跑通,顺手把角色契约固定下来
2. 流程稳了,再把骨架(阶段、并行、人审、预算)搬进 SwarmFlow
3. 角色和步骤契约不用重写,skill 文件直接当节点的 instructions 用

---

## 附:一页速查卡

```
┌─────────────────────────────────────────────────┐
│  判断力密集、流程常变、单件深加工 → SwarmSkill    │
│  确定性密集、批量并行、强合规硬门禁 → SwarmFlow  │
│  大系统 → 外层 Flow 骨架 + 内层 Skill 节点       │
│  拿不准 → 先 Skill 跑通,稳定后迁 Flow           │
└─────────────────────────────────────────────────┘
```
