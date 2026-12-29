# Extension Configuration and Custom Rails

This guide is for secondary development. Extension configuration is a set of custom parameters maintained on the management plane and delivered with an Agent template. A custom Rail on AgentServer reads those parameters from the callback context of the current turn, then decides how to handle the chat turn or tool call.

The product stores, delivers, and injects this JSON. The product does not call a function from `handler`, and it does not schedule logic from `hook_type` or `schedule`. The Gateway does not execute extension configuration either. Extension configuration is for secondary development, not for end users.

## When to use it

An enterprise can write its own Rail, read rules from extension configuration, and handle the chat turn or tool call. Common cases:

- Tool allow-list: before a tool call, check the tool name and reject it if it is not listed.
- Skill API allow-list: when a skill or tool is about to call an external API, check whether the target address is allowed.
- Sensitive-word blocking: if user input or model output contains a sensitive word, stop the turn or rewrite the content.
- Enterprise audit: record which extension configurations were used in this turn, without intercepting the chat.

The rules live in the extension-configuration JSON. The same configuration can be bound to multiple Agent templates. Changing the JSON changes the rules; the Rail code does not need to change.

Skill sources and connector sources are configured on their own pages. See [Enterprise Self-Hosted SkillHub Integration](API%20Reference/Enterprise%20Self-Hosted%20SkillHub%20Integration.md) and [Enterprise Self-Hosted Connector Marketplace Integration](API%20Reference/Enterprise%20Self-Hosted%20Connector%20Marketplace%20Integration.md).

## Activation path

1. An administrator creates and enables the configuration under **Workbench → Agent Resources → Extension Configuration**, and fills in the JSON for the Rail.
2. The Agent template references one or more enabled entries in the **Extension Configuration** slot.
3. That Agent template is assigned to a cluster and granted to organizations or users.
4. The custom Rail is deployed on AgentServer, and `AGENT_EXTRA_RAILS` is set. How to write a custom Rail is in [Write a custom Rail](#write-a-custom-rail). How to set `AGENT_EXTRA_RAILS` to load the Rail is in [Deploy to AgentServer](#deploy-to-agentserver).
5. When a user chats, AgentServer loads the enabled extension configurations for the current Agent instance and writes them into the callback context of that turn. The custom Rail reads them from the context.

If only the first three steps are done, the configuration is delivered and loaded with the template. Chat behavior stays the same until a custom Rail that reads the configuration is mounted.

## JSON the management plane should prepare

The management plane has three places for JSON: `params`, `data`, and **Custom config**. All three are ordinary JSON objects for the custom Rail. The product treats them the same way: it stores them as entered, delivers them as entered, and hands them to the Rail as entered. The product does not require one field to hold an allow-list and another to hold sensitive words. The developer assigns them according to the Rail. Any of the three can be left empty.

The Rail reads them from different paths:

- `params` is at `hook_config.params`, for example `{"allowed_tools": ["bash", "read_file"]}`
- `data` is at `hook_config.data`
- **Custom config** is at `custom_config`, for example `{"sensitive_words": ["example"]}`

The API still requires `component`, `hook_type`, and `hook_config.handler`. The current management page no longer shows these compatibility fields. On create, the page writes fixed defaults: `component` is `agent_server`, `hook_type` is `pre_request`, and `handler` is `custom.rail`. When editing an existing entry, the page still submits `handler` with these defaults. The product does not execute logic from them. A Rail may read these fields, or read only the JSON above. Callers that use the API directly still need to send these three fields.

A record injected into the Rail looks like this:

```json
{
  "template_id": "tpl-001",
  "template_name": "Limit tool calls",
  "description": "Allow only selected tools",
  "enabled": true,
  "component": "agent_server",
  "hook_type": "pre_request",
  "hook_config": {
    "handler": "custom.rail",
    "params": {"allowed_tools": ["bash", "read_file"]},
    "data": {}
  },
  "custom_config": {"sensitive_words": ["example"]}
}
```

The runtime injects only records whose `enabled` value is not `false`. Disabled entries do not appear in the callback context.

## Write a custom Rail

The JSON in the previous section is only stored and delivered with the template. To make that configuration change a chat turn, write a custom Rail. A Rail is a piece of code inserted into the chat flow. The framework calls it at a specific moment, for example just before a tool runs. The custom Rail reads this turn's extension configuration at that moment, then decides whether to block or record according to the business rules.

A custom Rail module must contain:

- A class that inherits `DeepAgentRail`. `DeepAgentRail` is the Rail base class provided by the framework.
- At least one overridden callback, such as `before_tool_call`. Callbacks you do not override never enter your code. The callbacks you can implement are listed in [Callbacks and configuration location](#callbacks-and-configuration-location).
- A module-level `register_rails()` function that returns one Rail instance or a list of instances. AgentServer calls this function after importing the module.
- If the Rail needs extension configuration, import the function below and call `get_extension_config_from_ctx(ctx)` inside the callback. The function returns `None` when no configuration is present. The path used by each callback is listed in [Callbacks and configuration location](#callbacks-and-configuration-location).

```python
from jiuwenswarm.agents.harness.common.rails.extension_config_util import (
    get_extension_config_from_ctx,
)
```

`priority` is optional. A higher value runs `before_*` first. Use your own package name, such as `my_ext`, and make sure AgentServer can `import my_ext.sensitive_rail`.

Example module `my_ext/sensitive_rail.py`:

```python
# Callback context: the framework passes ctx into each callback, with this turn's inputs, tool name, and run context
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
# Rail base class: a custom Rail inherits it and overrides the callbacks it needs
from openjiuwen.harness.rails.base import DeepAgentRail

# Read the enabled extension-configuration list from this turn's callback context
from jiuwenswarm.agents.harness.common.rails.extension_config_util import (
    get_extension_config_from_ctx,
)


class SensitiveRail(DeepAgentRail):
    # A higher value runs before_* first
    priority = 50

    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        # Read this turn's extension configuration; treat a missing value as an empty list
        records = get_extension_config_from_ctx(ctx) or []
        allowed = None
        for record in records:
            if not isinstance(record, dict):
                continue
            # params lives at hook_config.params
            hook_config = record.get("hook_config")
            params = hook_config.get("params") if isinstance(hook_config, dict) else None
            # Example convention: the allow-list is params.allowed_tools
            if isinstance(params, dict) and params.get("allowed_tools"):
                allowed = params["allowed_tools"]
        # Do not intercept when no allow-list is configured
        if allowed is None:
            return
        # The tool name is on this callback's inputs
        tool_name = getattr(ctx.inputs, "tool_name", None)
        if tool_name and tool_name not in allowed:
            raise PermissionError(f"tool not allowed: {tool_name}")


def register_rails():
    # AgentServer calls this after importing the module and mounts the returned Rails
    return [SensitiveRail()]
```

The intercept above is only an example. Change the fields and the callback to match the business logic.

`examples/custom_extension_rail.py` in the repository shows how to read the configuration and write logs. On the enterprise image, do not set `AGENT_EXTRA_RAILS` to `examples.custom_extension_rail`. The image already has an `examples` package in site-packages, and that package hides the repository `examples/` directory. Use your own package name, for example `my_ext.sensitive_rail`.

## Callbacks and configuration location

A custom Rail is called only for the callbacks it overrides. Every callback receives the same extension configuration for the current turn. The difference is when the callback runs and where the configuration sits. Prefer `get_extension_config_from_ctx(ctx)`.

| Callback | When it runs | Where to read the configuration |
| --- | --- | --- |
| `before_invoke` | Start of the turn | `ctx.inputs.run_context.extra["extension_config"]` |
| `after_invoke` | End of the turn | `ctx.inputs.run_context.extra["extension_config"]` |
| `before_task_iteration` | Start of each outer task-loop round | `ctx.inputs.run_context.extra["extension_config"]` |
| `after_task_iteration` | End of each outer task-loop round | `ctx.inputs.run_context.extra["extension_config"]` |
| `on_user_message` | Before user input is written into the conversation | `ctx.extra["run_context"].extra["extension_config"]` |
| `before_steering_drain` | Before queued follow-up messages are taken | `ctx.extra["run_context"].extra["extension_config"]` |
| `before_model_call` | Before the model is called | `ctx.extra["run_context"].extra["extension_config"]` |
| `after_model_call` | After the model returns | `ctx.extra["run_context"].extra["extension_config"]` |
| `on_model_exception` | When the model call fails | `ctx.extra["run_context"].extra["extension_config"]` |
| `before_tool_call` | Before a tool runs | `ctx.extra["run_context"].extra["extension_config"]` |
| `after_tool_call` | After a tool finishes | `ctx.extra["run_context"].extra["extension_config"]` |
| `on_tool_exception` | When a tool fails | `ctx.extra["run_context"].extra["extension_config"]` |
| `after_react_iteration` | After one successful model-and-tool round | `ctx.extra["run_context"].extra["extension_config"]` |

## Deploy to AgentServer

Set `AGENT_EXTRA_RAILS` to Python module paths. Separate multiple modules with semicolons:

```bash
export AGENT_EXTRA_RAILS="my_ext.sensitive_rail;my_ext.audit_rail"
```

Requirements:

- The module and its dependencies must already be importable in the AgentServer Python environment.
- Enterprise production deployments use images. Install the custom package into the AgentServer image, or place it in a directory that process can import. A running container does not automatically include files from a development checkout.
- Restart AgentServer after changing the environment variable or replacing the module.
- The enterprise startup package writes `AGENT_EXTRA_RAILS` into the AgentServer environment. An empty value mounts no custom Rail.

If a module fails to import, or does not provide `register_rails()`, AgentServer skips that module, writes a warning, and continues loading the other Rails.

## Confirm the configuration arrived

On the enterprise edition, you can temporarily enable the built-in debug Rail. It logs a redacted summary and omits `params` and `hook_config`:

```bash
export AGENT_EXTENSION_CONFIG_DEBUG_RAIL=1
```

It is off by default. After the log shows the extension configuration names and count, turn the switch off. Business logic still belongs in your own custom Rail.

## Notes

- `params`, `data`, and **Custom config** must be JSON objects.
- For extension configuration to change chat behavior, all of the following are required: the entry is enabled, it is bound to an Agent template, that template is assigned to a cluster, and AgentServer has mounted a custom Rail that reads the configuration.
- After an administrator updates an extension configuration that a cluster already uses, the runtime syncs the new configuration. Whether an existing session reads the new values immediately depends on whether that session reloads enterprise configuration.
- An `extension_config` value supplied on the request does not override the configuration delivered from the management plane.
