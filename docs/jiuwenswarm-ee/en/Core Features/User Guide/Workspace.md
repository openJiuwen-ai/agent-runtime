# Workspace

## Overview

**Workspace** is the personal disk space under the current account where Agent task files and configuration live. Attachments uploaded in chat, task outputs, skill packages, role settings, and similar content are stored here. The user-facing **Workspace** page lets you view usage, browse directories, preview or download files, and clean deletable content. When space is insufficient, you can request an expansion.

Typical uses:

- Check used space against the quota limit, and clean task outputs or attachments you no longer need.
- Locate session outputs in the directory tree, then preview or download them locally.
- Request expansion when usage approaches the limit; after an administrator approves, the higher quota takes effect.



## User Console Operations

### Open Workspace

After signing in, click **User context** in the lower left and confirm that the available Agent is selected under **Agent**. The workspace is bound to the current account and the selected Agent’s access context; switching Agents may change the directories and usage you see.

In the left navigation, click **Workspace** to open the workspace management page. The top of the page shows usage; below that, the left side is the directory tree and the right side is content preview.

![User console workspace](../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Quota%20Management/User%20Space%20Quota/workspace-quota-04-user-space.png)

### View Usage

The top **Workspace usage** bar shows:

- **Used / limit** (for example `6.81 MB / 20.0 GB`)
- **Usage percentage**
- **Status** (OK / Warn / Block)

Click **Refresh** to re-meter current usage. Status meanings:

| Status | Condition | Impact on daily use |
| ---- | ---- | ---- |
| **OK** | Used space is below the warn threshold | Uploads, file generation, and chat writes work normally. |
| **Warn** | Used space has reached the warn threshold but not the block threshold | The page indicates you are approaching the limit. Writes are still allowed; clean up or request expansion soon. |
| **Block** | Used space has reached the block threshold | Write operations that would increase usage are rejected. Browse, preview, download, delete, and expansion requests remain available. |

Warn and block percentages are configured by administrators in the quota policy (common defaults are 80% warn and 100% block). After reaching the block threshold, clean deletable files first, or request expansion.

### Preview and Download

1. In the left **Workspace** directory tree, expand folders and click a file or directory.
2. The right **Content Preview** pane shows path, zone, size, modified time, whether the item is deletable, and related metadata.
3. For files: you can **Download**. Text-like files can also be previewed on the right. Text preview shows up to about **512 KiB** by default; content beyond that is truncated with a notice—download for the full file. Common previewable types include:
   - **Markdown**: `.md`, `.mdx` (rendered as Markdown)
   - **Plain text / logs**: `.txt`, `.log`, `.csv`
   - **Structured text**: `.json`, `.jsonl`, `.yaml`, `.yml`, `.xml`, `.html`, `.css`
   - **Common code**: `.py`, `.js`, `.ts`, `.tsx`, and similar

   Binary content such as images, archives, Office documents, and executables is not shown inline—download to view.
4. For directories: you can **download the whole subtree as a zip**.



### Clean Deletable Files

When space is tight, prefer deleting session outputs and attachments you no longer need.

1. Select **Deletable only**, or select a deletable entry directly in the tree.
2. Confirm the right pane shows **Deletable: Yes**, then click **Delete**.
3. Follow the on-page confirmation to finish deletion.

**Usually deletable** content includes:

- Session task outputs (for example generated files under `projects`)
- Session todo-related files
- Files such as chat attachments

**Not directly deletable here** includes:

- Role setting files (such as `AGENT.md`, `SOUL.md`, `IDENTITY.md`, `USER.md`)
- Skill packages, memory stores, and runtime/extension-related directories
- Session history metadata (handle by deleting or archiving sessions under **Tasks**; you cannot delete individual session history files in Workspace)

For non-deletable items, **Delete** is disabled. High-risk system files are protected on the server; do not force-clean items the UI marks as non-deletable.

### Request Expansion

When cleanup is not enough, or the business needs a higher limit:

1. On the workspace management page, click **Request expansion**.
2. Enter the **Target quota** (must be greater than the currently effective quota), choose a unit (such as GiB or MiB), fill in a **Reason**, and select an **Approver**.
3. After reviewing the form, click **Submit request**.

![Request workspace expansion](../../assets/Core%20Features/User%20Guide/Workspace/workspace-03-expand-dialog.png)

After a successful submit, the page prompts you to track progress under **My requests**.

![Expansion request submitted](../../assets/Core%20Features/User%20Guide/Workspace/workspace-04-expand-submitted.png)

### View My Requests

1. Click **Requests** in the left navigation to open **My requests**.
2. Filter by status: Pending, Approved, Rejected, or Cancelled. You can also search by order number, title, or reason.
3. For requests still **Pending**, you can **Cancel** (withdraw) them.
4. After an administrator approves, the effective quota updates. Return to **Workspace** and refresh usage to see the new limit—no re-login or redeploy is required.

![My requests](../../assets/Core%20Features/User%20Guide/Workspace/workspace-05-my-approvals.png)


## FAQ

| Question | What to do |
| ---- | ---- |
| **No Workspace entry in the sidebar** | The feature is off, or this environment has not delivered quota capability. Ask an administrator to confirm that user space quota is enabled and policies are configured. |
| **Usage stays at 0 or does not update** | Open **Workspace** and click **Refresh** in the top bar. The first visit triggers metering; if it still looks wrong, check service connection status under **Settings**. |
| **Cannot delete the file I want** | The path is in a protected zone (role settings, skills, memory, session metadata, and similar). Archive or delete the session under **Tasks** for session history; do not delete other protected content. |
| **Chat reports insufficient space or cannot write** | Usage may be in the **Block** state. Clean deletable files first, or submit an expansion request and wait for approval before continuing write-heavy tasks. |
| **Expansion stays Pending after submit** | In **Requests**, confirm the approver, and ask them to handle the item in Manager. If urgent, cancel the request, pick another approver, and resubmit. |
| **Approved, but the usage limit did not change** | Return to **Workspace** and click **Refresh**. If it still does not change, note the order number and time, and ask an administrator to check whether the policy was delivered. |
