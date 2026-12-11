# Agent Resources


## Overview

**Agent resources** are the result of binding an **Agent template** from Manager onto a specific cluster. Administrators select an Agent template on the cluster, enter a resource name, and set the authorization scope. After the configuration is delivered, only authorized users can use that Agent for conversations in the cluster’s user console. An Agent itself does not define models, skills, connectors, or similar capabilities—those come from the Agent template it references. The same Agent template can be configured on multiple clusters, and it can also be added more than once on the same cluster (for example with different authorization scopes for different organizations or users).


Typical uses:

- Limit available Agents by organization or user—for example, a support organization can use only the support assistant, while an engineering organization uses the engineering assistant.
- Set an expiration time for temporary access so authorization ends automatically when it expires.


## Manager Configuration


### Entry Point

Go to **Cluster Management**, open the target cluster, then switch to the **Agent resources** tab.

![Cluster Agent list](../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Agent%20Resources/cluster-agent-01-list.png)

The list shows Agents already added to this cluster, including resource name, referenced Agent template, authorization scope, granted by, expiration time, enabled status, and update time.


### Add an Agent

Click **+ Add Agent Template**, fill in the fields below, then click **Confirm**:

![Add Agent](../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Agent%20Resources/cluster-agent-02-add.png)

| Field | Description |
| ---- | ---- |
| **Agent Template** | Required. Select the Agent template to bind to this cluster. The list comes from **Agent Resources → Agent Templates**. If no options appear, click **Open Agent Templates →** to create or enable templates. |
| **Resource ID** | Optional. Identifier for this Agent resource within the cluster. Leave blank to generate automatically. Letters, digits, underscore, and hyphen only, up to 100 characters. |
| **Resource Name** | Required. Display name for this Agent in the cluster. Visible in the user console, up to 128 characters. After you select an Agent template, if the name is still empty, the template name is filled in automatically and can be edited. |
| **Resource Description** | Optional. Purpose notes, up to 512 characters. |
| **Authorization Scope** | Optional. Controls which users can use this Agent. Default: **Available to all**. See **Authorization Scope** below. |
| **Expires At** | Optional. Authorization for this Agent becomes invalid after this time. Leave empty for no expiration. |


### Authorization Scope

Authorization scope decides which of the users already admitted to this cluster can use the Agent.

- **Available to all**: Every user admitted to this cluster can use the Agent.
- **Partially available**: Match by conditions. Available fields are **Group** (maps to an **organization** in Identity Center) and **User**. Operators support `in` / `not in`, and you can add multiple conditions. The page shows an expression preview, for example `group_id in ('demo_org')` or `user_id in ('demo_user', 'user1')`.

Notes:

- Authorization scope only controls whether a user can use the Agent. It does not replace cluster admission. Users must still be admitted before they can sign in to the user console.
- When you choose **Partially available** and fill in organization or user match conditions, the system automatically adds matching cluster admission records if they do not already exist, so you do not have to configure admission twice.
- **Available to all** does not automatically add admission targets. You still need to configure them under **Admission**.


### Edit, Disable, and Delete

- **Edit**: Click **Edit** on a row to change the resource name, resource description, bound Agent template, authorization scope, and expiration time. Changing the template keeps the resource ID unchanged and redelivers the configuration to the gateway.
- **Disable**: Use the **Enabled** switch in the list. When disabled, the user console no longer offers this Agent. The configuration is kept and can be re-enabled at any time.
- **Delete**: Click **Delete** on a row, or select multiple rows and click **Delete** in the page header to remove them in bulk.

## User Console Usage

After a user signs in to the user console, the system lists the Agents the user is authorized to use. After the user selects an Agent, the conversation runs with the Agent template that Agent references (models, skills, connectors, and related settings all come from the template).

![Select Agent](../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Agent%20Resources/cluster-agent-03-select-agent.png)

## Notes

- After you add, change, disable, or delete an Agent, the configuration is delivered to the gateway and triggers a forced runtime refresh (`config_refresh`): all AgentServer pods under that runtime drain gracefully and rebuild with the new configuration. Existing sessions are unaffected. New sessions may start more slowly during rebuild, and rapid consecutive changes may be temporarily rejected by capacity protection until the system recovers. Prefer making changes during low traffic.
- An Agent only decides who can use which Agent template. Changes to models, skills, and other content inside a template are made under **Agent Resources → Agent Templates**. Saving them also delivers the update and refreshes the runtime.
- Configuring Agents alone is not enough. You must also configure [Runtime Resources](./Runtime%20Resources.md), and both authorization scopes must cover the target users.
