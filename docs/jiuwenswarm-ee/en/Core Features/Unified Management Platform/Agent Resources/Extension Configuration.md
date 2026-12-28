# Extension Configuration

## Overview

**Extension Configuration** is a set of custom parameters maintained on the management plane and delivered with an Agent template. A custom Rail on AgentServer reads these parameters. The product does not call functions from this configuration, and the Gateway does not execute it.

Custom Rails are mounted on AgentServer with the `AGENT_EXTRA_RAILS` environment variable. Extension configuration delivers the JSON entered on the management plane into that Rail's callback context. The Rail decides which callback reads the configuration and whether to intercept the turn.

An extension configuration does not take effect by itself. It must be referenced by an **Agent template**, and that Agent template must be assigned to a cluster before the configuration is delivered to the runtime plane.

Unlike **Models**, slots such as “Default Model” on an Agent template usually accept only one entry, while the **Extension Configuration** slot can reference **multiple** entries. The runtime injects only enabled configurations into the custom Rail.

Typical uses:

- Administrators centrally deliver enterprise parameters, such as tool allow-lists or sensitive-word rules. End users cannot change these parameters themselves.
- The same extension configuration can be reused by multiple Agent templates. Updating it once syncs to all clusters that reference it.
- After a custom Rail reads the parameters, the Rail decides how to handle the current chat turn or tool call.

## Workflow overview

End-to-end activation:

1. On the management plane, go to **Workbench → Agent Resources → Extension Configuration**, create an extension configuration, and fill in the name and the JSON for the Rail.
2. In **Workbench → Agent Templates**, under **Template references**, select one or more enabled extension configurations for the **Extension Configuration** slot.
3. Assign that Agent template to a cluster and grant it to organizations or users.
4. Deploy the matching custom Rail on AgentServer and set `AGENT_EXTRA_RAILS`.
5. After users sign in to the user plane, conversation requests load these extension configurations from the template. Users do not configure them separately. The custom Rail reads the configuration from the callback context of the current turn.

## Management plane configuration

### Create an extension configuration

Go to **Workbench → Agent Resources → Extension Configuration**, click **Create Extension Configuration**, fill in the fields below, then click **Save**:

| Field | Description |
| ---- | ---- |
| **Template name** | Required. Display name on the management plane; shown when selecting extension configuration in an Agent template. Up to 128 characters. |
| **Template description** | Optional. Usage notes, up to 512 characters. |
| **params** | Optional. Static parameters for the custom Rail, as a JSON object, for example `{"allowed_tools": ["bash", "read_file"]}`. |
| **data** | Optional. Extra fields for this entry, as a JSON object. Leave empty or use `{}` for none. |
| **Custom config** | Optional. User-defined settings as a JSON object, for example `{"sensitive_words": ["example"]}`. Leave empty for none. |

On save, the management plane writes default values for compatibility fields that the API still requires. Those fields are not shown on the page, and the product does not schedule or execute logic from them.

### Edit, disable, and delete

- **Edit**: Click **Edit** on a row to change the template. If referenced by Agent templates on a cluster, saving pushes the change to the gateway. Compatibility fields already stored on an existing template are kept.
- **Disable**: Use the **Enabled** switch in the list. An extension configuration that is still referenced by an Agent template cannot be disabled directly. When disabled, the extension configuration no longer appears in Agent template pickers, and Agents that already referenced it stop receiving it. The runtime filters out `enabled=false` entries.
- **Delete**: Click **Delete** on a row. Only entries with **References** = 0 can be deleted. Deletion fails while Agent templates still reference them.

### Bind to an Agent template and assign to a cluster

Extension configuration must be bound to the **Extension Configuration** slot of an **Agent template**, then that template must be assigned to a cluster, before it is delivered to the runtime plane.

1. **Bind extension configuration**: Go to **Workbench → Agent Templates**, create or edit the target template, add the **Extension Configuration** slot under **Template references**, select one or more enabled entries, and save.

   ![Bind extension configuration to an Agent template](../../../../zh/assets/核心功能/统一管理平台/Agent资源/扩展配置/ext-02-agent-template-slots.png)

2. **Assign to a cluster**: Follow the **Configure cluster settings** section in [Quick Start](../../../Getting%20Started/Quick%20Start.md) to add the Agent template to a cluster and grant access.

## User plane usage

After users sign in to the user plane, the system loads extension configurations from the Agent templates they are authorized to use. Users do not configure them separately. After a custom Rail is mounted, it can read these configurations from the callback context of the current turn. The product does not automatically execute processing logic from the configuration.

![User-plane chat](../../../../zh/assets/核心功能/统一管理平台/Agent资源/扩展配置/ext-03-user-chat.png)

Notes:

- The enterprise user plane does not let users add or edit extension configuration. Administrators deliver the configuration list through Agent templates.
- After an administrator changes extension references on an Agent template, or changes an extension configuration that a cluster already uses, the system syncs the new configuration to the runtime plane. Whether an existing session reads the new configuration immediately depends on whether that session reloads enterprise configuration.
- If no custom Rail is mounted, extension configuration is only delivered and loaded with the template. It does not change chat behavior.

## Notes

- `params`, `data`, and **Custom config** must be valid JSON objects.
- For extension configuration to affect chat behavior, all of the following are required: the template is enabled, it is bound to an Agent template, and AgentServer has mounted a custom Rail through `AGENT_EXTRA_RAILS` that reads the configuration.
- Skill sources and connector sources are not maintained in extension configuration. Configure them on the corresponding skill-source and connector-source pages.
