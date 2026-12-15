# Runtime Resources

## Overview

**Runtime resources** are what you get when a [Runtime Template](../Runtime%20Resources/Runtime%20Templates.md) in Manager is bound to a cluster. Each runtime creates and maintains an AgentServer instance pool in the cluster based on one runtime template: Pods are started on demand when sessions arrive and reclaimed when idle (see [Resource Elasticity](../../Resource%20Elasticity.md)).

A runtime does not define the container specification or the pool parameters. They come from the runtime template it references. The same runtime template can be bound to several clusters, and it can be added more than once in the same cluster with different authorization scopes for different users.

For a member to hold a normal conversation, all of the following must be true: the member is admitted to the cluster, at least one Agent authorization covers the member, and at least one **runtime** authorization covers the member (see [Agent Resources](./Agent%20Resources.md)).

## Workflow

1. Under **Runtime Resources**, prepare the container templates and the runtime templates.
2. Add Agent templates under **Agent resources** of the cluster.
3. Add runtimes under **Runtime resources** of the cluster, and set their authorization scope and priority.
4. When an authorized user starts a session, the system matches a runtime by priority and assigns a Pod from its instance pool.

## Manager Configuration

### Entry

Go to **Cluster Management**, select **Configuration workspace** on the cluster card, and then select **Runtime resources** on the left.

![Cluster Management](../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Runtime%20Resources/cluster-runtime-01-entry.png)

![Runtime resources of the cluster](../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Runtime%20Resources/cluster-runtime-02-list.png)

The list shows the runtimes added to this cluster, including the resource name, resource description, runtime template, authorization scope, priority, granted by, expiry time, enabled status, and update time. Use the search box to find a runtime by resource ID, resource name, resource description, template ID or name, granted by, or priority.

### Add a Runtime

Select **Add Runtime**, fill in the fields, and select **Confirm**:

![Add Runtime](../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Runtime%20Resources/cluster-runtime-03-add.png)

| Field | Required | Description |
| ---- | ---- | ---- |
| **Select runtime templates** | Yes | Select one from the runtime template list. You can search by template name or ID. If no usable template exists, select **Open Runtime Templates →** to create or enable one first |
| **Resource ID** | No | Auto-generated if blank. Letters, digits, underscore and hyphen only, up to 100 characters |
| **Resource Name** | Yes | Up to 128 characters. After you select a runtime template, the template name is filled in automatically and can be changed |
| **Resource Description** | No | What the runtime is for. Up to 512 characters |
| **Priority** | Yes | Integer. The default is 0, and smaller numbers win. Enabled runtimes in one cluster cannot share a priority |
| **Authorization Scope** | No | **Available to all** or **Partially available**. The default is Available to all. See the section below |
| **Expires At** | No | The authorization expires at this time. Leave empty for no expiration |

### Authorization Scope and Matching Rule

- **Available to all**: all admitted users in this cluster can use the runtime.
- **Partially available**: matches by conditions. Select **+ Add condition** to add a condition. Each condition consists of a field, an operator, and values. The field can be **Group** (corresponding to organizations under Identity Center), **User**, or **Cluster Agent**. The operator is `in` or `not in`. Values are selected from a searchable, multi-select drop-down list of existing groups, users, or cluster Agents. When there is more than one condition, they are combined in groups, and each group can be switched between AND and OR. The expression preview is shown at the bottom of the dialog.

![Condition settings for Partially available](../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Runtime%20Resources/cluster-runtime-04-scope.png)

If you select **Partially available** without adding any condition, any user_id / group_id / bot_id matches.

When a user starts a session, the system goes through the enabled runtimes of this cluster **from the smallest priority to the largest** and uses the first runtime whose authorization scope matches, together with the instance pool of its runtime template. You can therefore use priority to separate user groups, for example a high-spec pool for a specific organization and a standard pool as the fallback for everyone.

### Edit, Disable, and Delete

- **Edit**: select **Edit** in the row to change the resource name, resource description, bound runtime template, priority, authorization scope, and expiry time. When you replace the template, the resource ID stays the same and the configuration is synced to Runtime again.
- **Disable**: use the switch in the **Enabled** column. A disabled runtime no longer takes part in matching, and its configuration is kept.
- **Delete**: select **Delete** in the row, or select several rows and remove them in bulk.

## Notes

- After you add, modify, disable, or delete a runtime, the configuration is delivered to the gateway and triggers a runtime refresh. Existing sessions are not affected. Starting new sessions may be slower during the change, and repeated changes within a short time may be temporarily rejected by the capacity protection and recover automatically later. Make changes during off-peak hours.
- A runtime only decides who uses which instance pool. Change the container specification and pool parameters under **Runtime Resources → Runtime Templates**.
- Configuring Agents alone is not enough. Configure runtimes as well, and make sure the authorization scopes of both cover the target users.
