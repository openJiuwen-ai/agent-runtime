# Team and Cluster Mode

---

## Feature Overview

**Cluster mode** is JiuwenSwarm's multi-agent collaboration capability: describe your goal in natural language, and the Leader breaks the work down and assembles a multi-role Agent team. Members collaborate, review each other's results, and produce deliverables throughout the task. You can follow their execution in the web interface.

**HITT (Human In The Team)** is an extension of Cluster mode: declare a human seat in the team so that a real person joins as a team member and works with the AI members to complete the task (for example, human-vs-AI games, human oversight, or live reviews).

**Key capabilities**:

| Capability | Description |
| ---------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| Mode switching | One-click switch between **Agent** and **Cluster** in the conversation input area. Cluster mode targets deep reasoning, complex requirements, and long-running tasks |
| Team creation in natural language | No template configuration is needed: describe the goal and the members you expect, and the Leader assembles the team and assigns tasks automatically |
| Execution visibility | The creator's page shows all member conversations, the Leader's output, and the Leader's reasoning and tool calls |
| Task board and progress | Task completion counts, estimated execution progress, and the task list update in real time |
| Team member panel | Member roster (`@member-name` plus role) and execution status |
| Assets / artifacts | Session assets and team deliverables can be previewed and downloaded |
| Group chat view | Member-to-member messages are collapsed into a summary; **Open group chat** shows the full conversation between all members |
| Add experts to the team | While a team is running, you can ask the Leader to add experts or expert groups available in the current environment |
| Team management panel | List of existing teams, team quotas (personal / organization), refresh, and team deletion with confirmation |
| HITT human seats | Declare human seats in natural language; the seat is provisioned and managed, and tasks can be assigned to the human member |
| `$` seat syntax | Direct a seat's Agent with `$member-name`. Typing `$` in the creator's input box opens a list of available members automatically |
| `@` member mentions | Type `@` to mention members, send private messages, and broadcast to the whole team |

**Typical scenarios**:

- **Multi-stage collaboration on complex tasks**: in-depth research with a generated report, proposal consolidation, and document writing — anything that needs multiple roles such as "research → analysis → writing → review" working together;
- **Cross-review of multiple proposals**: have several experts research independently first (Round 1 isolated research), then challenge and debate each other's plans (Round 2 cross-examination and debate), after which the Leader consolidates the findings and makes the final decision;
- **Human-AI games and reviews**: a human seat interacts with AI members in real time, such as a Gomoku match, a code review group, or a proposal review session.

---

## Usage Guide

### Basic Usage

Scenario: Multi-expert travel planning in Cluster mode

#### 1. Enter Cluster mode

Select the mode button in the conversation input area (it shows **Agent** by default) and choose **Cluster** in the menu:

![Mode switch menu](../../assets/Core%20Features/User%20Guide/Team%20and%20Cluster%20Mode/mode-selection.png)

> **Tip**
>
> - In the enterprise edition, after you switch to Cluster mode, the input area shows the team quota usage (for example "Teams 2/5"). When the quota is exhausted, you cannot create more teams.
> - Once a session has messages (or is processing), its mode is locked and cannot be switched. Use **New Task** to start a fresh session when you need another mode.

#### 2. Create the team

Enter the complete requirements in the Cluster input box **in a single message**. A good request covers four elements: a clear goal, a defined scope, explicit constraints, and the member composition. For example:

```
Assemble a travel planning team. Goal: a 10-day Maldives family trip (2 adults + 1 child)
during the Spring Festival, with a total budget of 30,000 CNY. Please have three experts —
transportation, accommodation, and itinerary — research their parts separately, then
cross-review each other's plans, and finally consolidate everything into one actionable,
complete itinerary report.
```

After you send it, the Leader starts analyzing the request and assembling the team. While the Leader plans, you can watch its thinking and tool calls:

![Team creation in progress](../../assets/Core%20Features/User%20Guide/Team%20and%20Cluster%20Mode/team-creation-progress.png)

If the team quota has already been reached, creation fails — delete the teams you no longer use first.

#### 3. Monitor team execution

After the team is created, the session becomes a team session. The creator's page shows the complete execution flow: every Leader output (the creation report, task assignments, interim decisions, and the final deliverables) appears in the conversation stream, and an activity summary bar above the input box shows the team status, the member count ("Members: N"), and the latest member activity. Select **Open group chat** to view the conversations between all members:

![Group chat view](../../assets/Core%20Features/User%20Guide/Team%20and%20Cluster%20Mode/team-group-chat.png)

#### 4. Workspace panel (Progress / Task board / Team / Assets / Artifacts)

The panel on the right side of a team session shows, from top to bottom:

- **Progress**: the number of completed tasks and an estimated execution progress percentage. The two figures use different calculation methods; see FAQ Q7;
- **Task board**: the task list created by the Leader. Select the expand control (showing the number of tasks) to view all tasks;
- **Team**: the member roster, `@member-name` plus the role (for example `@accommodation-expert`, the accommodation expert);
- **Assets / Artifacts**: uploaded or generated session assets and the team's deliverables, which can be previewed and downloaded.

The expanded task list and member roster:

![Task board and member roster](../../assets/Core%20Features/User%20Guide/Team%20and%20Cluster%20Mode/team-task-board.png)

#### 5. Follow up with the Leader

When no member identity is specified or bound, anything you type in the input box **without any prefix** goes to the Leader as the creator. You can ask about progress, change direction, or add constraints at any time:

```
Current task progress
```

![Follow-up instruction to the Leader](../../assets/Core%20Features/User%20Guide/Team%20and%20Cluster%20Mode/leader-conversation.png)

#### 6. Team management and deletion

Select **Teams** in the left icon bar to open the Team Management page. You can **view existing teams, refresh the list, and delete a team**. The top of the panel shows the current team count and quota.

Each team card shows the session it belongs to, when it was created, and the number of linked sessions, with a **Delete team** button on the right. Selecting **Delete team** opens a confirmation dialog. Deletion removes the team runtime, linked sessions, and team directory, and cannot be undone — proceed with care:

![Delete team confirmation](../../assets/Core%20Features/User%20Guide/Team%20and%20Cluster%20Mode/delete-team-confirmation.png)

---

### Advanced Usage

Scenario: HITT human-vs-AI Gomoku

#### 1. Create a team with a human seat

Start a new task, switch to Cluster mode, and **explicitly declare a human seat** in the team request:

```
Set up a Gomoku game team with the Leader as the host, including 1 human player seat.
After the human player joins, the Leader asks about the player's readiness and starts
the game once the player confirms they are ready. Use a Markdown table for the board,
representing a simplified 5x5 Gomoku board for demonstration.
```

The Leader provisions a dedicated member for the human seat (in this example the seat member is `human-player`, displayed as "Human Player") and also creates an AI opponent (`ai-opponent`, "AI Opponent"):

![Gomoku team created with a human seat](../../assets/Core%20Features/User%20Guide/Team%20and%20Cluster%20Mode/human-player-team.png)

What changes in the right panel:

- The **Team** roster now includes the human seat member `@human-player Human Player` alongside the AI members;
- The **Task board** shows tasks assigned to the human seat (for example, confirming readiness and choosing a stone color) — merely creating the seat does not complete it. A real person must provide the input, and then the seat's Agent performs the corresponding actions.

After the team is created, it appears on the Teams page and the number of teams in use increases.

#### 2. Select a human seat with `$` syntax

In the creator's session, when no member identity is specified or bound, plain input goes to the Leader. **To explicitly act as a human seat, prefix the content with `$member-name`.** Typing `$` in the input box opens a list of available team members. After you pick a candidate, the member name becomes a non-editable tag; type the rest of the message and send it. The system hands the input to the selected seat's Agent, which performs the actions under that seat's identity. In this example, after the human player confirms readiness, the Leader starts the match:

```
$human-player Ready, I'll take black and go first.
```

Once the game starts, the human player makes a move:

```
$human-player C3
```

![Response to human-player input](../../assets/Core%20Features/User%20Guide/Team%20and%20Cluster%20Mode/human-player-game-response.png)

The Leader validates the move, updates the board, and hands the turn to the AI opponent, which plays its own move (for example White at (2,2)) and explains its reasoning. The team then waits for the human player's next move, continuing the human-vs-AI game loop.

The `$` syntax has three forms (there must be a space after `$member-name`):

| Syntax | Meaning | Example |
| ----------------------- | ------------------------------------------------- | ------------------------------------ |
| `$member-name message` | Hand the content to that seat's Agent | `$human-player I'll play C3` |
| `$member-name @target message` | Send a private message to another member as that seat | `$human-player @ai-opponent Your turn` |
| `$member-name @all message` | Broadcast to the whole team as that seat | `$human-player @all I resign` |

> **Tip**: Typing `$member-name` by hand (without the candidate tag) and picking the member from the candidate list mean the same thing. Do not use `$` with another person's seat to impersonate other members.

---

### Configuration Reference

#### Platform-side quota policies (configured during deployment or by administrators, visible in the interface)

| Setting | Description |
| ----------------------- | ------------------------------------------------------------------------------------------------------------------------ |
| Personal team limit | The Teams page and the new-task input area show "N used / M limit"; when the limit is unlimited (2147483647), they show "N used / unlimited". If the limit is exceeded, team creation fails with the message "Create failed. A user can have at most M teams" |
| Organization team limit | The same places show "Org N used / M limit"; when the limit is unlimited (2147483647), they show "Org N used / unlimited". If the limit is exceeded, team creation fails with the message "Create failed. An organization can have at most M teams" |
| Members per team | Requests that declare more members than the configured limit are rejected; unlimited never blocks |

---

## Troubleshooting and Support

### FAQ

**Q1: How do I choose between Agent and Cluster mode?**

Use Agent mode for simple Q&A and single-step tasks. Use Cluster mode when a task involves multiple stages, needs different areas of expertise, can proceed in parallel, or requires continuous iteration. Building a team in Cluster mode consumes the team quota.

**Q2: Why can't I switch modes?**

The mode is locked once the session has messages or is processing. Select **New Task** on the left to start a new session, then switch modes.

**Q3: How do I speak as a human seat on the Web?**

In the creator's session described in this guide, type `$`, pick the human seat from the candidates, type the content, and send it. This explicitly specifies the member identity used for that message.

**Q4: Why doesn't the task assigned to the human member complete?**

Tasks the Leader assigns to a human seat wait for a real person's input; the seat's Agent then performs the corresponding actions. Creating the seat alone never completes the task.

**Q5: What do I do when the team quota is full?**

Delete the teams you no longer use on the **Teams** page. Deletion also removes the team runtime, the linked sessions, and the team directory, and cannot be undone. Create new teams after the quota is freed. Organization quotas are adjusted by administrators.

**Q6: Does the team keep running after I close the browser?**

Yes. Teams collaborate on the server continuously. Reopen the session to see the latest progress; the web page is only a window for observing and interacting.

**Q7: What is the estimated execution progress on the task board?**

It is an estimated percentage that combines ordinary tasks and workflow stages: the task count includes team tasks and workflow stages (excluding app tasks), and workflow progress is calculated primarily by node count. The “N / M completed” indicator counts task entries. The two figures use different calculation methods, so they may differ.

**Q8: Can one account run multiple teams at the same time?**

Yes, within the personal quota. Each team has its own session and runtime. Switching sessions only changes what the interface displays and does not stop background tasks.

---

## Appendix

### Glossary

| Term | Meaning |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------- |
| **Agent** | An AI program with perception, reasoning, and tool execution capabilities |
| **Leader** | The team's coordinator: understands the goal, assembles the team, assigns tasks, approves decisions, and consolidates results. Its display name is usually Jiuwen |
| **Teammate** | Team members who carry out tasks: they claim tasks by specialty, work independently, and report results. Members appear as `@member-name` (for example `@transport-expert`) |
| **Cluster mode** | The multi-agent team collaboration mode |
| **Agent mode** | The regular conversation mode in which a single Agent handles the task directly |
| **HITT (Human In The Team)** | Real people participate as members of a Cluster team and collaborate with AI members |
| **Seat** | The member identity assigned to a real person in HITT. Each seat maps to an Agent — the person provides the input, and the Agent performs the actions |
| **Round** | A complete cycle of team collaboration (task assignment → execution → reporting → consolidation), such as Round 1 isolated research and Round 2 cross-examination and debate |
| **Task board** | The task list in the right panel: task names, completion status, completed counts, and estimated execution progress |
| **Team quota** | The maximum number of teams that can be created |
| **Expert / expert group** | A single expert (Agent Template) or a group of experts (Agent Group) available in the current environment that can be pulled into a team |
| **SwarmFlow** | A background workflow mechanism within a team that supports starting, stopping, and resuming workflows |
| **Artifacts** | Team deliverables (reports, code, documents, and so on). After completion they appear in the **Artifacts** section on the right |
| **Assets** | Files uploaded or generated in the session. Reference them in the input box with `@name` |
