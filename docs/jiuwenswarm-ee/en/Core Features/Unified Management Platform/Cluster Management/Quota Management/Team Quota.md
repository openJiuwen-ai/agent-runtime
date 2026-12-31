# Team Quota

## Overview

**Team quota** limits the number of teams created in cluster mode at three levels: the number of teams each organization can create, the number of teams each user can create, and the number of members each team can hold (including the Leader, the team owner). After an administrator configures quota policies in Manager and delivers them to the runtime, the system validates new team creation and adding teammates against the currently matched policy. When a limit is reached, the system rejects that creation or addition; existing teams and members stay unchanged.

Quota has three items:

| Quota | Default | Counting rule |
| ---- | ---- | ---- |
| **Max teams per org** | 2147483647 (unlimited) | Total active teams owned by every member and every Bot in the organization. 2147483647 means the organization has no cap. |
| **Max teams per user** | 2147483647 (unlimited) | Teams owned by this user. Joining someone else's team does not count. Deleting a team frees the quota. 2147483647 means unlimited. |
| **Max team size (including leader)** | 2147483647 (unlimited) | Whole-team size, including the Leader. 5 means the Leader plus at most 4 teammates. Seats are occupied when a teammate is actually spawned, and released when the teammate leaves or goes offline. The limit comes from the policy matched by the **team owner**. 2147483647 means unlimited. |

When no policy is configured, the defaults above apply: all three items are unlimited (2147483647). To set limits, configure an explicit policy for the cluster.

Typical uses:

- Configure an "available to all" default policy on a cluster to limit team count and team size for all users.
- Configure more specific policies by organization or user, for example a higher team count for an engineering organization.
- Set a total team cap for a specific organization so it does not exhaust the cluster's team resources.

## Quota priority and validation

The three team quota limits are referred to below as X, Y, and Z:

- **X**: Max teams per user
- **Y**: Max team size (including leader)
- **Z**: Max teams per org

**How a policy is selected**: Among enabled policies that match the current subject, the one with the **largest priority number** takes effect. On a tie, the policy **saved last** (latest update time) wins; creating and editing both refresh that time. If no policy matches, the **Match all (instance default)** policy applies; if there is none, all items fall back to 2147483647 (unlimited).

**How the organization limit Z is resolved**: Only full-match policies, or **organization-level policies** that do not mention a user or Bot, participate in selecting the highest-priority Z. Explicitly setting Z to 2147483647 still counts as a match and does not fall through. When no organization-level policy matches, Z falls back to the Z of the highest-priority matching user policy (unless that policy matches by Bot); if there is none, Z is 2147483647 (unlimited).

**How validation runs at runtime** (based on the team owner's identity):

- **Creating a team**: First check whether the whole-team size (including the Leader) requested in the message exceeds Y; then check the team count organization-first (Z), then user (X). When the organization quota is full, `Create failed. An organization can have at most {limit} teams` is shown first, followed by `Create failed. A user can have at most {limit} teams` for the user quota.
- **Adding teammates / spawning members**: Validated against Y for the whole team. Joining an existing team (`join`) does not occupy a seat; spawning a new member (`spawn`) does.
- **Quota unavailable**: The UI shows "Quota status unavailable" and does not block the operation.

## Workflow overview

1. Open the **Team quotas** page for the target cluster: click **Cluster Management** in Manager's left navigation, find the target cluster and click **Configuration workspace**, then click **Other settings** in the workspace navigation and choose **Team quotas** from the **Quotas** group in the **Settings directory** on the left. You can also click **Team quotas** (marked **Optional**) in the **Optional settings** area of the **Configuration workspace** page. Creating an "available to all" policy first is recommended; without any policy, all three items are unlimited by default.
2. After saving, the policy is delivered to the cluster Gateway. New team creation, the whole-team size requested in the message, and spawning teammates are then validated against the latest matched limits.
3. Users see used and limit in the new cluster-mode session and in **Team Management**. When a limit is reached, they can no longer create teams or add teammates.
4. Administrators scroll down to **Occupancy** on the same page to view occupancy by organization, user, and team, and can lower or disable policies. Teams already above a new limit are not deleted and no members are removed; they simply cannot create new teams or add members until occupancy drops back within the limit.

## Manager configuration

### Entry point

Click **Cluster Management** in Manager's left navigation to open the service instance list, then click **Configuration workspace** on the target cluster's row to open the cluster workspace. From there, either path opens the same page:

- Click **Other settings** in the workspace navigation. In the **Settings directory** on the left, the **Quotas** group lists Scheduled task quotas, Workspace quotas, Team quotas, and Swarmflow quotas; click **Team quotas**. The directory also has **Logging** and **Other** groups.
- Or click the **Team quotas** card (marked **Optional**) in the **Optional settings** area of the **Configuration workspace** page.

The page is one long page: **Quota Policies** is at the top and **Occupancy** is below; **scroll down** to see occupancy:

- **Quota Policies**: Create, edit, enable/disable, and delete quota policies for this cluster.
- **Occupancy**: View the cluster's current organization occupancy and user occupancy.

The page describes the current effective rule: among enabled policies that match the current user, the one with the **largest priority number** wins; on a tie, the policy saved last wins. If none match, the full-match instance default policy applies; otherwise nothing is limited (2147483647 per item).

![Team quota policy list](../../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Quota%20Management/Team%20Quota/team-quota-01-list.png)

### Create a quota policy

In **Quota Policies**, click **+ New policy**, fill in the fields below, then click **Save**. Saving first delivers the policy to the cluster Gateway and then writes it to Manager. If delivery fails, the save fails and the cluster keeps the previous policy.

![New team quota policy](../../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Quota%20Management/Team%20Quota/team-quota-02-create.png)

| Field | Description |
| ---- | ---- |
| **Policy name** | Required. Display name in Manager, up to 128 characters. Defaults to `team-quota` for a new policy. |
| **Priority** | Required. Integer from 0 to 2147483647. **Larger numbers win.** Multiple policies may share the same priority; if they match at the same time, the one saved last wins. Creating and editing both refresh the "saved last" time. Default 0. An out-of-range value shows "Priority must be an integer from 0 to 2147483647". |
| **Description** | Optional. Purpose notes, up to 512 characters. |
| **Match scope** | Required. **Available to all** or **Partially available**. Partially available matches users and organizations by conditions, combined with AND / OR. |
| **Max teams per user** | Required. Integer from 1 to 2147483647. Default 2147483647. |
| **Max team size (including leader)** | Required. Integer from 1 to 2147483647. Default 2147483647. |
| **Max teams per org** | Required. Integer from 0 to 2147483647. Default 2147483647. 2147483647 means unlimited (legacy 0 is also treated as unlimited). |

### Edit, disable, and delete

- **Edit**: Click **Edit** on a row to change the policy name, description, priority, match scope, and the three limits.
- **Disable**: Use the **Enabled** switch in the list. After disable, subjects that previously matched this policy fall through to the next matching rule; if none matches, the unlimited default applies.
- **Delete**: Click **Delete** on a row and confirm. After deletion, the fallback rule is the same as for disabling.
- **Lower a limit**: Saving takes effect immediately for later team creation and member additions. Existing teams and members stay unchanged.

### Team occupancy

Scroll down to **Occupancy** on the same page. The page notes "Counts occupancy leases via this instance's Gateway. AgentServer pods are not scanned." — that is, the cluster Gateway counts currently occupied seats without scanning each AgentServer. Both tables can be refreshed with **Refresh**:

- **Organization occupancy**: Lists used teams and limit by organization. The limit is shown as an actual number, e.g. 2,147,483,647 means unlimited.
- **User occupancy**: Lists used teams and the current effective limit by User, Org, and Bot (there is no separate "Default" column). Rows with an expand button can be expanded to show each team under that identity, with the team's used members and member limit.

When there is no occupancy, the list shows "No occupancy yet. Rows appear after users create teams." Records appear only after users create teams.

If the occupancy area shows a red "Load failed: <error detail>", Manager failed to read usage from the instance's Gateway. This does **not** mean occupancy is empty. Check that the instance's Gateway connection is working, then click **Refresh** to retry.

![Team occupancy](../../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Quota%20Management/Team%20Quota/team-quota-03-usage.png)

## User console

### Cluster mode

When an enterprise user switches the chat to Cluster mode in a new session, the input area shows quota hints:

- Below the limit: `{used} used / {limit} limit`. When the limit is 2147483647, it shows "unlimited". The user console persistently shows only the user quota; the organization quota only blocks creation and is not shown persistently.
- User quota full: `Create failed. A user can have at most {limit} teams`; the new team cannot be created.
- Organization quota full: `Create failed. An organization can have at most {limit} teams`; the new team cannot be created. The organization quota is checked before the user quota.
- Quota temporarily unavailable: "Quota status unavailable"; input is not blocked.

![Quota hint in a new cluster-mode session](../../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Quota%20Management/Team%20Quota/team-quota-04-user-chat.png)

What happens when the team size limit is reached:

| Scenario | Message | Behavior |
| ---- | ---- | ---- |
| Adding more teammates | `Team is full: at most {limit} members including the Leader; cannot add more teammates` | Rejects the addition; existing members stay unchanged. |
| Whole-team size requested in the message exceeds the limit at creation | `Cannot create: you asked for a {requested}-person team, but this team allows at most {limit} members including the Leader.` | The team is not created and no team quota is consumed. |
| Preset team size exceeds the limit at creation | `Cannot create: this team template has {team_size} members including the Leader, which exceeds the limit of {limit}.` | The team is not created and no team quota is consumed. |
| Member quota check temporarily unavailable | `Member quota check is temporarily unavailable; no member was created. Please try again later` | No member was added; retry later. |

Deleting your own team releases both the user and organization team quota. When a teammate leaves or is removed, the team member seat is released and can be used to add another teammate.

### Team Management page

- Under **Existing teams**, the summary shows `{count} team(s) · {used} used / {limit} limit` (the limit shows "unlimited" when it is 2147483647). If quota cannot be read, the same position shows a red "Quota status unavailable" with the error detail, and the team list remains visible.
- Each row shows the session, creation time, status, and number of human members.
- Deleting a team releases the user and organization quota; refresh to confirm.

![Team Management](../../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Quota%20Management/Team%20Quota/team-quota-05-team-management.png)

## Notes

- Changing a policy immediately affects later team creation and member additions. Lower limits during low-traffic hours. Teams already above a new limit are kept; they just cannot create new teams or add members.
- Occupancy and limits in Manager come from the instance's Gateway. If the occupancy area shows "Load failed: <error detail>" or the user console shows "Quota status unavailable", check the instance's Gateway connection first instead of assuming occupancy is empty or zero.
