---
id: B_20261227_1800_dsh-acp-live-stream
title: DSH ACP cancellation and live output
type: B
author: sandrew0916
author_email: liuyongli4@huawei.com
modules: [multi_harness]
files:
  - service/openjiuwen_runtime/multi_harness/providers/dsh
  - service/openjiuwen_runtime/multi_harness/app/chat_service.py
  - docker/jiuwenswarm-ee/Dockerfile.multi-harness
designs: []
design_note: User approved direct implementation and testing of the provider-private bridge.
---

# DSH cancellation and live output

## Cause and implementation

The previous SDK cancellation path closed the runtime; committed ACP messages
alone did not provide generation-time output. The adapter now maintains a single
ACP process and session, cancels via session/cancel, and closes stdin only during
shutdown. Simulated steer cancels the current turn and lets ChatService execute
the queued input. Tenant-local .dsh-home is retained across session closure.

A private Cordis plugin subscribes to agent/assistant-stream and sends JSON-RPC
notifications on the same stdout as ACP. Reasoning and text deltas are projected
immediately. Later committed ACP blocks consume matching prefixes to avoid
duplicate output. Conflicting text or failed attempts with visible prefixes fail
the turn rather than concatenate a retry. Projection errors cancel active work.
Each turn owns a fresh projection; other sessions and cancelled-turn output are
ignored. Old SSE cleanup checks turn identity before interrupting a newer turn.

The bundled runtime is pinned to 0.3.0rc2. The shared Dockerfile selects runtime
installation using HARNESS_PROVIDER: DSH skips Node/npm and installs the dsh
extra; Claude Code and Codex retain npm CLI installation. User, directories,
application dependencies and startup configuration remain shared. The private
CJS plugin is included as package data. The separate DSH Dockerfile is removed.

Build consolidation checks: all three provider argument selections and DSH's
rejection of npm offline packages passed. A fresh full image build was not run:
the build host had only 379 MB free. Existing deployed-image evidence below
predates this build-only consolidation; it is not evidence of a clean build.
Legacy mapping.py remains available but is not used by the ACP harness.

## Evidence

- Submission worktree: 56 tests passed across DSH HOME, ACP boundaries, live
  projection, server and turn runtime suites.
- Isolated real-model tests: abort, simulated steer, follow-up with same PID and
  session, persisted resume; SSE immediate follow-up and simultaneous steer.
- Deployed image 1ba2df44c1ca78df322e75010ac4bd7319b3f67b1b69d2243e16486c42e01ac9:
  three Pods Ready and plugin present. Explicit-Pod HTTP probe received 1092
  reasoning frames from 26.534 to 43.840 seconds, then 866 answer frames from
  43.887 to 57.557 seconds, final at 57.876 seconds.
- User reported basic frontend testing working normally. This is not exhaustive
  browser, approval or tool execution acceptance.

## Remaining scope

Cold startup delay is unexplained. Dynamic model switching and prompt timeout
configuration remain incomplete. Tool approval, tool-step ordering, retry
failures and disconnect races need more end-to-end coverage. Current deployment
retags the node-local 0.0.12g cache; registry and manager version configuration
still need normalization. Multiple steers execute sequentially rather than
being combined. No agent-core changes were required.

## PR review follow-up

Accepted findings: restore build_env credential/endpoint translation and the
existing OPENAI_API_KEY precedence; emit unfinished tool completion events;
include process startup in failure cleanup; attempt EOF close even when cancel
fails. Cleanup retains a still-live process and its HOME after timeout rather
than deleting resources in unconditional finally. Original startup errors are
preserved if cleanup also fails.

Codex host configuration now uses per-process -c overrides for managed settings
and named MCP servers, preserving the shared user config file. The installed
Codex app-server help confirms -c accepts TOML values and dotted keys, although
the option is deprecated. Actual MCP connectivity was not exercised here.

The suggested late-reasoning end-frame failure is not reproducible: a committed
assistant/message end accepts pending reasoning, and the later block reconciles
normally. Added a regression instead of weakening failed-attempt protection.

Validation: 171 tests passed including provider_env, Codex HOME, DSH HOME,
ACP boundaries, live projection, server and turn runtime. After adding startup
failure and tool-completion coverage, all six review-specific tests passed.
This follow-up has not been deployed to the running Pods.

## Cancellation settlement follow-up

An unsettled prompt no longer permanently poisons the instance after a successful
late terminal response. Before the next turn, recovery requires a completed,
non-cancelled request with a stopReason and a healthy ACP client. Outstanding,
failed or malformed requests remain blocked. The next turn drains old queued
notifications before sending its prompt. This relies on the shared ordered ACP
reader and does not force-kill or restart the runtime.

Removed the unreferenced legacy SDK mapping.py; acp_mapping.py is the active
session/update adapter. Simulated steer still returns False for ChatService's
automatic follow-up. The validated YAML patch and private event name are retained.

Added deterministic coverage for cancellation timeout, rejection while pending,
late terminal response and follow-up, approval allow/deny/abort, simulated steer,
and rejection of failed/cancelled/malformed requests or a broken ACP connection.
The first regression run passed 169 tests; the additional rejection cases are
checked separately. These are backend regressions, not new deployment or real
tool-approval end-to-end acceptance.
