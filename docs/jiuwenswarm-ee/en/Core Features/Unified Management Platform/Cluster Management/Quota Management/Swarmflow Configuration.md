# Swarmflow Configuration

## Overview

SwarmFlow is a background workflow mechanism within a team that supports start/stop and checkpoint resume: business processes are orchestrated as workflow scripts and scheduled and executed deterministically by the engine — suited to scenarios where the process is predictable, concurrency is controllable, and human review steps are required.

**Swarmflow Configuration** controls the SwarmFlow (dynamic workflow) capability at the cluster level. Administrators can configure parameters such as the enablement switch, agent concurrency caps and the token budget cap; once saved, the configuration is pushed to the cluster gateway. Users enable the Swarmflow tool in cluster sessions, and workflow scripts execute according to the established policy.

A policy can control the following items:

| Item | Description |
| ---- | ---- |
| **Allow Swarmflow** | Capability switch. When off, subjects matching this policy cannot enable Swarmflow; it becomes usable in the user console only when on. |
| **Enabled by default for new sessions** | Default enablement state when a session makes no explicit choice. |
| **Concurrent workflow cap** | Maximum number of SwarmFlow workflows running in parallel within a single session. |
| **Agents per run cap** | Maximum number of agents a single SwarmFlow run may spawn. |
| **Total agent hard cap** | Maximum total number of agents spawnable across all workflows combined. |
| **Token budget** | Total token budget for SwarmFlow runs in the session. |

If no Swarmflow policy is configured, the Swarmflow feature is not allowed in the user console.

## Usage flow at a glance

1. Open the target cluster's details and go to "Other settings → Quota management → Swarmflow configuration", then create at least one policy.
2. Users turn on **Dynamic workflow** from the input-area menu of a new cluster-mode session.
3. At runtime, the engine executes according to the policy.

## Management console

### Entry

Go to "Console → Cluster Management", open the target cluster's details, switch to the **Other settings** tab and select "Quota management → Swarmflow configuration" in the left directory. The page has a single **Policy management** sub-tab: create, edit, enable/disable and delete the cluster's Swarmflow policies.

The page states the current effective rule: among enabled policies matching the current subject, **the one with the largest priority number wins**; on ties, the policy saved last takes effect. When no enabled policy matches, Swarmflow falls back to the engine default — the dynamic workflow entry does not appear in the user console.

![Swarmflow policy list](../../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Quota%20Management/Swarmflow%20Configuration/swarmflow-01-list.png)

### Creating a policy

Click **New policy** in **Policy management**, fill in the following fields and click **Save**.

![New policy](../../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Quota%20Management/Swarmflow%20Configuration/swarmflow-02-create.png)

| Field | Description |
| ---- | ---- |
| **Policy name** | Required, display name for the manager, up to 128 characters. Defaults to `team-swarmflow` for new policies. |
| **Priority** | Required, integer, **larger wins**. On ties the policy saved last takes effect; both creating and editing refresh the "saved last" time. Defaults to 0. |
| **Policy description** | Optional, explains the purpose, up to 512 characters. |
| **Match scope** | Required. Choose "Available to all" or "Available to some"; the latter matches users (user_id) / organizations (group_id) / Agents (bot_id) by conditions, combinable with AND / OR. A policy without conditions acts as the cluster default and is shown as "Full match (cluster default)" in the list. |

The remaining fields are described above.

### Editing, disabling and deleting

- **Edit**: click **Edit** in the row to modify the policy name, description, priority, match scope, gate switch and each cap; saving likewise pushes to the gateway first and then writes to the manager.
- **Disable**: toggle the switch in the **Enabled** column of the list. After disabling, subjects that previously matched the policy fall through to the next matching rule; when nothing matches, engine defaults apply.
- **Delete**: click **Delete** in the row and confirm. The fall-through after deletion is the same as disabling.

## User console

In cluster-mode sessions, SwarmFlow is provided as the **Dynamic workflow** switch:

- The switch entry appears only in cluster mode when the matched policy enables **Allow Swarmflow**; with no policy configured in the enterprise deployment, the entry is not enabled by default.
- Only brand-new sessions can toggle the switch; once the team has started, the switch is read-only.
- The default enablement state of a new session is determined by the matched policy's "Enabled by default for new sessions".

![Dynamic workflow switch in the user console](../../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Quota%20Management/Swarmflow%20Configuration/swarmflow-03-user-toggle.png)

Runtime behavior:

| Scenario | Behavior |
| ---- | ---- |
| Normal operation | A script is generated from natural language, or a given script is executed. |
| Token budget exhausted | Workflows stop consuming further; the UI shows "Session budget exhausted" or "Run budget exhausted". |
| Parallel workflows reach the concurrent-run cap | New workflows are spawned only after a running workflow finishes. |
| A run's agent count or the total agent count reaches the cap | Excess agents wait and execute after preceding agents finish. |
| The policy disallows Swarmflow | The user console shows no enablement entry, so the Swarmflow tool cannot be used. |

## Notes

- In the enterprise deployment, when no effective policy matches (including when no policy is configured at all), the dynamic workflow entry does not appear in the user console; to open it up, configure at least one policy that is "Available to all" with **Allow Swarmflow** on.
- Policy configuration values are validated: non-switch values must be positive integers, and the **Total agent hard cap** must be greater than or equal to the **Agents per run cap**.
- Saving, enabling/disabling and deleting a policy all sync to the cluster gateway first and then land in the manager; if the gateway is unreachable, the operation fails — check the gateway connection and retry.
- Except for the token budget cap, it is recommended to set concrete values for all other items.
