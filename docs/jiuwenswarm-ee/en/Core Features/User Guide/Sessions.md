# Sessions

## Overview

A **session** is a conversation with an Agent about a task. It includes your messages, the Agent's replies, and any tool calls or files produced while the task runs. Continue in the same session to add context, ask follow-up questions, or revise your requirements. Start a new session for a different task.

Open **Tasks** in the user console to start and manage sessions. Each task in the sidebar represents one session. Select **New task** to start another. The examples in this guide use single-agent mode, labeled **Agent** in the input area.

Common uses include the following.

- Ask a series of questions about the same material and refine the result as you go.
- Keep separate sessions for different topics so you can find and resume earlier work.
- Organize conversations by renaming, pinning, or archiving them.

## Workflow

1. Sign in at the user console address provided by your administrator and check which Agents you can use.
2. Open **Tasks**, select **New task**, enter your request, and send it.
3. Follow the Agent's replies and task status. Attach files, ask questions, or add instructions as needed.
4. Copy replies you want to keep and review any files the Agent provides.
5. Rename or pin sessions for easy access. Archive inactive sessions and restore them when needed.

## User Console Operations

### Sign In and Select an Agent

Open the **user console address** provided by your administrator. For a local account, enter your user ID and password. If your organization has configured enterprise authentication, you can also use the enterprise sign-in button on the sign-in page.

Select **User** in the lower-left corner, then open **Select agent**. Each entry in the list shows the Agent, organization, and cluster. Type a name to filter the list and select the Agent for the intended organization and cluster. If the correct Agent is already selected, go straight to **Tasks**.

![Select an Agent by name, organization, and cluster](../../assets/Core%20Features/User%20Guide/Sessions/session-02-agent.jpg)

Your administrator configures the available Agents. Access depends on your account status, cluster admission, and the permissions granted for the Agent and runtime. If the list is empty, ask your administrator to check [Users](../Unified%20Management%20Platform/Identity%20Center/Users.md), [Cluster Admission](../Unified%20Management%20Platform/Cluster%20Management/Cluster%20Admission.md), [Agent Resources](../Unified%20Management%20Platform/Cluster%20Management/Agent%20Resources.md), and [Runtime Resources](../Unified%20Management%20Platform/Cluster%20Management/Runtime%20Resources.md).

The input area shows the current model. In Enterprise Edition, administrators configure model connections and capabilities. You do not need to enter a service URL or API key. If the model selector is disabled, use the current model.

### Start a Session and Send a Message

1. Open **Tasks** on the left and select **New task**.
2. Describe the task in the input area. Include the context, goal, and output requirements. For example, enter `Write three onboarding tips for new employees. Use at most eight words per tip. Return only the tips.`
3. Press **Enter** or select the send button in the lower-right corner of the input area. Press **Shift + Enter** to insert a line break.
4. A new task appears in the sidebar. The conversation shows your messages and the task status.

![A new task with a request ready to send](../../assets/Core%20Features/User%20Guide/Sessions/session-01-new.jpg)

To continue the same task, send a follow-up in the current session. For example, after receiving the onboarding tips, enter “Add one welcome sentence in under 15 words.” The Agent uses the context of the conversation to answer.

![Example of a follow-up question and reply in the same session](../../assets/Core%20Features/User%20Guide/Sessions/session-03-conversation.jpg)

Select **New task** to work on a different topic. Your existing conversations stay in the sidebar so you can return to them later.

### Attach Files

To ask about a file, attach it before sending the message.

1. Select **+** in the lower-left corner of the input area, choose **Add file**, and select a local file.
2. Wait for the file card to appear. Make sure the upload has finished and no error is shown. To remove an attachment before sending, select the remove button on its card.
3. Explain what you want the Agent to do with the file and send the message. For example, enter “Use the attached agenda to create a checklist for our weekly project meeting.”

![An attached agenda and instructions for creating a checklist](../../assets/Core%20Features/User%20Guide/Sessions/session-04-attachments.jpg)

The console checks the file type, size, and number of attachments. If it reports an unsupported format, a size limit, or an upload failure, follow the prompt and try again.

A successful upload means the file is available to the session. Whether the Agent can interpret images, audio, video, or other content depends on its model and tools. See [Models](../Unified%20Management%20Platform/Agent%20Resources/Models.md). If the Agent cannot read an uploaded file, see the FAQ below.

### Check Progress, Add Instructions, and Stop a Task

After you send a message, the conversation shows the task status. A request may involve several model calls and tool calls, so completion times vary.

| Status | Meaning and action |
| ---- | ---- |
| **Starting…** | The request has been sent and is waiting to start. |
| **Running** | The Agent is working on this request. The reply and execution details update as the task progresses. |
| **Took** | This turn has ended. Review the result or ask a follow-up question. |
| **Message Queue** | Instructions submitted while a task is running wait here for processing. |

While the task runs, the input area displays “Processing, new input will join the queue...” New instructions appear in **Message Queue**. Use the edit and remove buttons on each entry to change pending messages.

To stop the current run, select the **square stop button** in the lower-right corner of the input area. The conversation history remains available. Stopping a task does not undo completed file writes or other tool actions.

If messages are still queued, the queue shows **Paused**. Select **Resume** to continue processing them. To revise the task, you can also enter and send new instructions.

![The paused message queue after stopping a task](../../assets/Core%20Features/User%20Guide/Sessions/session-05-paused.jpg)

### Review Replies and Results

- **Copy a reply**. Select the copy icon below a message to copy its text.
- **Inspect execution details**. Select **Took** or an execution entry in a reply to expand it. When the Agent calls a tool, you can inspect the corresponding result.
- **Open the details panel**. Select **Details panel** in the upper-right corner to view progress, assets, artifacts, and references. Entries appear when content is available. A simple question may have no progress items or artifacts.
- **Use generated files**. If a reply or the artifacts section contains a file card, use its controls to open or download the file. Preview support depends on the file type. Download files you need to keep.

### Switch Between and Organize Sessions

Select a conversation in the **Tasks** sidebar to review its history and continue the task in the input area.

Hover over a conversation and select **More actions** to open its menu.

![The session menu with Pin, Rename, Archive, and Delete](../../assets/Core%20Features/User%20Guide/Sessions/session-06-menu.jpg)

#### Rename and Pin

| Action | Steps and result |
| ---- | ---- |
| **Rename** | Select **More actions → Rename**, enter a recognizable name, and select **Confirm**. For example, replace a long generated title with “New employee onboarding.” |
| **Pin** | Select **More actions → Pin** to move the conversation to the **Pinned** section of the sidebar. |
| **Unpin** | Select **Unpin** on a pinned conversation to return it to the regular task list with its messages intact. |

![Rename a conversation](../../assets/Core%20Features/User%20Guide/Sessions/session-07-rename.jpg)

#### Archive and Restore

Archive a conversation when you want to keep it but no longer need it in the active list.

1. Open **More actions** for the conversation and select **Archive**. The conversation leaves the current task list.
2. Open **Settings → Archived Tasks**. Use **Search conversations** to find a conversation by name.
3. Select **Restore conversation** on the right of the entry. Return to **Tasks** to reopen it, review earlier messages, and continue the conversation.

![Find and restore an archived conversation](../../assets/Core%20Features/User%20Guide/Sessions/session-08-archive.jpg)

The notification after archiving also offers **View** and **Undo**. Archiving **keeps the conversation available for recovery**.

#### Delete a Session

When you no longer need a conversation, select **More actions → Delete**. Review the prompt “Are you sure you want to permanently delete this task?” Select **Confirm** to delete the conversation or **Cancel** to keep it.

![Confirmation before permanently deleting a session](../../assets/Core%20Features/User%20Guide/Sessions/session-09-delete.jpg)

**Deletion is permanent.** The **Delete permanently** action in **Archived Tasks** is also irreversible. Archive a conversation if you might need it later. Save any replies and files you want to keep before deleting it.

## Notes

- The session list depends on your account and the selected Agent's access context. If a conversation is missing after you switch accounts or Agents, check the current selection first.
- Archiving or deleting a task may be unavailable while it is running or finishing. Follow the prompt and wait for it to finish.
- Experts, skills, and teams have their own pages and conversation modes. This guide covers basic sessions. The available features depend on the current Agent and the options shown in the console.
- Review Agent replies and generated files against your business requirements before using them.

## FAQ

| Question | What to do |
| ---- | ---- |
| **Why are no Agents available after I sign in?** | Ask your administrator to verify that your account is enabled and that cluster admission, Agent access, and runtime permissions cover you or your organization. |
| **Why is the send button disabled?** | Enter a message and check for pending or failed uploads. If the connection seems unstable, check **Service connection** under **Settings → General**. |
| **Why has the Agent not answered my follow-up yet?** | New messages wait in the queue while the current task runs. Check the queue. If it shows **Paused**, select **Resume**. |
| **Where is my earlier conversation?** | Check your account and selected Agent, then open **Settings → Archived Tasks**. Permanently deleted sessions cannot be restored from the archive. |
| **Why can't the Agent read a file that I uploaded?** | Verify that the file opens locally and ask about it in the same session where you uploaded it. Try uploading it again. If the problem persists, record the filename, time, and error message. Ask your administrator to check file storage and the Agent runtime environment. |
| **What if the conversation disconnects or stops updating?** | Check **Service connection** under **Settings → General**. When the connection recovers, reopen the same conversation and review the results. Check the task status before adding instructions or sending the request again to avoid repeating a business operation. |
