# 扩展配置与自定义 Rail

本文面向二次开发。扩展配置是管理员在管理面维护、随 Agent 模板下发的一份自定义参数。AgentServer 上的自定义 Rail 从本轮回调上下文读取这些参数，自行决定如何处理对话或工具调用。扩展配置给二次开发使用，不面向非开发用户。

## 适用场景

企业可以自己写 Rail，从扩展配置里读规则，再按业务处理对话或工具调用。常见场景有：

- 工具白名单：工具调用前检查工具名，不在名单里就拒绝。
- 技能 API 白名单：技能或工具准备调用外部 API 时，检查目标地址是否允许。
- 敏感词拦截：用户输入或模型输出里出现敏感词时，中止本轮或改写内容。
- 企业审计：记录本轮用到了哪些扩展配置，不拦截对话。

## 生效链路

1. 管理员在「工作台 → Agent资源 → 扩展配置」创建并启用配置，填写给 Rail 使用的 JSON。
2. 在 Agent 模板的「扩展配置」槽位引用一条或多条已启用配置。
3. 把该 Agent 模板配置到集群，并授权给组织或用户。
4. 在 AgentServer 部署自定义 Rail，并设置 `AGENT_EXTRA_RAILS`。如何编写自定义 Rail，见[编写自定义 Rail](#编写自定义-rail)。如何设置 `AGENT_EXTRA_RAILS` 加载 Rail，见[部署到 AgentServer](#部署到-agentserver)。
5. 用户对话时，AgentServer 按当前 Agent 实例加载已启用的扩展配置，写入本轮回调上下文。自定义 Rail 从上下文读取。

只完成前三步时，配置会随模板下发和加载，对话行为不会改变。必须同时挂上会读取这些配置的自定义 Rail。

## 管理面需要准备的 JSON

管理面上有三个地方可以填 JSON：`params`、`data`、`自定义配置`。这三个字段都是给自定义 Rail 用的普通 JSON 对象。产品对它们的处理相同：原样保存、原样下发、原样交给 Rail。产品不规定哪个字段必须放白名单、哪个必须放敏感词。开发者按自己的 Rail 约定分配即可。三个字段都可以不填。

Rail 读取时，路径不同：

- `params` 在 `hook_config.params`，例如 `{"allowed_tools": ["bash", "read_file"]}`
- `data` 在 `hook_config.data`
- `自定义配置` 在 `custom_config`，例如 `{"sensitive_words": ["示例"]}`

接口仍要求 `component`、`hook_type`、`hook_config.handler`。当前管理面页面不再展示这些兼容字段。新建时页面会写入固定默认值：`component` 为 `agent_server`，`hook_type` 为 `pre_request`，`handler` 为 `custom.rail`。编辑已有配置时，页面仍按这些默认值提交 `handler`。产品不会按它们执行逻辑。Rail 可以读取这些字段，也可以只读上面的 JSON。直接调用接口时，这三个字段仍要自己填写。

![新建扩展配置](../assets/核心功能/统一管理平台/Agent资源/扩展配置/ext-01-create.png)

扩展配置保存后，还要在 Agent 模板的「扩展配置」槽位中选中，并配置到集群，自定义 Rail 才能读到。该槽位可以选多条。

![绑定扩展配置到 Agent 模板](../assets/核心功能/统一管理平台/Agent资源/扩展配置/ext-02-agent-template-slots.png)

一条注入到 Rail 的记录大致如下：

```json
{
  "template_id": "tpl-001",
  "template_name": "限制工具调用",
  "description": "只允许指定工具",
  "enabled": true,
  "component": "agent_server",
  "hook_type": "pre_request",
  "hook_config": {
    "handler": "custom.rail",
    "params": {"allowed_tools": ["bash", "read_file"]},
    "data": {}
  },
  "custom_config": {"sensitive_words": ["示例"]}
}
```

运行面只注入 `enabled` 不为 `false` 的记录。已禁用的配置不会出现在回调上下文里。

## 编写自定义 Rail

上一节的 JSON 只会随模板保存和下发。要让这些配置改变对话，还需要自己写一个自定义 Rail。Rail 是对话过程中插入的一段代码。框架在某个时机调用它，例如工具即将执行时。自定义 Rail 在这些时机读取本轮扩展配置，再按业务决定是否拦截或记录。

自定义一个 Rail 时，模块里必须有这些内容：

- 一个继承 `DeepAgentRail` 的类。`DeepAgentRail` 是框架提供的 Rail 基类。
- 至少覆盖一个回调方法，例如 `before_tool_call`。没覆盖的回调不会进入你的代码。可以实现哪些回调方法，见[回调与配置位置](#回调与配置位置)。
- 模块级函数 `register_rails()`，返回一个 Rail 实例，或实例列表。AgentServer 导入模块后会调用这个函数。
- 如果要读扩展配置，在文件开头导入下面的函数，并在回调里调用 `get_extension_config_from_ctx(ctx)`。没有配置时，这个函数返回 `None`。不同回调从哪条路径取配置，见[回调与配置位置](#回调与配置位置)。

```python
from jiuwenswarm.agents.harness.common.rails.extension_config_util import (
    get_extension_config_from_ctx,
)
```

`priority` 可选。数值越大，`before_*` 越先执行。包名用自己的，例如 `my_ext`，并保证 AgentServer 能 `import my_ext.sensitive_rail`。

示例模块 `my_ext/sensitive_rail.py`：

```python
# 回调上下文：框架在每个回调里传入 ctx，里面有本轮输入、工具名和运行上下文
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
# Rail 基类：自定义 Rail 继承它，并覆盖需要的回调方法
from openjiuwen.harness.rails.base import DeepAgentRail

# 从本轮回调上下文读取已启用的扩展配置列表
from jiuwenswarm.agents.harness.common.rails.extension_config_util import (
    get_extension_config_from_ctx,
)


class SensitiveRail(DeepAgentRail):
    # 数值越大，before_* 越先执行
    priority = 50

    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        # 读到本轮扩展配置；没有配置时按空列表处理
        records = get_extension_config_from_ctx(ctx) or []
        allowed = None
        for record in records:
            if not isinstance(record, dict):
                continue
            # params 放在 hook_config.params 里
            hook_config = record.get("hook_config")
            params = hook_config.get("params") if isinstance(hook_config, dict) else None
            # 示例约定：白名单写在 params.allowed_tools
            if isinstance(params, dict) and params.get("allowed_tools"):
                allowed = params["allowed_tools"]
        # 没有配置白名单时，不拦截
        if allowed is None:
            return
        # 工具名在本次回调的 inputs 上
        tool_name = getattr(ctx.inputs, "tool_name", None)
        if tool_name and tool_name not in allowed:
            raise PermissionError(f"tool not allowed: {tool_name}")


def register_rails():
    # AgentServer 导入本模块后调用这里，拿到要挂载的 Rail
    return [SensitiveRail()]
```

上面的拦截写法只是示例，按业务改读取字段和回调即可。

仓库里的 `examples/custom_extension_rail.py` 演示如何读取配置并打日志。企业版镜像里不要把 `AGENT_EXTRA_RAILS` 设成 `examples.custom_extension_rail`：镜像的 site-packages 里已有名为 `examples` 的包，会挡住仓库里的 `examples/` 目录。请使用自己的包名，例如 `my_ext.sensitive_rail`。

## 回调与配置位置

自定义 Rail 只在你覆盖过的回调里被调用。每个回调拿到的都是本轮同一份扩展配置，差别只在时机和读取路径。推荐统一用 `get_extension_config_from_ctx(ctx)` 读取。

| 回调 | 时机 | 配置位置 |
| --- | --- | --- |
| `before_invoke` | 本轮开始 | `ctx.inputs.run_context.extra["extension_config"]` |
| `after_invoke` | 本轮结束 | `ctx.inputs.run_context.extra["extension_config"]` |
| `before_task_iteration` | 外层任务循环每一轮开始 | `ctx.inputs.run_context.extra["extension_config"]` |
| `after_task_iteration` | 外层任务循环每一轮结束 | `ctx.inputs.run_context.extra["extension_config"]` |
| `on_user_message` | 用户输入写入对话之前 | `ctx.extra["run_context"].extra["extension_config"]` |
| `before_steering_drain` | 中途追加消息被取出之前 | `ctx.extra["run_context"].extra["extension_config"]` |
| `before_model_call` | 调用模型之前 | `ctx.extra["run_context"].extra["extension_config"]` |
| `after_model_call` | 模型返回之后 | `ctx.extra["run_context"].extra["extension_config"]` |
| `on_model_exception` | 模型调用出错 | `ctx.extra["run_context"].extra["extension_config"]` |
| `before_tool_call` | 执行工具之前 | `ctx.extra["run_context"].extra["extension_config"]` |
| `after_tool_call` | 工具执行之后 | `ctx.extra["run_context"].extra["extension_config"]` |
| `on_tool_exception` | 工具执行出错 | `ctx.extra["run_context"].extra["extension_config"]` |
| `after_react_iteration` | 一轮模型思考和工具调用成功结束 | `ctx.extra["run_context"].extra["extension_config"]` |

## 部署到 AgentServer

`AGENT_EXTRA_RAILS` 填 Python 模块路径，多个模块用分号分隔：

```bash
export AGENT_EXTRA_RAILS="my_ext.sensitive_rail;my_ext.audit_rail"
```

要求：

- 模块及其依赖必须已经能在 AgentServer 的 Python 环境中 `import`。
- 企业版生产部署使用镜像。把自定义包安装进 AgentServer 镜像，或放到该进程能够导入的目录。运行中的容器不会自动带上开发机仓库里的文件。
- 修改环境变量或替换模块后，重启 AgentServer。
- 企业版启动包会把 `AGENT_EXTRA_RAILS` 写入 AgentServer 环境。留空表示不挂载自定义 Rail。

模块导入失败，或模块没有 `register_rails()` 时，AgentServer 会跳过该模块并打警告，其他 Rail 仍会继续加载。

## 确认配置已经到达

企业版可以临时打开内置调试 Rail。它只打印脱敏摘要，不打印 `params` 和 `hook_config`：

```bash
export AGENT_EXTENSION_CONFIG_DEBUG_RAIL=1
```

默认关闭。确认日志里出现扩展配置的名称和数量后，再关掉该开关。业务逻辑仍由自己的自定义 Rail 实现。

## 注意事项

- `params`、`data`、`自定义配置` 必须是 JSON 对象。
- 扩展配置要改变对话行为，需要同时满足：配置已启用、已绑定到 Agent 模板、Agent 模板已配置到集群、AgentServer 已挂载会读取这些配置的自定义 Rail。
- 管理员更新已被集群引用的扩展配置后，运行面会同步新配置。已创建会话是否立刻读到新配置，取决于该会话是否重新加载了企业配置。
- 请求里自行携带的 `extension_config` 不会覆盖管理面下发的配置。
