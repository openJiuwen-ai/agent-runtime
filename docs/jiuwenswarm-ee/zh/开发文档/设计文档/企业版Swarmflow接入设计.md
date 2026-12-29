# 企业版 Swarmflow接入设计方案


## 1. 背景与目标

具备 Team Leader 发起 Swarmflow 的工具、工作流引擎、Worker、有状态会话、并发治理、Token 预算、Journal/WAL，以及 Web 运行树、工作流图和控制入口。

目标是让企业用户在现有 Team 会话中使用受控的工作流，完成串行、并行任务，观察执行并进行基本控制。

```text
管理员配置是否允许、默认启用、并发和预算
    → 沿现有企业配置链路生效
    → 用户进入 Team 会话
    → Leader 调用 Swarmflow
    → Worker 使用企业授权能力执行
    → Web 展示运行进度和结果
    → 用户按需暂停、恢复、停止或回答流程问题
```


## 2. 当前实现基础

### 2.1 核心引擎

```text
agent-core/openjiuwen/agent_teams/workflow/
├── tool_swarmflow.py
├── runner.py
├── concurrency.py
├── engine/
│   ├── loader.py
│   ├── runner.py
│   ├── primitives.py
│   ├── journal.py
│   └── runtime.py
└── backends/
    ├── team_worker_backend.py
    ├── avatar_session_backend.py
    └── _member_spec.py
```

工作流使用 Python 模块和编排原语。普通 `agent()` 调用派生临时 Worker，不作为长期 Teammate 进入普通任务认领和消息协调循环；单个 Worker 内部仍可进行多次模型和工具调用。有状态会话需独立验证其能力派生和恢复路径。


## 3. 总体架构

```text
管理员
    │
    ▼
Manager：现有 Agent/Team 模板
    └── Swarmflow 参数配置
            │
            ▼
      模板、参数下发
            │
            ▼
        Gateway
            │
            ▼
企业 AgentServer Pod
    ├── 当前租户、用户和会话上下文
    ├── 企业模型、MCP、Skill、权限和沙箱
    └── Team Leader
            │
            ▼
       SwarmflowTool
            │ 后台启动
            ▼
       Swarmflow 引擎
            ├── Worker A
            ├── Worker B
            └── Worker C
            │
            ├── Journal / WAL / 产物持久化
            └── 运行事件、控制和结果
                    │
                    ▼
                结果与运行状态展示
                         ├── 运行树
                         ├── 工作流图
                         ├── 节点详情
                         └── 暂停 / 恢复 / 停止
```


## 4. 管理面设计

### 4.1 目标与入口

在现有 Agent/Team 模板增加 Swarmflow 配置区。管理员能配置能力开关、默认启用及限额，并沿现有模板引用分配给实例。

### 4.2 管理面参数配置

| 参数 | 含义 | 范围与行为 |
| --- | --- | --- |
| 允许使用 Swarmflow | 企业能力门禁 | 企业禁止时客户端不能强制开启 |
| 默认启用 | 新会话缺省选择 | 仅在企业允许时有效 |
| `max_workflows` | 同时运行的工作流数 | 同一 Leader；达到上限拒绝新的启动请求 |
| `agents_per_run` | 单工作流 Agent 调用并发 | 单 Run；达到上限等待 |
| `max_agents_total` | 工作流 Agent 总并发 | 同一 Leader 下所有 Run 共享；达到上限等待 |
| `swarmflow_budget` | 现有 Token 预算 | 沿现有会话token消耗设置 |

示意：允许使用、默认启用；max_workflows=2、agents_per_run=3、max_agents_total=4。上述数值不是建议的生产默认值，默认策略在基线验证后确定。

### 4.3 并发作用域

```text
用户 A
    ├── Session 1 / Leader 1 → 独立并发管理器
    │      ├── Run A → 单 Run 并发门禁
    │      └── Run B → 单 Run 并发门禁
    └── Session 2 / Leader 2 → 独立并发管理器
           ├── Run C → 单 Run 并发门禁
           └── Run D → 单 Run 并发门禁
```

这三个参数不是用户跨 Session 的累计上限。

### 4.4 等待语义：不新增排队超时

现有 `RunAgentAdmission.acquire()` 先获取单 Run Semaphore，再获取 Leader 共享 Semaphore，无独立排队时限。

```text
准备 Agent 调用
    → 等待单 Run 名额
    → 等待 Leader 总名额
    → 获得名额
    → 执行 Backend 调用
```

- 释放一个名额即可放行一个符合条件的调用，不必等待所有 Worker 完成。
- 暂停、停止按现有取消机制中断等待。
- 现有 `agent(timeout=...)` 在取得名额后的执行尝试中生效，不包含之前排队时间。


## 5. 用户面设计

### 5.1 已有能力复用

| 用户能力 | 处理方式 |
| --- | --- |
| Team 聊天提出任务 | 复用现有入口 |
| Leader 选择并运行 Swarmflow | 复用现有工具 |
| 串行、并行流程 | 复用引擎 |
| 运行树、图、节点输入输出与调用记录 | 复用已有组件 |
| 进度、状态、预算提示 | 复用已有事件 |
| 暂停、同实例恢复、停止 | 复用并验证企业路由 |
| 人工提问及回复 | 复用并验证运行归属 |
| 历史查看和页面刷新 | 复用快照与已有加载流程 |

### 5.2 增量适配

1. 企业禁止时隐藏或禁用 Swarmflow 启用入口。
2. 现有预算选项只能在企业上限内收紧，或显示为只读。
3. 展示未授权、工作流启动并发满、预算耗尽、运行中断等明确原因。
4. Worker 等待名额不是失败；复用已有 pending 等状态。

```text
用户进入企业 Team 会话
    → 加载管理面有效策略
    ├── 允许 → 现Swarmflow 交互 → 执行、观察、控制
    └── 禁止 → 不提供可执行入口，提示由管理员配置
```


## 6. 租户上下文、路径和持久化

### 6.1 上下文贯通

启动 Run、派生 Worker、模型和工具调用、事件发送、Journal 写入、暂停恢复必须保持一致的租户、Team、session 和 run 关联。

### 6.2 数据存储

```text
当前企业租户工作区
    └── 当前 Team / Session 的工作流数据
        ├── 脚本及输入记录
        ├── journal-<run_id>.jsonl
        ├── wal/<run_id>.wal
        └── 相关产物
```


## 7. 正常执行及异常处理

### 7.1 正常流程

```text
1. 企业用户进入 Team 会话
    → 2. 读取有效企业策略并合并会话偏好
    → 3. 装配现有 Team 和 Swarmflow 工具
    → 4. Leader 选择受控工作流
    → 5. 工作流启动门禁检查
    → 6. 绑定后台上下文，启动 Run
    → 7. Worker 等待并获得并发名额
    → 8. 使用企业授权模型和工具执行
    → 9. 写入记录、发送进度
    → 10. 完成/失败回灌 Leader
    → 11. 释放名额和活跃占用
```

### 7.2 异常语义

| 情况 | 首版行为 |
| --- | --- |
| 企业禁止 | 不允许新启动 |
| max_workflows 已满 | 明确拒绝新工作流 |
| agents_per_run/max_agents_total 已满 | 沿现有机制等待，不新增排队超时 |
| 等待期间暂停/停止 | 沿现有取消传播中断 |
| Token 预算耗尽 | 沿现有预算终止语义显示原因 |



### 样例

```text
串行：需求提取 → 分析 → 报告

并行：研究任务 → 分支 A / 分支 B / 分支 C → 汇总

交互：初步分析 → 人工补充 → 最终结果
```

