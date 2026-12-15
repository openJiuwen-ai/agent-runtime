# User Space Quota


## Overview

**User space quota** limits the disk space each workspace identity (a user / organization / bot triple) can use on a cluster. After administrators configure quota policies in Manager and deliver them to the runtime, users can view usage and clean deletable files in the user console. When usage approaches or reaches the limit, the system warns or blocks writes that would use more space. Users can also request expansion; after an administrator approves, the higher quota takes effect.

Typical uses:

- Configure one match-all default quota on a cluster to limit workspace usage for all users.
- Configure more specific policies by organization or user—for example a higher quota for an engineering organization.
- When space is insufficient, the user requests expansion; after approval, the system automatically writes a higher-priority personal policy.

### Related Configuration

Configure the following item in `.env.custom` under the enterprise deployment directory, and apply it through the deployment process. For deployment and configuration steps, see [Cluster Deployment Guide](../../../../Getting%20Started/Cluster%20Deployment%20Guide.md).

| Setting | Default | Description |
| ---- | ---- | ---- |
| `WORKSPACE_QUOTA_ENABLED` | `false` | Master switch for **user space quota**. Injected into Manager, the user console, Gateway, and AgentServer. When `true`, quota policies, usage, write gates, and the user console Workspace page are enabled; when `false`, those capabilities are off. |


## End-to-End Flow

The full activation path is:

1. Set `WORKSPACE_QUOTA_ENABLED=true` in `.env.custom` under the enterprise deployment directory, and apply the configuration through the deployment process.
2. Open the target cluster’s **Other settings → Workspace quotas** and create at least one quota policy (a match-all default policy is recommended first).
3. After the policy is saved and delivered to the gateway, users view workspace usage in the user console and clean deletable files as needed.
4. When usage reaches the warn threshold, a reminder appears. When it reaches the block threshold, writes that would increase usage are rejected. Users can request expansion; the new quota takes effect after administrator approval.

## Manager Configuration


### Entry Point

Go to **Cluster Management**, open the target cluster, switch to the **Other settings** tab, then select **Workspace quotas** in the left directory. The page has two areas:

- **Quota Policies**: Create, edit, enable/disable, and delete quota policies for this cluster.
- **User Space Usage**: View cached usage snapshots for this cluster (from metering after users open the workspace; may lag the latest usage slightly).

![User space quota policy list](../../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Quota%20Management/User%20Space%20Quota/workspace-quota-01-list.png)


### Create a Quota Policy

In **Quota Policies**, click **+ New policy**, fill in the fields below, then click **Save**:

![New quota policy](../../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Quota%20Management/User%20Space%20Quota/workspace-quota-02-create.png)

| Field | Description |
| ---- | ---- |
| **Policy name** | Required. Display name in Manager, up to 128 characters. |
| **Priority** | Required. Integer. **Smaller numbers win.** Admin-written policies must be ≥ 0, and non-negative priorities among enabled policies in the same cluster must be unique. Policies written by approved expansion requests use `-1` (multiple may coexist) and always take priority over admin policies. |
| **Description** | Optional. Purpose notes, up to 512 characters. |
| **Match scope** | Required. **Available to all** or **Partially available** (match by `user_id` / `group_id` / `bot_id` conditions). At selection time, among enabled policies on this cluster that match, the one with the smallest priority takes effect. |
| **Tier** | Required. Quota size. Options include unlimited, 0 (no space), preset GiB tiers, or a custom size and unit. |
| **Warn threshold (%)** | Required. Default 80. When used percentage reaches this value, the user is reminded that the quota is almost exceeded; writes are still allowed. |
| **Block threshold (%)** | Required. Default 100, and must be greater than the warn threshold. When used percentage reaches this value, writes that would increase user space usage are rejected. |


### Edit, Disable, and Delete

- **Edit**: Click **Edit** on a row to change policy details. Policies with source **Approval** are locked: quota and match scope cannot be changed; you can only disable or delete them.
- **Disable**: Use the **Enabled** switch in the list. After disable, subjects that previously matched this policy fall through to the next matching rule.
- **Delete**: Click **Delete** on a row. After delete, subjects that previously matched this policy fall through to the next matching rule.
- **Lower the quota**: If existing subjects already use more than the new limit, save asks for a second confirmation. After confirm, those subjects enter the blocked state until they clean up or expand again.


### User Space Usage

Open **User Space Usage** to view totals such as subject count, total used, warning, and blocked, plus a usage list by user / organization / bot. Data comes from the usage cache; records appear after users open the workspace page.

![User space usage](../../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Quota%20Management/User%20Space%20Quota/workspace-quota-03-usage.png)

## User Console Usage

After quota is enabled, users sign in to the user console, open **Workspace** in the sidebar, and use the workspace management page. The top bar shows a usage bar and percentage. Users can refresh usage, browse directories, clean deletable files, and request expansion.

![User console workspace](../../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Quota%20Management/User%20Space%20Quota/workspace-quota-04-user-space.png)

Usage status:

| Status | Condition | Behavior |
| ---- | ---- | ---- |
| **OK** | Used &lt; warn threshold | Normal writes are allowed. |
| **Warn** | Used ≥ warn threshold and &lt; block threshold | Reminds the user that the quota is almost exceeded; writes are still allowed. |
| **Block** | Used ≥ block threshold | Rejects operations that would increase disk usage. Listing, deleting, read-only preview, and requesting expansion remain available. |

You can select **Deletable only** to filter the list. Deletable content mainly includes conversation task artifacts, conversation to-dos, and chat attachments and similar artifact files. Protected paths such as role settings, skill packages, memory stores, and conversation history metadata cannot be deleted. Conversation history must be cleaned by deleting conversations or similar actions; individual history files cannot be deleted directly in the workspace.


### Request Expansion

When space is insufficient or a higher quota is needed, click **Request expansion** on the workspace page:

1. Enter a **Target quota** (must be greater than the currently effective quota), choose a unit (such as GiB or MiB), fill in a **Reason**, and select an **Approver**.
2. Click **Submit request**. After a successful submit, open **My requests** to track progress.

![Request workspace expansion](../../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Quota%20Management/User%20Space%20Quota/workspace-quota-05-expand.png)

![Expansion request submitted](../../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Quota%20Management/User%20Space%20Quota/workspace-quota-06-expand-submitted.png)

3. Open **Requests** in the sidebar to view **My requests**. You can see status (Pending / Approved / Rejected / Cancelled) and cancel pending requests.

![My requests](../../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Quota%20Management/User%20Space%20Quota/workspace-quota-07-my-approvals.png)

4. An administrator signs in to Manager and opens the corresponding **Workspace expansion** request under **Operations → Approval Center** (or **To-do** in the top bar), enters a review comment, then clicks **Approve** or **Reject**.

![Manager Approval Center](../../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Quota%20Management/User%20Space%20Quota/workspace-quota-08-admin-approvals.png)

![Approve workspace expansion](../../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Quota%20Management/User%20Space%20Quota/workspace-quota-09-admin-approve.png)

5. After approval, the system writes a personal quota policy with priority `-1` and delivers it. The effective quota updates on the user side without redeploy. You can view the policy under **Quota Policies** (source **Approval**, locked; only disable or delete).

![Quota policy written after approval](../../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Quota%20Management/User%20Space%20Quota/workspace-quota-10-approved-policy.png)



## Notes

- Changing quota policies is delivered to the gateway and affects write gates. Prefer adjustments during low traffic; lowering a quota may immediately block subjects that are already over the new limit.
- Usage statistics depend on cached snapshots after users open the workspace. The Manager list may lag real-time disk usage slightly.
- Approval-sourced policies cannot have their quota changed directly in Manager; adjust them through expansion approval.
