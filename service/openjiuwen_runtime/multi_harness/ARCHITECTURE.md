# 多 Harness 宿主框架：架构说明

这份文档给第一次接触这个框架的人看。第 1 到 7 节讲框架本身，第 8 节拿 Claude Code 举一个接入的例子（目前也只接了这一家），第 9 节讲租户隔离，第 10 节是现状。

全文统一用这几个词：

- **harness**：真正干活的 agent 程序，比如 Claude Code。
- **宿主**：承载 harness 的那一层，就是这个框架和跑它的服务进程。
- **适配器**：为某一家 harness 写的接入代码。
- **一轮**：用户发一句话，到回答结束。
- **租户**：一组"组织、机器人、用户"对应的使用空间，见第 9 节。

各节写的都是现在的代码。

## 1. 要解决什么问题

企业版原来只有一种 agent server，内核是自研的 agent core。想换一个 harness 来干活，宿主这边的东西就得重做一遍：会话管理、事件转发、停止、检查点、权限。每接一家重来一遍。

这个框架把其中和具体 harness 无关的部分收在一起。接一家新的 harness，只要写一个适配器，说清楚三件事：怎么把它启动起来，一轮对话怎么跑，怎么停。

目前接了 Claude Code，在开发集群上走通了 Web 对话。

## 2. 整体结构

```mermaid
flowchart TB
    GW["agent-gateway"]
    subgraph framework[" "]
        APP["app：HTTP 端点"]
        WIRE["wire：对外事件和格式"]
        HOST["host：会话、检查点、历史"]
        KIT["kit：公共实现"]
        CONTRACT["contract：契约"]
        PROV["providers：适配器"]
    end
    CLI["厂商的 CLI 或 SDK"]
    DB["共享数据库"]

    GW --> APP
    APP --> WIRE
    APP --> HOST
    HOST --> KIT
    PROV --> KIT
    PROV --> CONTRACT
    KIT --> CONTRACT
    WIRE --> CONTRACT
    HOST --> CONTRACT
    PROV --> CLI
    HOST --> DB
```

方框里是框架的六个模块，外面是调用方和依赖。箭头都往下指，依赖也只有这一个方向：

- contract 不依赖别的模块，也不依赖第三方库。
- 适配器只用 contract 和 kit。
- host、wire、app 不 import 任何一家适配器。app 启动时按名字从登记处取。
- 适配器不知道 wire 和 app 的存在。

所以适配器里出现的类型全是公共类型，换一家 harness 时 host、wire、app 不用改。

| 目录 | 管什么 | 规模 |
|---|---|---|
| contract | harness 和宿主之间的公共类型与接口 | 约 1600 行 |
| kit | 公共实现：轮次运行时、事件缓冲、输出累加器、子进程通信、错误归类 | 约 1500 行 |
| providers | 适配器登记处和各家适配器，目前只有 Claude Code | 约 1450 行 |
| host | 进程内的会话管理、检查点存储、会话历史 | 约 970 行 |
| wire | 把框架事件翻译成 gateway 和前端认的事件，定义响应格式 | 约 370 行 |
| app | HTTP 端点、脱敏、进程入口 | 约 1090 行 |

框架有两种用法，接口是同一套。当独立服务跑时，入口是 `multi-harness-server`，gateway 通过 HTTP 调它。当库用时，宿主把它嵌进自己的进程，直接用 3.3 节的 Python 接口。

## 3. 对外接口

调用方有 gateway、前端和嵌入了框架的宿主进程。给它们用的接口有两种形态：HTTP 接口给 gateway 用，Python 接口给嵌入了框架的宿主用。框架要适配器写的接口在下一节。

### 3.1 HTTP 接口

路径都以 `/api/v1` 开头。

| 用途 | 端点 | gateway 侧对应的方法名 |
|---|---|---|
| 健康检查 | `GET /api/v1/health` | 连接时调用 |
| 推送通道 | `GET /api/v1/events/stream` | 无 |
| 建会话 | `POST /api/v1/sessions` | session.create |
| 会话列表 | `GET /api/v1/sessions` | session.list |
| 会话元数据、删除 | `GET`、`DELETE /api/v1/sessions/{id}` | session.get_metadata、session.delete |
| 切换会话 | `POST /api/v1/sessions/{id}/actions/switch` | session.switch |
| 项目列表 | `GET /api/v1/projects` | project.list |
| 项目会话列表 | `GET /api/v1/projects/{id}/sessions` | project.get_sessions |
| 置顶会话 | `GET /api/v1/projects/pinned-sessions` | project.pinned_sessions |
| 定时任务会话 | `GET /api/v1/projects/{id}/cron-sessions` | project.get_cron_sessions |
| 历史 | `GET /api/v1/sessions/{id}/history` | history.get |
| 对话 | `POST /api/v1/chat/completions` | chat.send |
| 停止 | `POST /api/v1/chat/{id}/actions/interrupt` | chat.interrupt |

gateway 可能调用的方法有两百多个，这里只实现了对话需要的几个，其余路径统一回一个"本运行时不提供"的应答。推送通道的第一帧是 `gateway.push_ready`，gateway 收到它才认为通道可用。

调用约定有五条，都是 gateway 那边定好的：

1. 身份放在请求头里：`X-Request-Id`、`X-Channel-Id`、`X-Session-Id`。请求体里只有业务参数。
2. 是不是流式，看请求头 `Accept: text/event-stream`。
3. 非流式响应统一是一个信封。gateway 把缺少 `ok` 的响应当作失败：

   ```json
   {"request_id": "…", "ok": true,  "data": {"session_id": "…"}}
   {"request_id": "…", "ok": false, "error": {"code": "…", "message": "…"}}
   ```

4. 不返回 5xx 和 429。gateway 见到这两种状态码会认为这个副本坏了，换一个副本重试，所以出错也回 200，把原因放进信封。
5. 流式响应无论中途发生什么，最后一帧一定带 `is_complete: true`。否则页面会一直转圈。

### 3.2 对外事件

框架内部的事件是中立的，不知道任何一家 harness，也不知道 gateway。wire 这一层把它们翻成 gateway 和前端认的名字，封装成 SSE 帧发出去，页面再按事件名渲染：

| 框架事件 | 对外事件 | 页面上的效果 |
|---|---|---|
| 一段回答文字 | chat.delta | 流式追加文字 |
| 一段推理过程 | chat.reasoning | 思考过程区域 |
| 工具开始执行 | chat.processing_status，附带"正在做什么" | 一行状态提示 |
| 一轮开始 | chat.processing_status，is_processing 为 true | 进入处理中状态 |
| 一轮正常结束 | chat.final，带完整回答和 is_complete | 收尾，用完整回答替换正在显示的内容 |
| 一轮失败 | chat.error，带 is_complete | 显示错误 |
| 诊断信息，警告及以上 | chat.processing_status | 一行状态提示 |

`chat.final` 的正文必须是这一轮的完整回答。前端收到它会整体替换正在流式显示的内容，只带最后一段的话，前面的文字就没了。

### 3.3 Python 接口

把框架当库用的宿主进程主要跟两个对象打交道。`SessionRegistry` 管会话，每个会话对应一个 harness 实例。`ChatService` 在它上面接出对话、停止、历史这些流程，说过的话写进 `Journal`。

- `SessionRegistry`：`acquire`、`release`、`reclaim_idle`、`close`、`capacity`。
- `ChatService`：`chat_stream`、`interrupt_stream`、`history_stream`、`history_data`、`session_metadata`、`session_list`、`project_list`、`project_sessions`、`pinned_sessions`、`project_cron_sessions`、`delete_session`、`health`、`events_stream`。

宿主只要事件的话，可以绕开 `ChatService`，直接读 harness 的 `turn_events()`，自己决定怎么对外发。

## 4. 适配器：接一家 harness 要写什么

### 4.1 要实现的三个方法

适配器继承 `kit/turn_runtime.py` 里的 `SerialTurnHarness`，必须实现的只有三个方法：

- `_open_session(context)`：会话第一次被用到时调。启动厂商程序，返回会话 id。
- `_execute_turn(turn)`：每一轮调一次。交出用户输入，读到这一轮结束，途中汇报事件，返回结果。
- `_close_session()`：会话被回收或删除时调。停掉厂商程序，清理临时文件。

可以重写的还有三个。`_steer` 支持插话，`_interrupt_turn` 支持停止，这两个要先在卡片里声明对应的能力。`_checkpoint_data` 给想自己决定检查点里存什么的适配器用。

框架给适配器用的方法也是三个：`emit` 汇报事件，`request_interaction` 向宿主发起审批或提问，`publish_checkpoint` 保存续跑信息。

另外有两样东西跑一轮时用得上。会话 id 可以先给一个推定值，等厂商报告真值后再用 `set_provider_session_id` 改过来。读循环可以用 `wait_next` 同时等"下一帧"和"停止"信号，谁先到算谁。

写好后在登记处登记一个名字，服务启动时按名字取：

```python
register("myharness", lambda: MyProvider())
```

### 4.2 框架交给适配器的东西

启动适配器时，框架传给它一个上下文对象，字段都由宿主来填：

| 字段 | 内容 |
|---|---|
| agent_id、host_session_id | 智能体和会话的标识，检查点和历史按它们存取 |
| system_prompt | 已经渲染好的系统提示词 |
| host_capabilities | 宿主能提供哪些服务 |
| cwd、env | 工作目录和环境变量，env 里可能有凭据 |
| mcp_servers、tools | 要挂载的 MCP server，宿主提供的工具清单 |
| interactions | 审批和提问的处理器 |
| checkpoint、resume_policy | 上次保存的续跑信息，以及怎么对待它 |

第 9 节的租户隔离不给上下文加字段，改的是宿主怎么填 `cwd` 和 `agent_id`。

### 4.3 适配器交回给框架的东西

适配器用 `emit` 汇报事件，种类是固定的：

| 事件 | 含义 | 缓冲区满的时候 |
|---|---|---|
| OutputEvent | 一段输出，回答或推理，按 output_id 区分是哪一块 | 增量必须保留，快照可以合并 |
| ItemEvent | 工具调用、子任务这类条目的状态变化 | 必须保留 |
| UsageEvent | token 用量 | 累计值可以合并 |
| TurnEvent | 一轮开始或结束，结束时必须带结果 | 必须保留 |
| StateEvent | 实例的状态变化 | 不受容量限制 |
| DiagnosticEvent | 诊断信息 | DEBUG、INFO 级的可以丢 |
| ProviderEvent、UnknownEvent | 厂商特有的、或不认识的事件，原样透传 | 必须保留 |

一轮结束时返回的结果里有这一轮的状态（完成、中断、失败）、完整的消息、用量，失败时还有出错原因。框架会校验两条：状态是失败时必须带错误信息，也只有失败才能带；状态是中断时必须带原因。

### 4.4 能力声明

能力声明是两张固定的清单。适配器在卡片上声明自己会什么，宿主在上下文里声明自己能提供什么，两边都不用猜对方。

一共 16 项，10 项是 harness 能声明的，6 项是宿主能声明的。表里一并写了现在有没有代码在读它：

| 能力 | 含义 | 现在有代码在读吗 |
|---|---|---|
| steer | 支持插话，把新输入加进正在跑的那一轮 | 有。框架收到插话请求时看，不声明就报错 |
| graceful_abort | 支持停止，让 harness 自己收尾并给出结果 | 有。框架收到停止请求时看，不声明就报错 |
| force_abort | 支持强制中止，不等收尾直接断开 | 同上 |
| persistent_session | 会话跨轮存活，不是每轮重开一个进程 | 没有 |
| checkpoint | 能导出和恢复续跑要用的快照 | 有。不声明就不保存检查点 |
| host_tools | 能使用宿主提供的工具 | 没有 |
| mcp_tools | 能挂载 MCP server | 没有 |
| model_selection | 能在会话中途切换模型或推理强度 | 没有 |
| model_discovery | 能列出自己支持的模型 | 没有 |
| endpoint_models | 能改用宿主指定的模型端点 | 没有 |
| checkpoint_sink（宿主） | 能把检查点存下来 | 有。不声明就不往存储里写，重启后续不上 |
| tool_approval（宿主） | 能回答工具审批请求 | 有。Claude Code 适配器拼启动命令行时看，不声明就不让 CLI 来问审批 |
| user_input（宿主） | 能向用户提问并取回答案 | 没有 |
| mcp_servers（宿主） | 能下发 MCP server 配置 | 没有 |
| host_tools（宿主） | 能提供工具，并代为执行 | 没有 |
| model_request_observation（宿主） | 需要模型请求级别的观测数据 | 没有 |

适配器在卡片上用这两张清单填三栏。`capabilities` 填自己会什么，`required_host_capabilities` 填宿主必须提供什么，`optional_host_capabilities` 填宿主有则更好。

声明了就要核对，代码在三处核对：

- 宿主调用了适配器没声明的能力：抛出 UnsupportedCapability。
- 宿主没提供适配器标成"有则更好"的服务：适配器自己降级，不报错。
- 宿主缺了适配器标成"必须"的服务：拒绝启动，报错说明缺什么。

最后一条放在启动前，是因为缺了能力还硬启动，要等到第一次用到才暴露，那时厂商进程已经起来了。

16 项里只有 6 项有代码在读。其余 10 项只是声明了，是给后面的功能预留的，比如挂载 MCP、切换模型、向用户提问。声明了不等于已经生效。

拿 Claude Code 和现在的宿主对一下：

| 能力 | 实际效果 |
|---|---|
| graceful_abort | 卡片声明了会，停止按钮可用 |
| checkpoint 和 checkpoint_sink | 两边对上了，检查点写进共享库，Pod 重建后能续跑 |
| tool_approval | 适配器愿意接，宿主没声明，所以启动命令里不加审批参数，需要审批的工具调用被拒 |
| steer | 卡片没声明会，宿主也不会发起插话 |
| mcp_tools | 卡片声明了会，但宿主既没声明能下发，也没下发，所以挂不上 |

所以现在这个环境里"需要审批的工具被拒、MCP 挂不上"，原因不在适配器，在宿主这一侧还没声明、也没提供。

## 5. 各模块在做什么

### 5.1 contract：公共的类型和接口

定义第 4 节列的全部类型、状态机和错误类型，不依赖任何第三方库。没有这一层，每家适配器各定一套事件和结果格式，宿主得为每家写一套分支。

### 5.2 kit/turn_runtime：轮次运行时

适配器都继承它。它替适配器做了这些事：

- 状态机。实例从创建、启动、执行到终止，哪些转换合法由它检查。
- 排队。同一个会话同一时刻只跑一轮，后来的输入先排队。
- 给事件编号，标注属于哪一轮、由哪条输入引起。
- 调用前检查能力。
- 一轮结束后发布检查点。
- 适配器抛异常时，把这一轮收尾成失败。

```mermaid
stateDiagram-v2
    [*] --> CREATED
    CREATED --> IDLE: start
    IDLE --> RUNNING: 收到输入
    RUNNING --> IDLE: 这一轮结束
    IDLE --> TERMINATED: stop
    RUNNING --> TERMINATED: stop
```

`TERMINATED` 是终点。停掉的实例不能再启动，宿主得新建一个。

联调时在这里补过三处，都是实际出过故障的地方：

| 补的东西 | 不补会怎样 |
|---|---|
| 中止信号，让适配器的读循环同时等"下一帧"和"停止" | 用户点停止后，要等厂商程序吐出下一帧才生效。模型长时间不输出时，停止按钮像坏了一样 |
| `turn_events`，只读指定一轮的事件 | 客户端中途断开后，那一轮的结束事件留在缓冲区里。下一轮从头读会先读到它，于是瞬间"结束"，还给用户看一条上一轮的半截回答 |
| 检查点写库失败只告警 | 数据库抖动一下，会话就起不来。检查点是附属功能，不该拖垮主流程 |

### 5.3 kit/event_buffer：事件缓冲

适配器产出的事件先进一个有界缓冲区，消费者再来读。消费者可能很久不来读，比如浏览器把标签页挂起。缓冲区满了按这个顺序处理：

1. 合并。同一个输出块的新快照、新的累计用量，直接覆盖旧的。
2. 丢掉 DEBUG、INFO 级的诊断事件。
3. 阻塞生产者，等消费者取走。

不分级只有两种结果：内存一直涨，或者把压力传回厂商进程，把它拖到超时。

状态变化事件不走这条通道，走一条不受容量限制的。它也受容量限制的话，缓冲一满就会死锁：适配器在等消费者，消费者又在等适配器。

### 5.4 kit/accumulator：输出累加器

很多 harness 先发一串增量，结束时再发一遍全量快照。累加器按输出块比对，快照和已发内容重复时不再发。它还负责把工具调用的开始和结束配对，归一用量，组装一轮的结果。

没有它，界面上同一段文字会显示两遍，或者留下一个永远转圈的工具卡片。

### 5.5 kit/ndjson：子进程通信

和子进程按行交换 JSON，一行一个，处理了四件事。

- 单行大小有上限。
- stderr 常驻读取，但只留尾部。不读会把子进程卡死，全留着吃内存。
- 退出分几步走。直接 kill 会丢掉子进程最后发出的那一帧。
- 退出后等 stderr 读完。进程为什么退出，通常写在 stderr 的最后几行。

### 5.6 kit/failures：错误归类

把各家的错误归成一套类别：认证失效、没有权限、被限流、模型不存在、请求不合法、上下文超长、临时故障等。每一类都说明宿主该重试还是该报错。

不归类的话，适配器各自抄一份状态码对照表，宿主要为每家写一段判断。

### 5.7 providers：登记处和适配器

登记处按名字管理适配器，新增一家不用改框架代码。早期是服务入口写死一家，接第二家时必须动框架，所以改成了登记处。Claude Code 适配器见第 8 节。

### 5.8 host/sessions：会话管理

会话注册表，同一个会话加锁，空闲回收，资源闸门。

会话按"作用域加会话 id"认，作用域由宿主给，本层不解释它；在 app 里它就是租户（第 9 节）。资源闸门不分作用域，算的是整个进程。

会话要等第一句话到来才真正启动。之后空闲超过 30 分钟就回收，这个时间有 60 秒的下限，防止一次配置失误把回收关掉。没有回收的话，会话只增不减，内存一直涨。

闸门按子进程数、内存、会话数三项算余量，不够就拒绝新会话，报一个可重试的错误。其中子进程数最要紧。Claude Code 这类 harness 每个会话后面跟一个子进程，100 个会话就是 100 个进程，按会话数计量看不见这件事。上层编排按会话数限流，两层不对齐，就会出现编排放行、进程扛不住。

### 5.9 host/checkpoint_store 和 host/journal：检查点和历史

检查点存的是"怎么回到原来的对话"，对 Claude Code 来说就是厂商那边的会话 id。历史存的是用户和助手说过的话，页面刷新后靠它回放。两者都落在共享数据库里，都按"`agent_id` 加会话 id"分开存，app 给每个租户一个不同的 `agent_id`（第 9 节）。

没配数据库时退化到进程内存储，启动日志里有告警。配了数据库但存储建不起来，比如镜像里少装了一个依赖包，启动失败。这里不能悄悄退化，否则表现是"重启后历史没了"，从现象上很难查。

数据库本身连不上是另一回事。启动时只探一下（`app/server.py` 的 `_probe_database`），不通就告警，服务照常起，之后写历史和检查点都会失败。这和"配置了却建不起来就启动失败"的规矩不一致，还没处理。

### 5.10 wire：对外翻译

把框架事件翻成 3.2 节表里的名字，定义响应信封、停止结果帧、历史帧。

其中两处是对着 gateway 的代码核对之后才改对的：gateway 把不带 `ok` 的响应当失败；`chat.final` 只带最后一段文字的话，会冲掉前面的内容。

### 5.11 app：HTTP 服务面

app 装配端点，涉及会话的先从请求头认出租户（第 9 节）。同一会话的请求在这里排队，排队时给客户端发"已排队"和保活帧。另外兜住下面几件事，都是实际出过或差点出过的问题：

| 兜住的事 | 不兜的后果 |
|---|---|
| 任何错误都不以 5xx 出去 | gateway 换副本重试，重试多少次结果都一样 |
| 先写历史，再发收尾帧 | 客户端一收到收尾帧就断开，之后写的代码不会执行。联调时历史里只有用户的话，没有回答 |
| 客户端断开时，停掉被放弃的那一轮 | 没人听的这一轮继续占着会话和子进程，下一句话得排在它后面 |
| 每帧外发的文字先脱敏 | 子进程的报错里可能带着令牌，原样显示给用户 |
| 会话 id 不进路径，工作目录是 `<根>/<前缀><租户键>/` | 会话标识里带 `..`，能走到别的目录 |
| 工作目录不可写时启动失败 | 服务"健康"但每个会话都起不来。联调时数据卷根目录归 root，启动即崩溃 |

## 6. 一次请求怎么走

```mermaid
sequenceDiagram
    autonumber
    participant UI as 浏览器
    participant GW as gateway
    participant APP as app
    participant REG as host 会话层
    participant H as 适配器
    participant CLI as Claude Code CLI
    participant DB as 共享库

    UI->>GW: 新建会话
    GW->>APP: POST /sessions，会话标识放在请求头
    APP-->>GW: 信封，带会话标识
    UI->>GW: 发一句话
    GW->>APP: POST /chat/completions，要求流式
    APP->>REG: 取会话
    opt 这个会话第一次被用到
        REG->>DB: 读检查点
        REG->>H: start，传入上下文
        H->>CLI: 启动子进程
    end
    APP->>DB: 写入用户这句话
    APP->>H: send，用户输入
    H->>CLI: stdin 写入用户输入
    loop 直到这一轮结束
        CLI-->>H: stdout 输出一帧
        H->>H: 翻成框架事件
        H-->>APP: 事件
        APP-->>GW: SSE 帧
        GW-->>UI: 推给页面
    end
    CLI-->>H: result 帧
    H-->>APP: 一轮结束，带完整回答
    APP->>DB: 写入回答
    APP-->>GW: chat.final，带 is_complete
    GW-->>UI: 收尾
    H->>DB: 保存检查点
```

几个步骤的要点：

- 第 2、3 步只登记会话标识，不启动任何东西。会话要等第一句话到来才真正启动。
- 第 7 到 9 步只在会话第一次被用到时发生。读检查点是为了接着上次的对话，不是新开一个。
- 第 10 步先记用户的话。这一轮哪怕中途失败，历史上也看得到当时问了什么。
- 第 20、21 步的顺序不能反：先写历史，再发收尾帧。原因见 5.11。

一轮的里面，框架和适配器各做一段。框架先把输入排队、把状态改成执行中；适配器写输入、读帧、汇报事件；然后框架检查结果、把状态改回空闲、保存检查点。

用户点停止时：

1. gateway 调 `POST /chat/会话id/actions/interrupt`。
2. app 调 harness 的 `abort()`，适配器给 CLI 写一条中断请求。
3. CLI 先回一条确认，然后让这一轮以 `result` 帧结束。适配器的读循环读到它就返回，状态是中断。
4. app 先发 `chat.final`（`interrupted` 为 true），再发 `chat.interrupt_result`。

最后那个结果帧必须带会话 id。gateway 用它核对这条结果属于哪个会话，对不上就一直等到超时。

客户端中途断开时，app 发现这一轮还没结束，会主动调 `abort`，把厂商进程正在跑的这一轮停下来。

## 7. 配置怎么交给 harness

配置上框架定了一条分工。宿主负责收齐配置，合并成一份与厂商无关的会话上下文；适配器在启动厂商程序时，把上下文翻成这一家认的形式。宿主不认识任何一家的私有字段，适配器不接触任何配置来源。换一家 harness，变的只有翻译这一步。

### 7.1 三层配置

按作用范围分三层，由外到内叠起来：

| 层 | 管多大范围 | 谁来配 | 配什么 |
|---|---|---|---|
| 部署层 | 整个运行时进程 | 管理员 | 模型端点和令牌，并发上限，存储，权限模式，这一家 harness 的私有开关 |
| Agent 层 | 同一个 Agent 的所有会话 | 管理员，或 Agent 模板的作者 | 提示词，技能，MCP，模型 |
| 会话层 | 一个会话 | 用户 | 这个会话额外要用的 MCP 和技能，比如用户自己连的连接器 |

harness 自带的工具不用配，厂商程序本来就带。

部署层里"这一家 harness 的私有开关"，管理员写成一段 JSON 交给适配器。键由适配器自己定，宿主不解析。

原生 agent server 的分法可以作参照：

| 配置 | 谁来配 | 存在哪 | 什么时候生效 |
|---|---|---|---|
| MCP，用户自己连的 | 用户 | agent 工作区下的 `mcp/state.json`，或 config.yaml | 每轮对话开始时对齐一次 |
| MCP，企业统一下发的 | 管理员 | 网关库的 `mcp_template` 表，由 Agent 模板引用 | 每次请求读库，进程里有缓存 |
| 技能，产品内置的 | 产品 | 包里的技能目录，启动时铺到 agent 工作区 | 进程启动时 |
| 技能，用户装的，项目里手写的 | 用户 | agent 工作区的 `skills/`，项目里的 `.agents/skills` 和 `.claude/skills` | 建实例和重载时扫目录 |
| 技能，企业预置的 | 管理员 | 网关库的 `skill_prebuilt_template` 表，下载到 agent 工作区 | 建实例时同步 |

### 7.2 适配器怎么翻译

每一类配置在会话上下文里有一个与厂商无关的载体，适配器里对应有一个翻译的地方，每家各写各的。

| 配置 | 上下文里的载体 | 适配器怎么翻译 | 现状 |
|---|---|---|---|
| 模型和端点 | `ModelChoice` | `model_config()` 翻成这一家的私有字段 | 契约和适配器有，宿主没有来源。现在模型靠部署层的环境变量配 |
| 系统提示词 | `system_prompt` | 启动时传给厂商程序 | 契约和适配器有，宿主没有来源 |
| MCP | `mcp_servers`，每项有名字、传输方式、启动命令或地址、环境变量、请求头 | 按这一家认的方式注入 | 契约和适配器有，宿主没有来源 |
| 技能 | 缺，应该是一组技能包的引用 | 框架把技能包拷到这一家的技能目录，适配器只报自己的技能目录 | 契约里只有个名字 |
| 宿主提供的工具 | `tools` 加交互通道 | 所有厂商走同一条交互通道，执行时回到宿主 | 只有契约 |
| 工具审批 | 宿主能力 `TOOL_APPROVAL`，加一个审批处理器 | 把厂商的审批请求转成统一的审批请求 | 通用件有，没接到页面 |

同一份上下文，三家各翻各的。下表里 Codex 和 DeepSeek Harness 两列取自内核里已有的适配器，Claude Code 一列是本仓适配器的做法：

| 上下文里的 | Claude Code | Codex | DeepSeek Harness |
|---|---|---|---|
| `mcp_servers` | 启动参数 `--mcp-config`，指向一个配置文件 | 启动参数里的配置覆盖串 | 写进一份配置补丁的 `mcps` 段 |
| `system_prompt` | 启动参数 `--append-system-prompt` | 配置项 `developer_instructions` | 配置补丁的 `prompt` 段 |
| 技能 | `.claude/skills` | `.agents/skills` | `.dsh/skills` |

工具审批走的是同一条通道，和厂商无关：

1. 厂商程序要调用一个需要审批的工具，向适配器发请求。
2. 适配器转成统一的审批请求，交给宿主的审批处理器。
3. 宿主答复：放行，拒绝，本会话内都放行，或拒绝并中止。
4. 适配器把答复转回去。放行就执行工具，结果交给模型；拒绝就不执行，把原因告诉模型。

这条链路用 Claude Code 验证过厂商程序到适配器、适配器到审批处理器两段。目前宿主没有接审批处理器，适配器遇到需要审批的调用会直接拒绝。

配置还分可移植的和绑内核的。提示词、技能、MCP、模型这四类可移植，换一家 harness 也带得走。工具定义、行为规则、子代理这三段绑在内核上，只有原生内核认。适配器在卡片上用 `accepted_manifest_sections` 声明自己认哪几段，宿主把它不认的丢掉。

### 7.3 什么时候生效

- 部署层在进程启动时读一次，改了要重启进程。
- Agent 层和会话层在会话打开时读一次。会话是第一句话进来时才打开的，打开时合并进上下文，之后这个会话一直用这一份。会话空闲半小时会被回收，下次打开时重新读。

配置变了，要让它对已经在用的会话生效，通用的做法是带检查点重开：关掉这个会话的 harness 实例，用新配置和检查点再开一个，对话接得上。重开会话对所有 harness 是同一个动作。各家自己的热更新方式互不相同，很难做成通用接口。这一步没有实现，它要求适配器支持检查点和续跑。

原生 agent server 对 MCP 是每轮对话开始时对齐，用户在页面上新连一个 MCP，下一条消息就能用。

### 7.4 通用层还缺什么

缺的都是通用层的活，和接哪一家 harness 无关：

1. 宿主里没有"收齐并合并"这一步。`app/server.py` 里建会话的函数只放了工作目录和检查点。有两件事要定。一是会话层的配置从哪来：gateway 建会话时随请求带来，或者宿主自己去管理面取。二是三层里同名的谁盖谁。
2. 契约里没有技能的载体，通用件里也没有拷技能包这一步。内核里有一份三家适配器共用的实现，可以照着收进来。
3. 没有"带检查点重开会话"的接口。
4. 审批处理器没有接到页面。
5. 管理面到运行时的下发协议没有约定。

### 7.5 原来的内置工具

原来的 agent server 有一批内置工具，换了 harness 之后它们怎么样了。

原生 agent server 的内置工具分两部分（整理自内核的内置能力索引和产品层的工具目录，实际启用哪些取决于装配方式和部署配置）：

- harness 自带的：读写和编辑文件，搜索文件，执行命令，待办，切换计划模式，向用户提问，子代理，联网搜索和网页抓取，记忆，代码智能，定时任务，worktree。
- 产品层扩展的：读 PDF、Word、表格、PPT，解压，文件对比，读邮件，把文件交付给用户，跨会话消息，个人待办，多模态的理解和生成，技能市场，手机操作，知识库收藏。

企业版部署的配置里用 `DISABLED_TOOLS` 禁用了其中一部分：联网搜索和网页抓取，技能市场的搜索和安装卸载，代码执行，深度研究。这个开关在 dev-stable 分支的代码里生效，develop 分支上没有代码读它。

Claude Code 自带 22 个工具，这是它启动时报告的：Task、Bash、CronCreate、CronDelete、CronList、Edit、EnterWorktree、ExitWorktree、ListAgents、Monitor、NotebookEdit、Read、ReportFindings、ScheduleWakeup、SendMessage、Skill、TaskStop、ToolSearch、WebFetch、WebSearch、Workflow、Write。实测这个版本没有 Glob 和 Grep，文件搜索靠 Bash。Read 能直接读图片。

| 原生的工具 | Claude Code 里 | 在新框架里怎么支持 | 现状 |
|---|---|---|---|
| 读写和编辑文件，执行命令 | Read、Write、Edit、Bash | harness 自带 | 已可用。需要审批的在审批接到页面之前被拒 |
| 子代理 | Task、ListAgents、SendMessage、TaskStop、Monitor、Workflow | harness 自带 | 已可用 |
| 联网搜索和网页抓取 | WebSearch、WebFetch | harness 自带 | 已可用 |
| 定时任务，worktree | CronCreate 等，EnterWorktree、ExitWorktree | harness 自带 | 已可用 |
| 技能调用 | Skill | 把技能包放进 Claude Code 认的技能目录，并打开配置来源，见 8.6 | 契约里没有技能的载体 |
| 读文档，解压，文件对比，读邮件 | 没有专用工具，靠 Bash 调别的程序 | 做成 MCP 工具 | 适配器支持，宿主没下发 |
| 交付文件，跨会话消息，个人待办，手机，知识库 | 没有 | 做成 MCP 工具，由运行时在宿主一侧执行 | 只有契约 |
| 多模态的理解和生成 | 只有看图 | 做成 MCP 工具 | 没接 |
| 记忆，计划模式，代码智能 | 没有直接对应 | MCP 只能替代一部分。计划模式是 harness 自己的机制，替代不了 | 无 |

所以是三种情况：harness 自带的现在就有；产品扩展的可以接进来，走 MCP；和内核机制绑在一起的，比如计划模式和记忆，替代不了。

## 8. 例子：Claude Code 是怎么接进来的

Claude Code 的适配器 `ClaudeCodeHarness` 继承 `SerialTurnHarness`，把 4.1 节的三个方法各实现了一遍。完整代码在 `providers/claudecode/harness.py`，下面按三个方法来讲。

### 8.1 它怎么和 Claude Code 说话

适配器不用厂商的 SDK，直接驱动 Claude Code 的命令行程序。两边通过标准输入输出交换 JSON，一行一个。

不走 SDK 是为了三件事：镜像里不用带 SDK 和它那些平台相关的文件；CLI 的版本由镜像固定；进程的环境变量和配置来源完全由适配器控制。代价是审批和中断这两条通道要自己对接。

### 8.2 `_open_session`：开会话

分三步。

**定会话 id。** 检查点里存着 CLI 会话 id，说明这个会话之前跑过，用 `--resume` 接着上次的对话。否则按"宿主会话标识加智能体标识"派生一个，用 `--session-id` 新开。同样的输入永远得到同一个 id。

这里先返回派生的 id，不等 CLI 报告。CLI 在收到第一条输入之前不输出任何内容，等它就死锁了。等第一轮读到 `system/init` 帧，再用真值替换。

检查点里存的就是这个会话 id，`_checkpoint_data` 也只返回它。对话内容在 CLI 自己的记录文件里。

**拼命令行。**

```text
claude -p --output-format stream-json --input-format stream-json --verbose
       --include-partial-messages --permission-mode manual
       --permission-prompt-tool stdio
       --setting-sources ""
       --settings '{"permissions": {"blockReadsOutsideWorkingDirectories": true,
                                    "blockWritesOutsideWorkingDirectories": true}}'
       --session-id <新的会话标识>  或  --resume <旧的会话标识>
       --mcp-config <临时文件>
```

其中几个参数有讲究：

- `--verbose` 和 `--include-partial-messages`：不加的话，命令行模式不输出中间过程，拿不到流式文字。
- `--permission-prompt-tool stdio`：告诉 CLI 需要审批时来问适配器。`stdio` 是保留值，官方 SDK 也是这么传的。只传 `--permission-prompts host` 不起作用，CLI 会自己拒绝。适配器只在宿主能回答审批时才加这个参数，加了没人答，工具调用会一直等。
- `--setting-sources ""`：不读机器上的本地配置。企业环境里配置只应该来自宿主，否则本机的一份配置文件就能改掉端点或权限。
- `--settings`：宿主交给 CLI 的一份权限设置，现在只有"文件工具不读写工作目录之外的路径"一条。它和上一条是两回事：上一条是不读机器上的配置文件，这一条是宿主自己给的。为什么加它见 9.4。

**起子进程。** 工作目录用上下文的 `cwd`。环境变量继承宿主进程的，但先去掉口令类变量，名字里带 `PASSWORD`、`SECRET`、`TOKEN`、`CREDENTIAL`、`API_KEY`、`ACCESS_KEY` 的都不传，只留这家调模型用的 `ANTHROPIC_AUTH_TOKEN` 和 `ANTHROPIC_API_KEY`（原因见 9.4）；再去掉这一家自己的前缀，加上下文的 `env` 和模型端点、令牌（写成 `ANTHROPIC_BASE_URL` 和 `ANTHROPIC_AUTH_TOKEN`）。`CLAUDE_CONFIG_DIR` 不继承宿主的：适配器把它指到 `<cwd>/.claude-home`，原因见 9.2。

上下文里用到的是 `cwd`、`env`、`system_prompt`、`mcp_servers`、`host_capabilities`、`checkpoint`、`resume_policy`。

续跑可能失败。检查点里只有 CLI 的会话 id，对话内容在 CLI 的记录文件里，Pod 重建之后记录文件可能已经没了。这时续跑会让 CLI 直接报错退出，所以 `_execute_turn` 要认出这种情况，新开一个会话把这一轮重跑，见 8.3。只有确认是这个原因才新开。别的错误也新开的话，会白白丢掉一个还能续上的会话。

### 8.3 `_execute_turn`：跑一轮

每一轮被调用一次：把用户输入交给 CLI，读到这一轮结束，途中汇报事件，最后返回结果。实现是一个循环：

```text
_execute_turn(这一轮):
    累加器 = 新建                          # 去重、累加这一轮的输出
    向 CLI 写入 这一轮的用户输入

    循环:
        帧 = 等待 CLI 的下一帧，同时等停止信号     # 谁先到算谁
        如果 等到的是停止信号:
            返回 状态 = 中断，结果 = 到此为止的输出

        事件列表 = 把这一帧翻译成框架事件(帧, 累加器)

        如果 这一帧是 system/init:            # 只在第一轮出现
            把 CLI 报告的会话 id 记下来，保存检查点
        如果 这一帧是审批请求:                # CLI 问能不能用某个工具
            答复 = 向宿主发起审批(工具名, 参数)  # 宿主答不了就按拒绝处理
            向 CLI 写回 答复

        对于 事件列表 里的每一个事件:
            汇报事件(事件)                    # 交给框架去编号和分发

        如果 这一帧是 result:                # 这一轮结束了
            状态 = 先判断是不是被中断，再判断是完成还是失败
            返回 状态，结果 = 完整回答 + 用量 (+ 出错原因)
```

"汇报事件"是 `emit`，"向宿主发起审批"是 `request_interaction`，"保存检查点"是 `publish_checkpoint`。适配器只管调用，编号、排队、分发、写库都是框架的事。等下一帧的同时也在等停止信号，所以用户点了停止，这里立即返回，不用等 CLI 吐出下一帧。返回值和 4.3 节的要求一致。

把一帧翻译成框架事件的规则：

| CLI 输出的帧 | 翻成什么 |
|---|---|
| system/init | 记下厂商的会话标识，写入检查点 |
| thinking_delta | OutputEvent，推理通道 |
| text_delta | OutputEvent，回答通道，增量 |
| assistant | 快照。交给累加器去重，和已发的增量重复的部分不再发 |
| 内容块开始，类型是 tool_use | ItemEvent，工具开始 |
| assistant 帧里的 tool_use 块 | ItemEvent，补全工具参数 |
| user 帧，内容是 tool_result | ItemEvent，工具结束 |
| result | 用量，加一轮结束。先判断是不是被中断 |
| control_request，审批 | 转给宿主的审批处理器，答复写回 stdin |

有两处要按 CLI 的实际行为来写，想当然会出错。

**assistant 帧是一条消息每个内容块发一条，不是一条消息发一条。** 一条"先思考再回答"的消息会发两条 assistant 帧，帧里的内容块下标都是 0。按下标去找对应的流式输出块，回答那一块会被当成新块，整段文字重复显示，联调时实际出现过。所以现在按内容找：已累计的文字和快照互为前缀，就是同一块，只发差额；找不到才是新块，整段发出。

**result 帧里的 result 字段只是最后一段文字。** 一轮里如果有工具调用，前面已经输出的文字不在里面。所以返回的完整回答取累加器里累计的全文。

审批请求的处理：

| 宿主的答复 | 回给 CLI |
|---|---|
| 没有审批处理器 | 拒绝 |
| 放行 | 放行 |
| 本会话都放行 | 记下这个工具，之后不再问。放行 |
| 拒绝 | 拒绝，附上原因 |
| 拒绝并中止 | 拒绝，再对这一轮发起停止 |

宿主答不了就拒绝，不放行。没接审批处理器时放行，等于绕过了宿主的全部权限控制。

停止不属于三个必须实现的方法。适配器另外实现了可选的 `_interrupt_turn`，它只做一件事：给 CLI 写一条中断请求。

```text
适配器 → CLI   {"type": "control_request", "request_id": "…",
                "request": {"subtype": "interrupt"}}
CLI → 适配器   {"type": "control_response", "response": {"subtype": "success", …}}
CLI → 适配器   {"type": "result", "is_error": true, "terminal_reason": "aborted_streaming", …}
```

实测从发出中断到收到 result 帧是 20 毫秒左右。被中断的这一帧 `is_error` 也是 true，所以翻译 result 帧时要先判断是不是中断，否则用户点了停止却看到一条报错。

CLI 不理会中断时，适配器不会一直等。发出中断后最多等 5 秒 result 帧，没等到就按中断结算，并记下"有残余"。下一轮开始前，先把残留的帧读到 result 为止，再开始这一轮。不排干的话，迟到的 result 帧会被当成下一轮的结束，和 5.2 节 `turn_events` 要解决的是同一个问题。

另外还有两处兜底：

- CLI 退出，原因是"要续的对话不存在"：按新开重做一次 `_open_session`，把这一轮重跑。
- CLI 因为别的原因退出：返回失败，结果里带上出错原因。

### 8.4 `_close_session`：关会话

关闭 CLI 的标准输入，等它自己退出，最多 5 秒。没退出就发终止信号，再等 5 秒。还没退出就强制结束。最后删掉开会话时写的 MCP 临时文件。租户目录下的 `.claude-home/` 不删，对话记录在里面；只有会话没有租户目录时用的临时配置目录才删。

分步退出而不是直接强杀，是因为强杀会丢掉 CLI 最后发出的那一帧，也来不及让它保存自己的记录。

### 8.5 工厂

框架不直接创建适配器，而是通过工厂 `ClaudeCodeProvider`：

- `card`：返回卡片，告诉框架自己会什么。
- `create(配置)`：返回 `ClaudeCodeHarness`，配置来自部署时的环境变量。
- `model_config(模型选择)`：把宿主的模型选择翻成这一家自己的配置项。

它登记的名字是 `claudecode`。服务启动时按名字取出工厂，再由工厂创建适配器。

### 8.6 这一家特有的三件事

7.2 节的翻译落到 Claude Code 上，有三处是这一家特有的。三条都对着真实的 CLI 试过，启动参数和适配器拼的一样。

- **MCP 工具调用要审批。** 宿主没有审批通道时，调用被拒，模型拿到一句"权限未获批准"。manual 和 default 模式都一样。适配器的私有配置里可以用 `allowed_tools`，把指定的工具列为免审批。
- **技能要打开配置来源才认。** 适配器默认一个都不开，所以技能目录里放了技能也不会被发现，模型只能看到 CLI 自带的十几个内置技能。

| 技能放在哪 | 要打开的配置来源 | 实测 |
|---|---|---|
| 会话的工作目录，`.claude/skills/<名字>/` | `project` | 能被发现，Skill 工具能调 |
| CLI 的配置目录，`CLAUDE_CONFIG_DIR/skills/<名字>/` | `user` | 能被发现，Skill 工具能调 |
| `--add-dir` 加进来的目录 | 不用打开 | 不认，模型只能自己去读文件 |

- **打开配置来源有代价。** CLI 会把同一来源下的其他配置也读进来，比如 settings 文件、钩子、插件。settings 里写的模型端点会盖掉环境变量注入的那个。

宿主审批能不能放行 MCP 工具，没有单独测。CLI 的审批通道只用 Bash 测过。

只配环境变量也能让全局的 MCP 和技能生效：`extra_args` 里带 `--mcp-config` 和配置文件的位置，`allowed_tools` 列出工具名，`setting_sources` 设成 `["user"]`，技能包放进配置目录。配置目录每个租户一份（见 9.2），所以技能要逐个租户地放，没有所有租户共用的位置。本机按运行时的真实代码走通过，集群上没有试。这些是这一家的私有开关，不属于第 7 节的通用方法。

### 8.7 代码量

| 文件 | 行数 | 性质 |
|---|---|---|
| harness.py，三个方法加审批、中断、续跑 | 577 | 编排 |
| mapping.py，帧翻译 | 450 | 厂商特有，换一家要重写 |
| options.py，配置和命令行拼装 | 285 | 厂商特有，换一家要重写 |
| provider.py，工厂 | 31 | 样板 |
| 合计 | 1343 | |

mapping 和 options 是厂商知识，占一半以上，压缩不了。框架能做的是让剩下的部分尽量薄，并且在联调中替适配器挡掉通用的问题。

## 9. 租户隔离

做法就两条：每个租户一个工作目录，启动厂商进程时拿它当工作目录；历史、检查点和进程内的会话表都按租户分开存。现在不做沙箱。原生 agent server 也是这个做法，租户键的算法和它保持一致。

### 9.1 租户键怎么来

租户是"组织、机器人、用户"三元组对应的使用空间，同一个用户换一个机器人就是另一个租户。gateway 认证用户之后，把三元组放在 `X-Group-Id`、`X-Bot-Id`、`X-User-Id` 三个请求头里。运行时对它现算一个租户键：`md5("{group_id}::{bot_id}::{user_id}")`，32 位十六进制。往下只用摘要，三元组原文不落盘，也不进日志。算法和原生的一样，在 `agent_gateway/common/tenant_key.py` 的 `build_tenant_key`。这里自己写同样几行，不依赖 gateway 的包。

gateway 还发了 `X-Workspace-Key`，这里不用它。它默认是三元组不带分隔符直接拼出来的摘要，`g` 加 `1b` 和 `g1` 加 `b` 算出来是同一个值（`invoke_ids.py` 的 `_default_workspace_key`）。

只有多租户一种模式，没有单租户模式，也没有默认租户。涉及会话的请求，用户或机器人缺了就拒绝（回失败信封，错误码 `UNAUTHORIZED`），健康检查和推送通道不要身份。组织缺了不算：gateway 只在组织非空时才发 `X-Group-Id`，没有组织的用户就是不带这个头，所以组织缺失按 `default` 算，和 gateway 的 `build_tenant_key` 一致（2026-12-21 确认）。运行时不认证用户，身份以 gateway 发来的头为准，所以网络上只允许 gateway 访问它。

`X-Agent-Id` 听着像智能体，其实是路由层的工作区编号，也由三元组拼出来，这里同样不用。产品的 Agent 在 `X-Agent-Template-Id` 里，它是会话的属性，和隔离无关。

### 9.2 工作目录

```text
<MULTI_HARNESS_WORKSPACE>/<前缀><租户键>/
    .codex-home/        codex 的 CODEX_HOME（同租户共享）
    .claude-home/       claudecode 的 CLAUDE_CONFIG_DIR（同租户共享）
    .dsh-home/          dsh 的 DSH_HOME（同租户共享）
    .task-registry/     会话→任务目录注册表（codex、dsh 用，<safe_session>.json）
    projects/<YYYY-MM-DD>/chat-<n>/    codex、dsh 的任务目录，见下
        .session_id     safe_session 标记（分配时碰撞消歧）
        metadata.json   chat_id / session_id / created_at
        work/           子进程 cwd（临时工作目录）
        outputs/        最终交付物目录
```

三家 harness 各自的租户目录名前缀（``tenant_dir_prefix``）：

| harness | 前缀 |
|---|---|
| codex | ``codex_`` |
| claudecode | ``claude_`` |
| dsh | ``dsh_`` |

对齐 agentserver 的 ``profile_<tenant_key>`` 命名约定。同一 ``MULTI_HARNESS_WORKSPACE``
下不同 harness 的租户目录互不干扰。

租户目录第一次被用到时建出来，删会话不删它，同一个租户的别的会话还在用。三个适配器各自的 HOME 都放在租户目录里，同租户的所有会话共享一份，跨租户的记录不会混在一起。会话没有租户目录时（直接拿适配器做测试），HOME 退回 Pod 本地的临时目录，关会话时删掉。

codex 和 dsh 的子进程不直接用租户目录，而是用下面按会话分出的任务目录。任务目录 ``projects/<YYYY-MM-DD>/chat-<n>/{work,outputs}`` 对齐 agentserver 的
``ProjectlessTaskWorkspace`` 布局，由 :mod:`multi_harness.kit.task_dirs` 统一分配：

- **``chat-<n>``** 是每租户、每日期的顺序计数器（``chat-1``、``chat-2``...），
  **不是** 真实 session id——后者经 ``slugify_session`` 清洗后只作为注册表文件名
  （``.task-registry/<safe_session>.json``）和 ``metadata.json`` 的字段。
- **注册表** 把 ``safe_session`` 绑定到任务目录绝对路径，**同会话跨 pod 重建仍落到同目录**；
  注册表写在持久卷上的 ``.task-registry/``，分配用临时文件 + ``os.replace`` 原子提交。
- **``.session_id`` marker** 在分配时碰撞消歧（扫 ``chat-1``/``chat-2``...，命中 marker 复用）。
- **日期**用当前日期（agentserver 用会话创建日，但 multi_harness 拿不到会话创建时间，
  这是已知差距；跨天续跑会落到新日期目录）。

这两家的子进程 cwd 设为 ``work/``（临时工作目录），``outputs/`` 放最终交付物。系统提示
追加"中间文件放 work、成品放 outputs"的引导（参照 agentserver ``runtime_prompt_rail.py``）。
codex 的 ``outputs/`` 经 thread/start 的 ``config.sandbox_workspace_write.writable_roots``
按会话加为可写根（已验证 Codex 0.175.0）；dsh 经 ``--add-dir`` 加为可写根。dsh 没有系统提示的
命令行参数，那句引导写进 ``cordis.patch.yml`` 的 ``system-prompt.personaPrefix``。

Claude Code 的子进程直接拿租户目录当工作目录，不另分，配置目录也不继承宿主的。有两个原因。一是用户在上一个会话里让模型写的文件，换一个会话还要能用，原生也是这么放的：`~/.jiuwenswarm/profile/profile_<租户键>/agent/workspace`。二是 9.4 的两个开关挡的是工作目录之外，工作目录要是缩成单个会话的目录，新会话的文件工具就读不到旧文件。

Claude Code 的对话记录在它自己的配置目录里：`projects/` 下每个工作目录一个子目录，里面一个会话一个 `<会话 id>.jsonl`。同一个租户的会话记录都在 `.claude-home/` 这一份里，换个进程能续跑。别的租户的 CLI 在自己的配置目录里找不到它，拿着别人的会话 id 也续不上，2.1.332 上实测过。技能和 MCP 配置也跟着租户走，见 8.6。

### 9.3 历史和检查点

工作目录管不到存在别处的东西，所以会话历史、检查点和进程内的会话表也要按租户分。不分的话有两个后果，12 月 9 日用两个用户实测过：

- 用户 B 能列出、读出、删掉用户 A 的会话：B 的会话列表里有 A 的会话标题，B 能读出 A 的对话全文，也能把 A 的会话删掉。
- B 带着和 A 相同的会话 id 发消息，会接到 A 正在跑的那个厂商进程上，接着 A 的对话往下说。

现在键里都带上了租户键：

| 东西 | 存在哪 | 怎么认 |
|---|---|---|
| 会话历史 | 共享库 | 带租户键的 `agent_id` 加会话 id，列表只列本租户的 |
| 检查点 | 共享库 | 同上 |
| 会话表 | 进程内存 | 租户加会话 id |

前两样本来就是按 `agent_id` 加会话 id 存取的，所以只换了这个 `agent_id`：它原来是进程级的常量，现在是 `app/tenancy.py` 里的 `Tenant.agent_id`，值是"进程级 `agent_id`、冒号、租户键"。前面留着进程级的那一段，是因为几个运行时会共用同一个库。它同时是上下文里的 `agent_id`，Claude Code 的会话 id 就从它派生（`providers/claudecode/options.py` 的 `derive_session_id`），所以两个租户下即使会话 id 相同，厂商那边的会话也不是同一个。

会话表按"作用域加会话 id"认（`host/sessions.py`），作用域就是租户对象。等答复的审批、等接棒的插话也一样，所以 B 的停止键停不了 A 的那一轮，也答不了 A 的审批。

对外有一处没变：会话元数据里的 `agent_id` 回报的还是进程级的那个。gateway 拿它当智能体身份的兜底（`app_web_handlers.py` 里 a4p 恢复会话那一段），换成带租户键的值会对不上。

同一个会话 id 出现在两个租户下，是两个互不相干的会话。

### 9.4 挡住了什么，还挡不住什么

工作目录分开，保证的是各租户互不干扰。2026-12-22 又加了两条轻量的限制，都只动适配器：

- **Claude Code 的文件工具只认租户目录。** 宿主启动 CLI 时用 `--settings` 打开 `blockReadsOutsideWorkingDirectories` 和 `blockWritesOutsideWorkingDirectories`。`Read`、`Write` 碰工作目录之外的路径直接被拒绝，不发审批；`Edit` 读不了外面的文件，也就改不了。和权限模式无关，`manual` 和 `bypassPermissions` 下都一样，2.1.332 上两种模式都实测过。符号链接和绝对路径也算外面。工作目录之外确实要读写的目录，在适配器配置的 `add_dirs` 里加。
- **厂商子进程不再继承口令类环境变量。** 宿主进程的环境里带着整个平台的口令，部署时各组件共用一份 Secret。原先原样传给 CLI，CLI 跑的命令一条 `printenv` 就能读出来。现在名字里带 `PASSWORD`、`SECRET`、`TOKEN`、`CREDENTIAL`、`API_KEY`、`ACCESS_KEY` 的变量都不传，只留各家调模型用的凭据（`providers/env.py`，三个适配器共用）。按名字判断是有意的轻量做法：新增口令变量要照这个命名，否则会漏过去；子进程确实要用的，在适配器配置的 `env` 里显式写。

还挡不住的：

- shell 命令。`cat ../<别的租户>/文件` 不归上面两个开关管。`manual` 模式下读工作目录之外的路径会发审批，但审批问的就是发起人，自己点同意就过；选过一次"本会话始终允许"某个工具之后，适配器按工具名放行它后面的全部调用，不再区分路径。`bypassPermissions` 模式下连审批都没有。
- 放开了配置来源，就能把别的目录加回来。`setting_sources` 里带上 `user` 之后，`CLAUDE_CONFIG_DIR/settings.json` 里写一行 `additionalDirectories` 就能把别的目录加成工作目录，实测过，不用审批。把开关本身关掉不行，命令行上的设置优先。这份配置目录现在每个租户一份（见 9.2），写它只影响自己；但放开之后租户照样能借此读到别的租户，所以别放开配置来源，默认是空的，没有这条路。
- 模型令牌还在子进程的环境里，CLI 调模型要用它。
- 各租户的对话记录都在同一块卷上，用 shell 读得到别的租户的。
- codex 和 dsh 的文件工具没有加限制。

要挡住 shell，只能每个租户一个容器。本仓的 jiuwenbox 是现成的手段，能不能包住厂商 CLI 没有验证过。

### 9.5 改了什么

对 gateway 的接口没有变化，这些头它本来就在发。契约也不变，上下文不加字段。

| 层 | 改了什么 |
|---|---|
| app | `tenancy.py` 读三个头、算租户键；`server.py` 里一元和流式的包装先认租户，认不出就拒绝；工作目录按租户键派生 |
| host | 时间线的每个方法带上 `agent_id`；会话表的键加上作用域 |
| providers | 2026-12-21 没改。2026-12-22 加了 9.4 的两条：Claude Code 启动时带 `--settings`；三个适配器拼子进程环境时先去掉口令类变量。同一天合入上游的 !1062：三家把 HOME 放进租户目录，codex、dsh 另有按会话分的任务目录（见 9.2） |

会话 id 不再出现在路径里，原来的 `_session_dir` 连同它防路径逃逸的逻辑一起删掉了。

已有的开发数据不迁。历史和检查点留在原来的 `agent_id` 名下，新代码读不到；旧的 `<根>/<会话 id>` 目录也不再使用。

租户目录名带上前缀之后，旧的 `<根>/<租户键>/` 目录也不再使用。Claude Code 升级前的对话记录留在原来给整个进程设的 `CLAUDE_CONFIG_DIR` 里，这些会话续不上，按新开处理。

核对过的只有 Web 渠道：gateway 给运行时拼请求头的函数是 `identity_headers`（`southbound/data/rest_map.py`），用户和机器人非空就发，组织为空不发。没有路由身份的请求只有 `X-User-Id`，会被拒绝。别的渠道没核对过。

## 10. 现状

已经验证的：

- 在开发集群上，配置经管理面登记，agent-runtime 拉起 Pod，用户在 Web 界面发一句话，3 秒后拿到回答。
- 停止、历史回放、Pod 重建后续跑，都对着真实的 CLI 验证过。
- 租户隔离，用假 harness 从 HTTP 入口验证（`tests/test_tenancy.py`）：同一个会话 id 在两个租户下是两个会话，B 列不出、读不到、删不掉、停不了 A 的会话。时间线落库的那部分对着 MariaDB 11.8 验证过。
- 9.4 的两条限制：假 CLI 的用例，加上本机对真实 CLI（2.1.332）的实测，见 `tests/test_claudecode_live.py`。
- Claude Code 的子进程以租户目录为工作目录，对话记录落在租户目录的 `.claude-home/` 里，换个进程能续跑；别的租户拿着同一个会话 id 续不上。假 CLI 的用例，加上本机对真实 CLI（2.1.332）的实测。
- MCP 和技能从上下文到 Claude Code 的翻译这一步，在本机对着真实的 CLI 走通过。见 8.6。

还没做的：

- 页面会调用、本运行时还没实现的三个端点：工作区用量、会话资产、工具预授权。对话不受影响，对应的界面区域是空的。项目列表与任务会话列表已按 agentserver 的返回形状补上（`project.list` / `project.get_sessions` / `project.pinned_sessions` / `project.get_cron_sessions`，只返回虚拟默认项目），见 `tests/test_projects_api.py`。
- cron 会话的 `cron_id` 归属目前记在进程内，Pod 重启后历史 cron 会话会失去归类、混入普通会话列表；持久化待补。
- 工具审批接到页面。
- 工具调用的卡片，现在只有一行状态提示。
- 7.4 节列的通用层缺口。
- 租户目录名带前缀、每租户一份 HOME、租户隔离和 9.4 的两条限制，都还没放到真集群上用真实的 gateway 跑一遍。
