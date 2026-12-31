# Cluster Mode

## Overview

**Cluster mode** is JiuwenSwarm's multi-agent collaboration capability: describe your goal in natural language, and the Leader breaks down the work and assembles a multi-role Agent team. Members collaborate, review each other's results, and deliver results; you can follow execution in the web interface.

**HITT (Human In The Team)** is an extension of Cluster mode: declare a human seat in the team so a real person can work with AI members as a team member to complete the task (for example, human-vs-AI games, human oversight, or live reviews).

Typical scenarios:

- **Multi-stage collaboration on complex tasks**: in-depth research and generated reports, proposal consolidation, and document writing — tasks needing multiple roles such as "research → analysis → writing → review";
- **Cross-review of multiple proposals**: several experts research independently first (Round 1 isolated research), then challenge and debate each other's plans (Round 2 cross-examination and debate), after which the Leader consolidates and decides;
- **Human-AI games and reviews**: a human seat interacts with AI members in real time, such as a Gomoku match, a code review group, or a proposal review session.

## Workflow

1. Start a new task and switch the mode in the input area to **Cluster mode**.
2. Enter the complete requirements in one message; the Leader analyzes them, assembles the team, and assigns tasks.
3. Follow the Leader's output and member collaboration in the session; use the right-hand workspace panel for progress, the task board, members, assets, and artifacts.
4. Type without a prefix to follow up with the Leader; use `@` to message members or broadcast to the whole team.
5. When a real person is needed, declare a human seat in the team request; the creator acts as that seat with `$` in the session.
6. Open **Teams** in the left icon bar to view existing teams or delete unused teams and free team quota.

## User Console Operations

### Switch to Cluster Mode

Select the mode button in the conversation input area (it shows **Agent** by default) and choose **Cluster** in the menu:

![Mode switch menu](../../assets/Core%20Features/User%20Guide/Cluster%20Mode/mode-selection.png)

> **Tip**
>
> - In the enterprise edition, after you switch to Cluster mode, the input area of a new session shows **team quota usage** (for example "Teams 2/5"). When the quota is exceeded, you cannot create more teams.
> - Once a session has messages (or is processing), its mode is locked and cannot be switched. Use **New Task** to start a fresh session when you need another mode.

### Create the Team

Enter the complete requirements in the Cluster input box **in a single message**. A good request covers four elements: a clear goal, a defined scope, explicit constraints, and the member composition. For example:

```
Assemble a travel planning team. Goal: a 10-day Maldives family trip (2 adults + 1 child)
during the Spring Festival, with a total budget of 30,000 CNY. Please have three experts —
transportation, accommodation, and itinerary — research their parts separately, then
cross-review each other's plans, and finally consolidate everything into one actionable,
complete itinerary report.
```

After you send it, the Leader analyzes the request and assembles the team; its thinking and tool calls are visible while it plans:

![Team creation in progress](../../assets/Core%20Features/User%20Guide/Cluster%20Mode/team-creation-progress.png)

If the team quota is already reached, creation fails — delete unused teams first.

### Monitor Team Execution

After the team is created, the session becomes a team session. The creator's page shows the full execution flow: every Leader output (creation report, task assignments, interim decisions, and final deliverables) appears in the conversation stream, and an activity summary bar above the input box shows team status, the member count ("Members: N"), and the latest member activity. Select **Open group chat** to view the conversations between all members:

![Group chat view](../../assets/Core%20Features/User%20Guide/Cluster%20Mode/team-group-chat.png)

### Workspace Panel (Progress / Task Board / Team / Assets / Artifacts)

The right-hand panel of a team session shows, from top to bottom:

- **Progress**: completed task count and estimated execution progress percentage; the two use different calculation methods, see FAQ Q7;
- **Task board**: the task list created by the Leader. Select the expand control (showing the number of tasks) to view all tasks;
- **Team**: the member roster, `@member-name` plus the role (for example `@accommodation-expert`, the accommodation expert);
- **Assets / Artifacts**: uploaded or generated session assets and team deliverables, which can be previewed and downloaded.

The expanded task list and member roster:

![Task board and member roster](../../assets/Core%20Features/User%20Guide/Cluster%20Mode/team-task-board.png)

### Follow Up with the Leader

Type in the input box **without any prefix** to talk to the Leader as the creator; ask about progress, change direction, or add constraints at any time:

```
Current task progress
```

![Follow-up instruction to the Leader](../../assets/Core%20Features/User%20Guide/Cluster%20Mode/leader-conversation.png)

### Create a Team with a Human Seat (HITT)

Example scenario: HITT human-vs-AI Gomoku.

Start a new task, switch to Cluster mode, and **explicitly declare a human seat** in the team request:

```
Set up a Gomoku game team with the Leader as the host, including 1 human player seat.
Once the team is created, the Leader asks about the player's readiness and starts
the game once the player confirms they are ready. Use a Markdown table for the board,
representing a simplified 5x5 Gomoku board for demonstration.
```

The Leader provisions a dedicated member for the human seat (in this example `human-player`, displayed as "Human Player") and creates an AI opponent (`ai-opponent`, "AI Opponent"):

![Gomoku team created with a human seat](../../assets/Core%20Features/User%20Guide/Cluster%20Mode/human-player-team.png)

Changes in the right panel:

- The **Team** roster includes the human seat `@human-player Human Player` and other AI members;
- The **Task board** shows tasks assigned to the human seat (for example, confirming readiness and choosing a stone color) — **creating the seat does not complete them; a real person must provide input, and then the seat's Agent performs the corresponding actions**.

After the team is created, it appears on the Teams page and the number of teams in use increases.

### Act as a Human Seat: `$` Syntax

In the creator's session, plain input without a prefix goes to the Leader. **To have a human seat's Agent act, start the input with `$human-seat-ID`.** Typing `$` opens team member candidates from reachable members in the current roster, including AI members (the Leader is not in the roster); `$` only supports human seats, so pick a human seat. Picking a candidate turns it into a non-editable tag showing the member's display name; add your message and send. The content goes to that seat's Agent and is processed under that seat's identity. In this example, after the human player confirms readiness, the Leader starts the match:

```
$human-player Ready, I'll take black and go first.
```

Once the game starts, the human player makes a move:

```
$human-player C3
```

![Response to human-player input](../../assets/Core%20Features/User%20Guide/Cluster%20Mode/human-player-game-response.png)

The Leader validates the move, updates the board, and hands the turn to the AI opponent, which moves (for example White at (2,2)) and explains its reasoning. The team then waits for the next human move, continuing the human-vs-AI game loop.

Common `$` forms (`$seat-ID` at the start of the input, followed by a space):

| Syntax                           | Meaning                                                                              | Example                                 |
| -------------------------------- | ------------------------------------------------------------------------------------ | --------------------------------------- |
| `$seat-ID message`               | Hand content to that human seat's Agent to execute as that seat                      | `$human-player I'll play C3`            |
| `$seat-ID @target message`       | Send a private message to the target as that seat                                    | `$human-player @ai-opponent Your turn`  |
| `$seat-ID @all message`          | Broadcast to the whole team as that seat; `@*` is equivalent to `@all`               | `$human-player @all I resign`           |

Rules for `$`:

- **Human seats only**: after `$`, write the member ID of a declared human seat (for example `human-player`). With a human seat in the team, writing the Leader, an AI member, or a display name reports "Member not found, please check the name. Note: $ only addresses human members; to reach an AI member, use @member_name instead." With no human seat, it reports "Human members are not enabled for this team, so $ cannot address a member. To reach an AI member, use @member_name instead." Use `@member-ID` to reach AI members.
- **Use the member ID, not the display name**: a candidate tag shows the display name but sends the member ID; when typing by hand, write the member ID (for example `$human-player`). A display name (for example `$Human Player`) is not recognized as a human seat.
- **The creator can use a declared human seat directly**: in a Web creator session, use a declared human seat ID (for example `$human-player`) to drive that seat's Agent; the message is sent as that seat.
- **Put it at the start and add a space**: `$` works as a seat prefix only at the start of the input. After `$seat-ID`, a space is required before ordinary text; without one, the whole message goes to the Leader as plain text. If `@` immediately follows (for example `$human-player@ai-opponent message`), `$` still takes effect and `@` is parsed as a recipient; therefore always use `$seat-ID message` or `$seat-ID @target message`.
- **Broadcasts do not echo to that seat**: with `$seat-ID @all`, the seat itself does not receive the broadcast.

### Message Members or Broadcast: `@` Syntax

Use `@` to message a team member or broadcast to the whole team. **`@` must be at the start of the input**; when combined with `$`, put it after `$seat-ID`. Otherwise `@` is not parsed as a recipient and the whole message goes to the default recipient (the Leader for the creator, or the seat's Agent under `$`). Common forms in the creator's session:

| Syntax                                   | Meaning                                                        | Example                                        |
| ---------------------------------------- | -------------------------------------------------------------- | ---------------------------------------------- |
| `@member-ID message`                     | Send a private message to that member as the current identity  | `@ai-opponent Please share your next step`     |
| `@all message` / `@* message`            | Broadcast to the whole team; the two are equivalent            | `@all Please report your progress`             |
| `@member-1 @member-2 message`            | Send the same message to multiple members                      | `@ai-opponent @accommodation-expert Please review` |
| `@member-ID message-1 @member-ID message-2` | Send different messages to different members            | `@ai-opponent Your move @human-player Please confirm` |

> **Tip**: Typing `@` in the Web input box opens candidates from reachable team members and session assets (the Leader is not in the team roster); a member tag shows the display name but sends the member ID, while an asset references that file and does not send a private message.

Rules for `@`:

- **Use the member ID, not the display name**: after `@`, write a team member ID (for example `@ai-opponent` or `@human-player`), not the display name (for example "AI Opponent"); add a space before the content.
- **Only existing, reachable members take effect**: if the name is misspelled or the member does not exist, the `@` is not sent as a private message; it is folded back as ordinary text to the default recipient (the Leader in the creator view, or the seat's Agent in the `$seat` view), preserving the original text. Departed members do not appear in `@` candidates and their seats cannot be woken; do not manually `@` them.
- **`@` only sets the recipient, not the sender**: `@member-ID message` only decides who receives the message; the sender is still the current speaker (`user` in the creator view, or the seat in the `$seat` view). To speak as a human seat, use `$seat-ID @target message`.
- **Messaging a human seat does not drive it**: `@human-seat-ID` only sends the message to that member and does not perform actions under that seat's identity; to make its Agent execute, use `$seat-ID message`.
- **`@all` / `@*` broadcast**: a broadcast goes to the whole team; other `@member` targets in the same message are ignored. When you broadcast with `$seat-ID @all`, the seat itself does not receive the broadcast.
- **`@` asset references are not private messages**: using `@name` to reference a session asset (an uploaded file or generated content) only brings the asset into the current message; it does not message a team member. Assets are not in the member roster, so they are not member routing targets.
- **Combining with `$`**: `$seat-ID @target message` sends a private message as that seat; `$seat-ID @all message` broadcasts as that seat. The rules above apply.

### Team Management and Deletion

Select **Teams** in the left icon bar to open Team Management, where you can **view existing teams, refresh the list, and delete a team**; the top shows the current team count and quota.

Each team card shows its session, creation time, and number of linked sessions, with a **Delete team** button on the right. Selecting it opens a confirmation dialog (deletion removes the team runtime, linked sessions, and team directory — proceed with care):

![Delete team confirmation](../../assets/Core%20Features/User%20Guide/Cluster%20Mode/delete-team-confirmation.png)

## Notes

- Creating a team in Cluster mode consumes team quota. In the enterprise edition, both personal and organization quotas apply; exceeding either blocks creation. Delete unused teams on the **Teams** page or ask an administrator to adjust the organization quota.
- Team execution and quota are managed on the server; the web page is only a view and interaction window. Closing the browser does not stop a running team.
- Once a session has messages or is processing, its mode is locked; start a new task to switch modes.
- Deleting a team also removes the team runtime, linked sessions, and team directory; this cannot be undone, so confirm before deleting.
- A human seat is a member identity reserved for a real person and does not complete tasks automatically; drive the seat's Agent with `$` in the session.
- `$` and `@` only decide who sends a message and who receives it; they do not change team roles. AI members are scheduled by the Leader, and the creator drives human seats with `$` in the session. `$` only accepts declared human seats; `@` only changes the recipient, not the sender's identity.
- Team quota, maximum members per team, and similar policies are configured by administrators in the management console; UI text and limits depend on the actual environment.

## FAQ

**Q1: How do I choose between Agent and Cluster mode?**

Use Agent mode for simple Q&A and single-step tasks; use Cluster mode for multi-stage tasks needing different expertise, parallel work, or continuous iteration. Creating a team in Cluster mode consumes team quota.

**Q2: Why can't I switch modes?**

The mode is locked once the session has messages or is processing. Select **New Task** on the left to start a new session, then switch modes.

**Q3: How do I speak as a human seat on the Web?**

In the creator's session, type `$`, pick a human seat (or type `$seat-ID` by hand), enter content, and send; the message goes to that seat's Agent and is processed under that seat's identity. Candidates may include AI members, so write the member ID rather than the display name by hand; if the team has no declared human seat, the system reports that `$` cannot be used.

**Q4: Why doesn't the task assigned to the human member complete?**

Tasks assigned to a human seat wait for a real person's input; the seat's Agent then performs the corresponding actions. Creating the seat alone never completes the task.

**Q5: What do I do when the team quota is full?**

Delete unused teams on the **Teams** page (deletion also removes the team runtime, linked sessions, and team directory, and cannot be undone); create new teams after the quota is freed. Organization quotas are adjusted by administrators.

**Q6: Does the team keep running after I close the browser?**

Yes. Teams collaborate continuously on the server; reopen the session to see the latest progress. The web page is only a view and interaction window.

**Q7: What is the estimated execution progress on the task board?**

It is an estimated percentage combining ordinary tasks and workflow stages: the task count includes team tasks and workflow stages (not app tasks), and workflow progress is primarily by node count. The "N / M completed" indicator counts task entries. The two methods differ, so the displayed figures may differ.

**Q8: Can one account run multiple teams at the same time?**

Yes, within the personal quota. Each team has its own session and runtime; switching sessions only changes the display and does not stop background tasks.

**Q9: Why don't `$` or `@` work as expected?**

- `$` reports "member not found" or "human members are not enabled": confirm a human seat was declared at team creation and `$` is followed by its member ID (not a display name or AI member name). Use `@member-ID` for AI members; do not write `$AI-member-name`.
- `@` has a misspelled member ID or a nonexistent member: it is not sent as a private message and is folded back as ordinary text to the Leader (or the seat's Agent under `$seat`), preserving the original text. Check that you wrote the member ID, not the display name. Departed members are not in the candidates; do not manually `@` them.
- `$` or `@` is not at the start of the input, or a space is missing before ordinary text: it is not parsed as expected. Put the prefix at the start and add a space after the member ID; use `$seat-ID message` to drive a human seat.

## Glossary

| Term | Meaning |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------- |
| **Agent** | An AI program with perception, reasoning, and tool execution capabilities |
| **Leader** | The team's coordinator: understands the goal, assembles the team, assigns tasks, approves decisions, and consolidates results; display name is usually Jiuwen |
| **Teammate** | Team members who carry out tasks: claim tasks by specialty, work independently, and report results; members appear as `@member-name` (for example `@transport-expert`) |
| **Cluster mode** | The multi-agent team collaboration mode |
| **Agent mode** | The regular conversation mode in which a single Agent handles the task directly |
| **HITT (Human In The Team)** | Real people participate as Cluster team members and collaborate with AI members |
| **Seat** | The member identity assigned to a real person in HITT; each seat maps to an Agent — the person provides input, and the Agent acts |
| **Round** | A complete team collaboration cycle (task assignment → execution → reporting → consolidation), such as Round 1 isolated research and Round 2 cross-examination and debate |
| **Task board** | The right-panel task list: task names, status, completed counts, and estimated execution progress |
| **Team quota** | The maximum number of teams that can be created |
| **Expert / expert group** | A single expert (Agent Template) or expert group (Agent Group) available in the environment that can be added to a team |
| **SwarmFlow** | A background workflow mechanism within a team that supports starting, stopping, and resuming workflows |
| **Artifacts** | Team deliverables (reports, code, documents, and so on); shown in the right-hand **Artifacts** section after completion |
| **Assets** | Files uploaded or generated in the session; reference them with `@name` in the input box |
