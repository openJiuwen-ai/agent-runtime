# SwarmSkill vs SwarmFlow Selection Guide

## 0. Overview

- The path depends on judgment made on the spot and uncertainty is high → SwarmSkill: write the process as a manual, and the Leader orchestrates as it goes
- The process is predictable and batch concurrency must stay under control → SwarmFlow: write the process as code, and the engine executes it line by line

---

## 1. How the Two Paradigms Differ

| Dimension | SwarmSkill | SwarmFlow |
|---|---|---|
| **Artifact** | SKILL.md + workflow.md + bind.md + roles/*.md (natural-language contracts) | Python flow script + META phases declaration (four-operator DSL) |
| **Orchestrator** | Leader LLM: reads the manual → build_team → spawn_teammate → create_task to assign work → reviews conclusions | A deterministic engine: executes the flow code line by line; the LLM/humans are merely node operators |
| **Core primitives** | Roles + Tasks + ask_user (human review) + send_message | `agent()` (single task) / `agent_session()` (multi-turn session) / `human()` (single human review) / `human_session()` (multi-turn human review) + `phase()` / `log()` |
| **Branching / loops / parallelism** | The LLM decides on the fly, guided by the manual (soft convention) | Hard-coded: for / parallel / nested phase (fixed paths) |
| **Human-review guarantee** | A contract clause says "must ask_user" (the model complies, but it can in theory be bypassed) | The `human()` operator is the process structure itself — **no reply, no next step** |
| **Execution consistency** | The same input can take different paths (depends on how the model reads it) | Same code, same path; replayable and regression-comparable |
| **Observability** | Conversation message stream + role result files (JSON + evidence) | WorkflowRun state machine: phases / agents / progress events (AGENT_STARTED, human_prompt, human_replied); the frontend has flow-level monitoring |
| **Resource governance** | bind.md constraints (team_size, max_parallel — soft constraints) | Three-tier concurrency governor (L1 concurrent runs per Leader / L2 agents per run / L3 hard cap on total agents) + team-level token budget (swarmflow_budget) — **hard constraints** |
| **Enterprise control** | No dedicated policy layer | Cluster-level team_swarmflow_policy (allowed / default_enabled / caps per tier / budget; matched by user/group/bot; fail-closed) |
| **Cost of change** | Edit markdown, effective immediately | Edit code, which requires testing and regression; if you would rather not write it by hand, swarmskill-creator can generate the flow script from the swarm-skill markdown |
| **Default platform state** | Available by default | `enable_swarmflow` defaults to **false**; it must be turned on explicitly and pass enterprise policy |

---

## 2. Decision Flow

```
Q1 Can the process path be enumerated in advance? (every branch point can be listed)
  ├─ No (needs judgment on the spot) ──────────────────→ SwarmSkill
  └─ Yes → Q2

Q2 Must every run follow exactly the same path (compliance audit / regression comparison / replay)?
  ├─ No (model flexibility is fine) ───────────────────→ SwarmSkill
  └─ Yes → Q3

Q3 Must human confirmation be structurally impossible to bypass?
  ├─ Just an agreement to ask (courtesy confirmation) ──→ SwarmSkill (ask_user is enough)
  └─ Must be mandatory in code (hard regulatory gate) ──→ SwarmFlow (human operator) → Q4

Q4 Do you need precise concurrency / budget control (batching, rate limiting, cost caps)?
  ├─ No (one item at a time) ──────────────────────────→ Either works; lean SwarmSkill
  └─ Yes → SwarmFlow (governor + budget)

Q5 How often does the process change, and who maintains it?
  ├─ Often / maintained by business staff ──────────────→ SwarmSkill
  └─ Stable / maintained by engineers ──────────────────→ SwarmFlow
```

**In short:**
```
(1) The path is fixed
(2) Human review must be passed
(3) Concurrency must be controlled
If any one of these three is a hard requirement, use SwarmFlow;
if none of them is, SwarmSkill is enough.
```
---

## 3. Scenario Quick Reference

### Typical scenarios for SwarmFlow

| Scenario | Why |
|---|---|
| **Batch pipelines**: N emails / N tickets per run / scheduled inspections | for loops + parallel + governor rate limiting; a skill cannot achieve controlled concurrency |
| **Strongly regulated processes**: approval chains, financial account opening, regulatory reporting | Deterministic and replayable; the human operator makes review impossible to bypass; every step is recorded in a WorkflowRun |
| **Cost-sensitive batch jobs** | swarmflow_budget caps tokens; agents_per_run controls per-run resources |
| **Nodes that need multi-turn follow-up** | agent_session (a stateful agent node, multi-turn interaction) |
| **Visual flow monitoring** | WorkflowRun state machine + phase rendering; ops can see the status of every node |
| **Nested flows / sub-flow orchestration** | Comes naturally with code (nested_phase / parent_phase) |

### Typical scenarios for SwarmSkill

| Scenario | Why |
|---|---|
| **One-item deep processing**: one item at a time, no batch to parallelize | max_parallel=1, so flow's concurrency governance buys nothing; the precondition is that the path itself cannot be written out |
| **Exploratory / semi-structured tasks** | Judge as you go (fuzzy classification boundaries, on-the-spot lookups when a match fails) — no definitive if can be written |
| **Long-tail branches** | Branches cannot be enumerated; the manual only states principles, and the LLM improvises |
| **The process is still evolving** | Edit md, effective immediately, cheap to try; with flow, every change is code rework |


## 4. Examples

### Example 1 (right for SwarmSkill): tracking down an intermittent API timeout

Why **swarmskill**: what to check next depends on what the previous step turned up. If the metrics show nothing abnormal, check the logs; if the logs are clean too, diff the change history

— branches in this kind of scenario cannot be enumerated; the LLM has to judge as it goes.

Skill skeleton (excerpt):

```markdown
# SKILL.md (excerpt)
---
name: incident-hunter
kind: swarm-skill
roles:
  - id: metric-probe        # metrics: narrow down the timeout window
  - id: log-detective       # logs: find anomalies and context inside the window
  - id: code-archaeologist  # code: diff what was merged during that period
---

# workflow.md (excerpt — state principles, not fixed steps)
- Drill down the three lines "metrics → logs → changes"; the Leader decides the order on the spot
- Every hypothesis needs evidence; when the evidence runs out, change direction — no guessing
- Once the root cause is found or all three lines are exhausted, wrap up with a conclusion report and finish after ask_user confirmation

# bind.md (excerpt)
max_parallel_teammates: 2     # at most two lines dug at once
total_wall_clock_budget: 30 min
```

### Example 2 (right for SwarmFlow): monthly business reports for 30 branches

Why **swarmflow**: every branch does exactly the same thing, it runs once a month on a fixed schedule, it needs an audit trail and cost control, and when a report is wrong you must be able to pinpoint which step.

Flow skeleton (excerpt):

```python
# scripts/workflow.py (excerpt, simplified)
from swarmflow import agent, human, log, map_parallel, phase

MAX_SHOPS = 30

async def run(args):
    shops = args["shops"][:MAX_SHOPS]                  # hard cap; anything over is logged
    phase("draft")
    reports = await map_parallel(shops, make_monthly_report)   # 30 branches in parallel: pull data, compute metrics, write
    phase("review")
    ok = await human("30 reports are ready; spot-check and approve to send")   # nothing goes out until a human says yes
    if ok is None or not ok.get("approved"):
        return {"status": "cancelled"}
    phase("send")
    return {"status": "complete", "count": len(reports)}
```

Uniform definitions, replayable, every report on the record, tokens capped by budget. If the reporting rules change, edit the code and run a regression — in return, every future run produces the same result.

---

## 5. Hybrid Mode

SwarmFlow sets the skeleton on the outside; inner nodes call SwarmSkill:

```
flow(phase("batch intake")):
    for mailbox in mailboxes:               # determinism: iterate
        agent(skill="arp-agent1", case=…)   # judgment: handled inside the roles
    human("summary confirmation", options=…)  # structure: the final gate
```

- The flow handles: phase division, parallelism, human gates, budget caps
- The skill handles: multi-step judgment within one item, role collaboration, evidence chains

Recommended route:
1. First get the business working with SwarmSkill, and settle the role contracts along the way
2. Once the process is stable, move the skeleton (phases, parallelism, human gates, budget) into SwarmFlow
3. Role and step contracts need no rewrite — the skill files serve directly as node instructions

---

## Appendix: One-Page Cheat Sheet

```
┌──────────────────────────────────────────────────────────────────────┐
│ Judgment-heavy, changing process, one item at a time → SwarmSkill    │
│ Determinism-heavy, batch parallelism, hard compliance gates → SwarmFlow │
│ Large systems → outer Flow skeleton + inner Skill nodes              │
│ Not sure → run it as a Skill first, move to Flow once it is stable   │
└──────────────────────────────────────────────────────────────────────┘
```
