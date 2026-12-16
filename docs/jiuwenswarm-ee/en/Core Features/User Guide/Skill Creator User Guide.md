# Skill Creator User Guide

---

## Feature Overview

**Skill Creator** turns existing standard operating procedures (SOPs) into skills that AI can execute: describe the business scenario, the processing steps, and the expected output in a conversation, and the system writes the skill files, validates them, and packages the result automatically — no coding required.

The enterprise edition ships with two built-in Skill Creator capabilities. They are installed automatically in the background; no manual import is needed:

| Capability | Interface Name | Internal Skill Name | What It Generates |
| ---------- | -------------- | -------------------- | ----------------- |
| Skill generation | Skill Creator | `skill-creator` | Skill |
| Swarm Skill generation | Swarm Skill Creator | `swarmskill-creator` | Swarm Skill, or a SwarmFlow executable workflow |

**Key capabilities**:

| Capability | Description |
| ---------- | ----------- |
| Natural language generation | Describe the business scenario, processing steps, and output requirements in natural language; the skill package is produced automatically |
| Skill generation | For tasks a single Agent completes in fixed steps; the generated Skill is used in Agent mode |
| Swarm Skill generation | For tasks that require multi-role collaboration; generates a Swarm Skill with `roles/`, `workflow.md`, etc., used in Cluster mode |
| SwarmFlow generation | For fixed processes; generates an executable workflow (`scripts/workflow.py`) that the cluster executes reliably |
| Automatic validation and packaging | After generation, the validator runs automatically, the deliverable is packaged and delivered to the conversation as a file card, and it is installed by clicking **Save** |
| Skill upgrade | Supports converting (CONVERT) an existing Skill into a Swarm Skill, with an explanation of the differences |

**Key points**:

1. No coding is required: once the SOP is described clearly, file structure design, validation, and packaging are all handled automatically.
2. Generation and saving are two separate steps: when generation finishes, a skill file card appears in the conversation; the skill is installed only after you click **Save**.
3. Skills are used in Agent mode and Swarm Skills in Cluster mode; both are generated in an Agent mode session.

**Typical scenarios**:

- **Skills**: complaint triage and reply drafting, contract clause summarization, daily/weekly report generation, fixed-format data cleaning and export, Q&A or review checklists for a single domain;
- **Swarm Skills**: code review, security audits, and proposal critiques that need independent, mutually challenging roles; multi-angle research and vendor comparison that can be split into parallel subtasks; complaint handling (fact-checking → rule evaluation → reply drafting → compliance QC) and other serial specialist stages.

---

## Usage Guide

### Skill Creator

Scenario: turn a complaint-handling SOP into a Skill and use it in Agent mode

#### 1. Prepare the SOP input

The SOP does not have to be a formal document, but the clearer the following elements are, the closer the generated result will be to a usable state:

| Element | Question to answer | If missing |
| ------- | ------------------ | ---------- |
| **Goal** | What task does this skill accomplish for the user? | Degrades into a generic chat prompt |
| **Trigger** | What does the user say, or in which scenario, should it be used? | The skill is never triggered |
| **Input** | What will the user provide? Text, tables, screenshots, links, ticket numbers? | Execution repeatedly prompts the user for input |
| **Steps** | What is done in order? Which branches exist? | Key steps are missing |
| **Output** | What format is the final deliverable? A reply, a table, a file? | The output format is unstable |
| **Boundaries** | What must not be done? Amount, permission, and compliance red lines? | Risk of unauthorized or non-compliant suggestions |
| **Exception handling** | What if information is missing, rules conflict, or permissions are exceeded? | Execution stalls or information is fabricated |
| **Acceptance criteria** | What counts as done? Which fields are mandatory? | The generated result cannot be verified |

Tips for preparing the input:

- Write a 1–2 page process skeleton first: express each step as a verb-led short sentence, such as "check the order status", "determine whether it is under warranty", or "draft the reply".
- Do not paste a long SOP in its entirety: put the skeleton in the conversation and upload the original document as an attachment, so it is placed in `references/` and read on demand.
- Express decision rules as tables; they are executed more accurately than long prose.
- Provide one real sample (a desensitized input and the expected output) to stabilize generation quality.

#### 2. Entry point: "+ → Skill" in the conversation input area

The Skills page in the enterprise edition does not provide a Create button; skill generation always starts from the conversation input area:

1. Create a new session and confirm it is in **Agent** mode;
2. Click **+** on the left of the conversation input area;
3. Select **Skill**;
4. Search for **Skill Creator** in the skill list; its internal name is `skill-creator`;
5. Describe your requirement in the input area and send it.

![Skill generation entry via "+ → Skill" in the conversation input area](../../assets/Core%20Features/User%20Guide/Skill%20Creator%20User%20Guide/enterprise-skill-creator-entry.png)

> **Tip**
>
> - To generate a Swarm Skill or a SwarmFlow, search for **Swarm Skill Creator**, whose internal name is `swarmskill-creator`;
> - If you are not sure which one to use, decide whether the task needs multi-role collaboration: choose the Swarm Skill Creator when it does, and the Skill Creator when a single Agent can complete the task in fixed steps.

#### 3. Describe the requirement: prompt template

Replace the bracketed content with your actual SOP:

```text
Please help me create a single-agent skill. Suggested name: [short name, e.g. complaint-triage].

[Business scenario]
[One sentence describing the problem this skill solves]

[Trigger]
Use this skill when the user [describe the scenario / phrasing],
for example when the user says "[example phrasing]".

[Inputs]
- [Input 1, e.g. the original customer complaint]
- [Input 2, e.g. order number and order status]
- [Optional attachments, e.g. the after-sales policy table]

[Processing steps]
1. [Step 1]
2. [Step 2]
3. [Branch: if ... then ...; otherwise ...]
4. [Self-check before output: ...]

[Output requirements]
[Format. For example: first a reply that can be sent to the customer directly,
then a JSON with the fields type, priority, and suggested_action]

[Boundaries and exceptions]
- Do not promise [amount / turnaround / compensation] beyond [the limit];
- Do not fabricate order information; when information is missing, list the missing
  items explicitly and escalate to a human;
- Do not disclose other customers' information.

[Acceptance criteria]
- [All mandatory fields present]
- [The reply must include the turnaround time]
- [Banned words must not appear: ...]

Skip evaluation and the community skill search for now; produce a usable first version directly.
When generation finishes, show the skill file card in the chat so that I can save it.
```

> **Tip**: Skill generation may by default include a community skill search and an evaluation pass, which take considerable time. For the first generation, keep the template lines that skip the evaluation and the community skill search; add the evaluation or refine the trigger description after the flow has been verified.

#### 4. Generation workflow

1. **Intent confirmation**: `skill-creator` confirms the trigger, inputs, outputs, and whether test cases are needed;
2. **Structure design**: decides whether `scripts/`, `references/`, and `assets/` are needed;
3. **File writing**: generates at least `SKILL.md` and `skill_display.md`; complex skills also include scripts and reference material;
4. **Validation and packaging**: after validation passes, the skill is packaged as `.zip` / `.skill`;
5. **File card delivery**: the package is sent to the conversation as a file card and is **not installed automatically**.

![Skill file card with the Save button after generation](../../assets/Core%20Features/User%20Guide/Skill%20Creator%20User%20Guide/skill-package-card.png)

> **Tip**: `skill_display.md` carries the names and descriptions shown in the client. If it is missing, the skill list or detail page may display incorrectly. `skill-creator` fills it in automatically; if the package you receive lacks this file, ask for it to be added and the package rebuilt.

#### 5. Save and install

When generation finishes, click **Save** on the skill file card:

1. If a skill with the same name already exists, you are asked whether to overwrite it; confirm to install the new version;
2. After saving, find the skill under **Skills → My Skills**.

![Saved Skills, Swarm Skills, and SwarmFlow skills in My Skills](../../assets/Core%20Features/User%20Guide/Skill%20Creator%20User%20Guide/skills-saved-list.png)

Installation location (only needed for troubleshooting): `<data root>/profile/profile_<tenant>/agent/workspace/skills/<skill name>/`. The data root defaults to `~/.jiuwenswarm` and can be relocated with `JIUWENSWARM_DATA_DIR`. Daily use does not require this path; saving through the interface is enough.

#### 6. Use the Skill in Agent mode

1. Create a new session and confirm it is in **Agent** mode;
2. Click **+** on the left of the conversation input area and select **Skill**;
3. Choose the saved skill;
4. Type the specifics of the task and send it.

![Selecting a Skill in Agent mode](../../assets/Core%20Features/User%20Guide/Skill%20Creator%20User%20Guide/agent-mode-skill-picker.png)

Usage notes:

- A skill defines how the work is done; it is not an automatically running program: after selecting the skill, you still provide the input for the task, such as the complaint text, order details, or files to process;
- Even without explicitly selecting a skill, it may still be triggered automatically based on its description, but this is less stable than explicit selection; select the skill explicitly for important tasks;
- If a skill is consistently not triggered, its `description` is usually too narrow. Ask `skill-creator` to broaden the trigger description and cover the phrasings users actually use.

---

### Swarm Skill Creator

Scenario: turn an SOP that requires multi-role collaboration into a Swarm Skill and use it in Cluster mode

#### 1. Decide whether you need a Swarm Skill

A Swarm Skill is not a more advanced Skill. It consumes more tokens and time and is more prone to over-design. Use one when at least one of the following holds:

| Situation | Typical examples |
| --------- | ---------------- |
| **A single viewpoint has blind spots** | Code review, security audit, proposal critique: roles that must be independent and challenge each other |
| **The task can be split in parallel** | Multi-angle research, comparing several vendors: independent subtasks consolidated at the end |
| **Serial specialist gates** | Complaint handling: fact-checking → rule evaluation → reply drafting → compliance QC; merging the stages easily causes errors |

When you only want a single Agent to be more professional, use a Skill first. When `swarmskill-creator` judges that a team is not suitable, it suggests starting with a Skill — that is normal, recommended behavior.

#### 2. Two forms: Swarm Skill vs SwarmFlow

`swarmskill-creator` can produce two forms, which differ in who executes the flow. SwarmFlow is not a separate third capability; it is one output form of `swarmskill-creator`:

| | Swarm Skill (default) | SwarmFlow executable workflow |
| - | ---------------------------- | ------------------------------ |
| **Artifacts** | `SKILL.md`, `skill_display.md`, `roles/`, `workflow.md`, `bind.md`, `dependencies.yaml` | `SKILL.md`, `skill_display.md`, `scripts/workflow.py`; the script can also be added on top of the full Swarm Skill |
| **Fits** | Tasks that need live discussion, cross-examination, and free role negotiation | Fixed processes: the order, the parallelism, and the consolidation can all be specified in advance |
| **Execution** | The Leader organizes the roles ad hoc following `workflow.md` | The cluster executes the stages, parallelism, and consolidation reliably following `workflow.py` |
| **Typical scenarios** | Proposal reviews, roundtables, creative planning | Batch paper analysis, multi-dimensional research, report generation with fixed steps |

How to choose: use SwarmFlow when the process can be drawn as a flowchart in advance; use the Swarm Skill when role interactions must be decided on the spot. The two are not mutually exclusive — a complex task can generate both the full Swarm Skill and `workflow.py`.

State the target form explicitly in your request:

- Swarm Skill only: describe the roles and how they collaborate; no script is generated by default;
- SwarmFlow only: explicitly ask to "generate a SwarmFlow / `workflow.py` / an executable workflow"; when no role documents are needed, the minimal form (`SKILL.md` + `skill_display.md` + `scripts/workflow.py`) is generated;
- Both: ask for the "full Swarm Skill + SwarmFlow".

#### 3. Generate a Swarm Skill

In Agent mode, select `swarmskill-creator` (displayed as Swarm Skill Creator) and send the following template. It generates only the Swarm Skill by default, without `workflow.py`:

```text
Please help me create a Swarm Skill. Suggested name: [short name]-swarm.

[Problem to solve]
[One sentence describing what the team should accomplish]

[Why a single agent is not enough]
[Describe the specific failure mode of a single Agent. For example: when the same role
writes the reply and performs compliance QC, it tends to overlook its own mistakes]

[Suggested mode]
[Write "please decide" if unsure. You can also specify:
- A Adversarial / cross-checking
- B Parallel split
- C Specialist pipeline]

[Role suggestions]
- [Role 1]: responsible for ...; must not ...
- [Role 2]: responsible for ...; must not ...
- [Role 3]: responsible for ...; must not ...

[Workflow]
1. [Stage 1] → produces ... → quality gate: ...
2. [Stage 2] → produces ... → quality gate: ...
3. [Consolidation / output] → ...

[Constraints]
- At most [N] roles in parallel;
- Total time / token budget: [if any];
- If a role fails: [retry / downgrade / mark as missing in the report];
- If the input is very long: [for example, downgrade to a single-agent run beyond 2000 lines].

[Output requirements]
[Format of the final report / ticket / reply]

Generate the complete Swarm Skill (SKILL.md, skill_display.md, roles/,
workflow.md, bind.md, dependencies.yaml), run the validator, and give me a skill
package I can save. Skip the community skill search for now.
```

#### 4. Generate a SwarmFlow (executable workflow)

Also in Agent mode, select `swarmskill-creator` and describe the requirement as a fixed process. Use this template when you only need the executable script:

```text
Please help me create a SwarmFlow (executable workflow). Suggested name: [short name]-swarm.

[Task to accomplish]
[One sentence describing the problem this workflow solves]

[Fixed process]
1. [Stage 1]: run by [role / node], produces ...; parallel: [yes / no]
2. [Stage 2]: run by [role / node], produces ...; parallel: [yes / no]
3. [Consolidation]: [role / node] merges the results above and outputs ...

[Input and output]
Input: [what the user provides]
Final output: [format of the report / file / email / table]

[Parallelism and budget]
- At most [N] nodes in parallel;
- Token limit per run: [fill in if any, otherwise delete this line];
- If a node fails: [retry / skip / downgrade / abort, and how the failure is marked].

[Form requirements]
Generate only the minimal executable form: SKILL.md, skill_display.md, scripts/workflow.py,
without roles/, workflow.md, or bind.md.
Put the role prompts, the output formats, and the orchestration logic into workflow.py.
Run the validator and give me a skill package I can save.
Skip the community skill search for now.
```

If you need the "full Swarm Skill + executable script", replace the final lines of the template with:

```text
Generate the complete Swarm Skill (SKILL.md, skill_display.md, roles/,
workflow.md, bind.md, dependencies.yaml), and additionally generate scripts/workflow.py,
keeping the stages, the parallelism, and the consolidation points consistent with workflow.md.
Run the validator and give me a skill package I can save.
Skip the community skill search for now.
```

When generation finishes, the file card also contains `scripts/workflow.py`. After saving, select the skill in **Cluster** mode: during execution, the cluster advances the flow following the script instead of the Leader arranging it ad hoc.

#### 5. Generation workflow

1. **Form decision**: confirms whether the target is a Swarm Skill, a SwarmFlow, or both;
2. **Necessity check**: confirms whether the task truly needs multiple roles;
3. **Mode selection**: picks A (adversarial), B (parallel), C (serial pipeline), or a hybrid;
4. **Role design**: each role has a position, success criteria, prohibitions, an output template, and a complete persona that can be handed to teammates;
5. **Workflow design**: `workflow.md` contains a flowchart, step-by-step instructions, and a quality gate for every stage;
6. **Script generation**: when SwarmFlow is included, `scripts/workflow.py` is generated with stages, parallelism, and consolidation points consistent with `workflow.md`;
7. **Constraint design**: `bind.md` specifies the parallelism, budgets, failure handling, and downgrade strategies;
8. **Dependency declaration**: `dependencies.yaml` declares the skills and tools each role needs;
9. **Validation and packaging**: the Swarm Skill validator runs, then the package is delivered as a file card.

> **Tip**: why must a Swarm Skill be generated in Agent mode? `skill-creator` and `swarmskill-creator` are themselves Skills (type `skill`), while the skill list in Cluster mode shows only Swarm Skills (type `swarm_skill`) — so `swarmskill-creator` is not visible in Cluster mode. The correct order is: **generate in Agent mode → save → create a new task and switch it to Cluster mode to use it**. Once a session has messages (or is processing), its mode is locked and cannot be switched.

#### 6. Use the Swarm Skill in Cluster mode

1. Create a new session;
2. Switch the mode to **Cluster**;
3. Click **+** on the left of the conversation input area and select **Skill**;
4. Choose the saved Swarm Skill (SwarmFlow skills also appear in this list, which shows only Swarm Skills);
5. Type the task and send it.

Usage notes:

- **Cluster mode shows only Swarm Skills**: Skills do not appear in this list; this is normal mode-based filtering;
- SwarmFlow skills with `scripts/workflow.py` are selected here as well; the difference is that the stages, parallelism, and consolidation are executed by the script, not arranged ad hoc by the Leader;
- A Swarm Skill defines how the roles divide the work and collaborate; you still provide the material and the goal for the current task;
- A Swarm Skill usually takes longer and costs more than a Skill; it suits complex tasks, not simple questions.

#### 7. Swarm Skill usage notes

- A Swarm Skill cannot be selected in Agent mode: the skill list there shows only single-agent skills; neither Swarm Skills nor SwarmFlow skills appear;
- The SwarmFlow script and the Swarm Skill must describe the same flow: when both are generated, the stages, parallelism, and consolidation points must match;
- Collaboration that must be negotiated live should not be hard-coded into a script: when the flow cannot be fixed in advance, the Swarm Skill with the Leader organizing it ad hoc is the better fit;
- Do not edit files in the installation directory directly: to adjust, enter through **Edit** on the skill detail page, let `swarmskill-creator` modify and repackage a draft copy, then save to overwrite.

---

### Mode Selection Reference

| Dimension | Agent mode (Skill) | Cluster mode (Swarm Skill) | Cluster mode (SwarmFlow) |
| --------- | ------------------ | -------------------------- | ------------------------ |
| Executor | A single Agent | One Leader plus multiple roles | The cluster orchestrates stages, parallelism, and consolidation following `scripts/workflow.py` |
| Skill type | `skill` / `skillpack` / `multimodal_skill` | `swarm_skill` (organized ad hoc via `workflow.md`) | `swarm_skill` (with `scripts/workflow.py`; either the minimal form or added on top of the full Swarm Skill) |
| Suitable tasks | Clear steps, completable from a single viewpoint | Multiple viewpoints, live discussion, cross-examination, parallel splits, or serial quality gates | Fixed processes: the execution order, parallelism, and consolidation points can be specified in advance |
| Generation entry | **+ → Skill**, choose `skill-creator` | **+ → Skill**, choose `swarmskill-creator`, save, then switch to Cluster mode | **+ → Skill**, choose `swarmskill-creator`, explicitly request a SwarmFlow, save, then switch to Cluster mode |
| Selection entry | **+ → Skill** (Agent mode) | **+ → Skill** (Cluster mode) | **+ → Skill** (Cluster mode; the list shows only Swarm Skills) |
| Cost | Lower | Higher | Higher; executes reliably from a script with more predictable results |
| Typical examples | Complaint triage, contract summarization, report generation | Complaint-handling pipeline, multi-angle research, proposal review | Batch paper analysis, multi-dimensional research, report generation with fixed steps |

A practical strategy: validate the flow with a Skill first, then decide whether to upgrade to a Swarm Skill. To upgrade, ask `swarmskill-creator` to convert (CONVERT) the existing Skill; it explains the differences between the single-agent and team forms.

Swarm Skills come in two forms: use the plain Swarm Skill when the flow needs live negotiation; append `scripts/workflow.py` (SwarmFlow) when the process is fixed, and the cluster executes it reliably.

---

## Troubleshooting and Support

### FAQ

**Q1: `swarmskill-creator` cannot be found in Cluster mode?**

Both generation capabilities are themselves Skills, and the skill list in Cluster mode shows only Swarm Skills. Go back to Agent mode, generate the skill, save it, then switch to Cluster mode to use it.

![Selecting Swarm Skill Creator via "+ → Skill" in Agent mode](../../assets/Core%20Features/User%20Guide/Skill%20Creator%20User%20Guide/agent-mode-swarm-skill-creator.png)

**Q2: After saving, the current session cannot be switched to Cluster mode?**

The mode is locked once the session has messages or is processing, so it cannot be switched in the current session. Select **New Task** on the left to open a new session; only then can you switch to Cluster mode and select a Swarm Skill / SwarmFlow skill.

**Q3: Generation takes too long?**

By default, the community skill search or the evaluation may be running. Explicitly ask to skip both and produce a usable first version.

**Q4: After saving, the Swarm Skill does not appear in Agent mode (or the Skill does not appear in Cluster mode)?**

This is mode-based filtering: Swarm Skills appear only in Cluster mode, Skills only in Agent mode.

**Q5: I asked for a workflow but got only role documents?**

The requirement did not mention SwarmFlow / `workflow.py`. Explicitly ask to "generate a SwarmFlow with `scripts/workflow.py`".

**Q6: The SwarmFlow has only a script and no role files?**

That is the minimal executable form. Ask for the "full Swarm Skill + SwarmFlow" when role documents are needed.

**Q7: Saving asks about a name conflict or whether to overwrite?**

A skill with the same name already exists. Confirm the new version before overwriting; export and rename the old skill first if you need to keep it.

**Q8: The skill detail shows no name or description?**

The package is missing `skill_display.md`. Ask `skill-creator` to add `skill_display.md`, repackage, and save again.

**Q9: The skill is never triggered?**

Common causes: the `description` is too narrow, or the task is too simple. Ask `skill-creator` to broaden the trigger and cover the phrasings users actually use; simple one-step tasks may never trigger a skill.

**Q10: The Swarm Skill behaves inconsistently?**

Common causes: overlapping role boundaries or missing quality gates. Enter through **Edit** on the skill detail page, tighten the role boundaries, and add quality gates and failure handling.

![Edit entry in the skill card action menu](../../assets/Core%20Features/User%20Guide/Skill%20Creator%20User%20Guide/skill-card-edit-menu.png)

**Q11: My Skills did not refresh after saving?**

Usually page caching. Refresh the page or re-enter **My Skills**.

---

## Appendix

### Best Practices

1. **One skill solves one class of problems**: split tasks with different goals into separate skills; they are easier to maintain.
2. **Structure the SOP before generating**: with steps, decision tables, output templates, and boundaries in place, generation quality improves noticeably.
3. **Get a usable first version first**: do not request a full evaluation or the community search in the first iteration; validate the main flow first.
4. **Verify with real samples**: prepare at least three inputs — a normal case, a boundary case, and a missing-information case — and check the output against the acceptance criteria.
5. **Put rules and templates into `references/` / `assets/`**: avoid embedding long rule text in the body of `SKILL.md`.
6. **Make changes through Edit, not by editing the installation directory**: let `skill-creator` / `swarmskill-creator` modify, validate, and repackage a draft, then save to overwrite.
7. **Never put secrets, accounts, or intranet addresses in a skill**: skill packages may be exported and shared.
8. **Use Swarm Skills sparingly**: when a Skill is enough, do not build a team; the more roles, the more likely boundaries overlap — split into several serial Swarm Skills when necessary.
9. **Keep names stable**: the skill directory name matches the `name` field in `SKILL.md`; Swarm Skills conventionally end with `-swarm`.
10. **Verify after saving**: the package on the file card is a candidate artifact; it enters your skill library only after it is saved and installed.

### Glossary

| Term | Meaning |
| ---- | ------- |
| **Skill** | A capability package executed by a single Agent in fixed steps, used in Agent mode |
| **Swarm Skill** | A skill that packages a multi-role collaboration flow into a reusable specification; used in Cluster mode and scheduled by the cluster, not a free-form group chat |
| **SwarmFlow** | A background workflow mechanism within a team that supports starting, stopping, and resuming workflows; in skill generation, the executable workflow artifact with `scripts/workflow.py` |
| **`SKILL.md`** | The main skill file, containing the trigger, the steps, and the output requirements |
| **`skill_display.md`** | The names and descriptions shown in the client; if missing, the skill list or detail page may display incorrectly |
| **Skill file card** | The deliverable that appears in the conversation after generation; it is installed only after you click **Save** |
| **`roles/`** | The directory holding the role documents of a Swarm Skill |
| **`workflow.md`** | The process description of a Swarm Skill: the flowchart, the step-by-step instructions, and the quality gate for each stage |
| **`bind.md`** | The constraint file of a Swarm Skill: parallelism, budgets, failure handling, and downgrade strategies |
| **`dependencies.yaml`** | The dependency declaration of a Swarm Skill: the skills and tools each role needs |
| **`references/`** | The reference material directory in a skill package; long documents such as the original SOP are stored here for on-demand reading |
| **`assets/`** | The directory for static resources such as templates in a skill package |
