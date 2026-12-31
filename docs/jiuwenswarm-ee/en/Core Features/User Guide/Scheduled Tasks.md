# Scheduled Tasks

## Overview

**Scheduled Tasks** automatically trigger an Agent on a plan to run work you describe in natural language, and deliver the result to the web channel. They fit recurring scenarios such as daily or weekly reports, timed reminders, and periodic summaries.

## User Console Operations

### Open Scheduled Tasks

After you sign in, select **User** in the lower-left corner and confirm that an available Agent is selected under **Agent name**. Scheduled tasks are bound to the current user, organization, and selected Agent; switching any of these can change the task list you see.

In the left navigation, select **Tasks**, open the **Work** sidebar, then select **Scheduled Tasks** to open the management page.

![Open Scheduled Tasks from the Tasks sidebar](../../assets/Core%20Features/User%20Guide/Scheduled%20Tasks/cron-00-entry.png)

### View the Task List

The Scheduled Tasks page has two tabs:

- **Tasks**: Automation tasks you have created.
- **Templates**: Preset templates that fill in a name, description, and recommended schedule so you can create a task quickly.

Above the task list, you can filter by **Status** or search by keyword. The summary area shows the total number of tasks, plus how many are running, paused, or expired.

Main columns:

| Column | Description |
| --- | --- |
| **Name** | Display name of the task. |
| **Project** | Owning project; shows `-` when none is set. |
| **Scheduled** | A readable summary of the plan (for example, `Daily at 00:00`). |
| **Status** | Running (enabled and will fire on schedule), paused, expired, and similar states. |
| **Timezone** | Time zone used to interpret the schedule; commonly `Asia/Shanghai`. |
| **Channel** | Delivery channel for results; user-console creates usually use `Web (web)`. |
| **Actions** | Run now, Edit, Stop / Start, and **More** for run history, upcoming runs, delete, and related actions. |

![Scheduled Tasks list](../../assets/Core%20Features/User%20Guide/Scheduled%20Tasks/cron-01-overview.png)

In the Tasks sidebar, entries with a calendar icon usually correspond to sessions created by a scheduled-task run. Open one to review that run’s conversation.

### Create a Scheduled Task

Select **Create** in the upper-right corner. You can choose either of the following:

- **Create manually**: Open the create drawer and fill in the name, description, and schedule yourself.
- **Create via chat**: Return to the conversation and let the Agent guide you through the requirement and timing (the current Agent must have scheduled-task tool permissions so chat can create, delete, update, and query scheduled tasks).

![Create menu](../../assets/Core%20Features/User%20Guide/Scheduled%20Tasks/cron-02-create-menu.png)

#### Create Manually

After you choose **Create manually**, fill in the right-hand drawer:

| Field | Description |
| --- | --- |
| **Task name** | Required, up to 64 characters. |
| **Channel** | Where results are delivered. Options include Web, Feishu, DingTalk, and WhatsApp. The user-console default is `Web (web)`. |
| **Timezone** | Time zone for the schedule; default `Asia/Shanghai`. |
| **Description** | Required, up to 500 characters. Describe clearly what the Agent should do when the task fires. |
| **Model** | Optional. If no model is selected, the task uses the default model shown on the page when it fires. |
| **Schedule** | Required. Supports **Recurring**, **Interval**, **Once**, and **Cron expression**. |
| **Wake early** | How many minutes before the planned time to start preparation; `0` means run at the planned time. |
| **Timeout (seconds)** | Timeout for a single run. Range is 60 to 259200 seconds. Leave empty to use the default of 3600 seconds. |
| **Enabled** | When on, the task fires on schedule; when off, it does not run automatically. |

Schedule modes:

- **Recurring**: Daily / weekly / monthly / yearly, then pick the time or weekday.
- **Interval**: Every N hours or N minutes, optionally limited by weekday. Hours must be at least 1; minutes must be at least 5.
- **Once**: A specific date and time, run once.
- **Cron expression**: Enter a 7-field expression (second minute hour day month weekday year), for example `0 0 9 * * ? *` for 09:00 every day.

If required fields are missing, the footer lists what is still needed and **Confirm** stays unavailable. When everything looks correct, select **Confirm** to save.

![Create a scheduled task manually](../../assets/Core%20Features/User%20Guide/Scheduled%20Tasks/cron-03-create-drawer.png)

You can also switch the drawer to **Create from template** in the upper-right corner.

#### Create from a Template

Open the **Templates** tab, or choose **Create from template** in the create drawer. Common templates include:

- **Daily industry news**
- **Market sentiment tracking**
- **Weekly work report**

Selecting a template fills in a recommended name, description, and schedule. Edit the description for your industry, competitors, or reporting needs, then save so the task appears in the list.

![Task templates](../../assets/Core%20Features/User%20Guide/Scheduled%20Tasks/cron-05-templates.png)

#### Create via Chat

In the **Create** menu, choose **Create via chat** and follow the page prompt into a conversation. Describe what to do and when in natural language, for example:

```
Create a scheduled task for me: every weekday at 9 AM, summarize yesterday’s to-dos from our chats.
```

The Agent parses the timing and task content and creates the job. After it succeeds, check the plan and enable/disable state on the Scheduled Tasks list.

### Run Now

When you need to verify the task immediately instead of waiting for the plan (for example, to confirm tool calls succeed):

1. Select **Run now** on the corresponding row in the task list.
2. Confirm the task name in the dialog, then select **Confirm**.
3. After a successful trigger, the matching run session usually opens or refreshes; you can also open it from the Tasks sidebar or **More → Run history**.

![Run now confirmation](../../assets/Core%20Features/User%20Guide/Scheduled%20Tasks/cron-08-run-now-confirm.png)

Run now does not change the existing plan; enabled tasks still fire according to **Scheduled**. Expired tasks cannot be run now.

### Stop, Start, Edit, and Delete

| Action | Description |
| --- | --- |
| **Stop / Start** | **Stop** prevents schedule triggers; **Start** resumes automatic runs. |
| **Edit** | Change name, description, schedule, channel, model, and similar fields; ownership cannot be changed. |
| **More → Run history** | View sessions from past triggers and open a specific result. |
| **More → Upcoming runs** | Preview the next several trigger times to verify the time zone and Cron expression. |
| **More → Delete** | Delete the task and clean up the run sessions it created. |

## FAQ

| Question | What to do |
| --- | --- |
| **Run failed** | In Enterprise Edition, also confirm the current account and Agent authorization are valid. You can **Run now** first to verify the path. |
| **Tool permission / approval failed** | By default, scheduled tasks can only call tools the administrator set to **Allow**. Calls to **Deny** or **Ask / Approve** tools fail immediately. With A4P enabled, you can pre-authorize the scheduled task in a session so later runs skip interactive approval (only for **Ask / Approve** tools; **Deny** tools still fail). A4P authorization lasts 2 hours for ordinary sessions and 30 days for scheduled tasks. After authorizing, **Run now** to verify the path. |
| **Create failed or quota exceeded** | You may have hit the per-user task limit configured by the administrator. Pause or delete unused tasks, or ask the administrator to adjust the policy. |
| **Did not run at the planned time** | Confirm the task status is **Running**, the time zone is correct, and the plan has not expired. |
