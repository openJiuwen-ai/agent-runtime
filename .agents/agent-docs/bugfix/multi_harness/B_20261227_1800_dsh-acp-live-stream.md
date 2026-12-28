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

## Output-order correction after frontend acceptance (2026-12-28)

0.0.19 still merged the supplemental answer into the old bubble. Inspection of
the deployed web bundle confirms final ownership requires BOTH output_phase_id
and output_order matching a supplemental input's parent request. The prior fix
only supplied the phase, so its validation was incomplete. The common encoder
now supplies output_order={request_id, sequence} inside every chat payload using
the same parent request identity and sequence as its envelope. The pseudo-steer
HTTP regression verifies the input boundary and final share that identity and
have strictly increasing order. Frontend acceptance remains required.

## Steer output ownership follow-up (2026-12-28)

Gateway records at 14:29:23 show runtime.accepted on the supplemental request and
chat.input_received on the parent stream, followed by the fallback answer. The
frontend sessionInput.ts consumes chat.output_phase and useWebSocket.ts requires
output_phase_id for supplemental-boundary final ownership. Multi-harness emitted
input_received but omitted that output-phase contract, leaving the new answer
eligible for old-bubble final handling.

ChatService now emits an output phase before projected output on each driven
stream and after input_received, and attaches the phase id to subsequent frames.
Fallback turns and approval continuations obtain distinct phases. The HTTP steer
regression checks that continuation output/final belongs to a newly announced
phase; existing stream-shape expectations include the new boundary marker.
This uses the existing frontend protocol; no frontend files are changed.

## Approval continuation final-text fix (2026-12-28)

Frontend acceptance found introductory text repeated after a tool approval.
Session b313e517-f868-4891-b2c6-7162d7fa3bab records each introductory assistant
message exactly once; ChatService resumed a new HTTP stream after approval but
sent the entire turn text in its final frame, including text on the closed stream.
Track answer deltas across approval-delimited streams in _SuspendedTurn. Preserve
the full answer for history; strip only an exact previously displayed prefix from
the continuation final frame. Do not perform fuzzy text deduplication or modify
provider output. Multiple approvals accumulate the displayed prefix. Existing
final metadata is retained, and unmatched final text is left intact.

Added HTTP-entry regression with text before two approvals: each continuation
gets only its own deltas, final contains only post-approval text, and history
retains all segments once. Ten approval tests pass. This is shared ChatService
logic packaged in the DSH deployment; other running provider images are unchanged.

## Tool-input progress follow-up (2026-12-28)

User observed 82–106 seconds of silence after introductory text. Runtime stream
records show incremental tool arguments throughout that interval. LiveTextProjection
previously projected only reasoning/text; tool preparation had no visible status.
The existing approved status-display approach is implemented without changing
public frame shape or model configuration. No separate design is required for
this bounded projection fix.

The pinned real runtime, exercised against a local synthetic Messages SSE endpoint,
emits tool-call-delta with index, id, name and argumentsDelta. Projection now counts
UTF-8 bytes per attempt/block without retaining or exposing raw arguments. It emits
preparation status immediately, at most once per second thereafter, and at block
completion. Attempt end clears tracking. Turn-local projection and existing revision
deduplication preserve cancellation and replay boundaries. A provider-namespaced
ItemEvent UPDATED maps to the existing chat.processing_status frame; it does not
register an executed tool or become reasoning/answer text. Actual ACP tool events
continue to own execution and approval lifecycle.

Validation: 377 passed, 8 skipped inside the DSH image with candidate source mounted.
Host virtualenv alone lacks runtime-bin and fails one existing startup test; image
validation includes that dependency and passes. Real bundled runtime + synthetic
SSE smoke verified preparation statuses before execution, exact probe.txt content,
and a completed turn. Browser rendering and real-model latency remain frontend
acceptance items. No model endpoint changes; no speedup claim.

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

## 2026-12-28 15:40 — cron 输出不可见根因定位与修复（0.0.21-cron-id）

### 根因
cron 任务执行时，网关 `/sessions/{id}/live` 端点靠 runtime 返回的
`data.cron_id` 判定是否走 `cron_live_bus`（`web_http_routes.py:478`）。
DSH multi_harness 的 `create_session_payload` **从不读取或回显 `cron_id`**，
`session_metadata` 也不返回 `cron_id`。因此网关判定不是 cron 会话，返回 404，
前端拿不到实时流 → 看不到 cron 输出。

agentserver（agent-core 原生实现）的 session metadata 带 `cron_id`，所以前端
能正常订阅 `/sessions/{id}/live` 并看到输出。

### 修复（全在 multi_harness 范围内）
1. `sessions_api.py` `create_session_payload`：从 body 读 `cron_id` 并回显到响应。
2. `chat_service.py` `__init__`：加 `_cron_ids: dict[_SessionRef, str]`（in-memory）。
3. `chat_service.py` 新增 `remember_cron_id` 方法：session.create 时存入 cron_id。
4. `chat_service.py` `session_metadata`：回显 `cron_id`。
5. `chat_service.py` `session_list`：每个会话回显 `cron_id`。
6. `chat_service.py` `delete_session`：清理 `cron_id`。
7. `server.py` `session_create`：提取 body 中的 `cron_id`，调 `service.remember_cron_id`。

### 测试
- `test_sessions_api.py`：`test_cron_id_is_echoed_back`、`test_no_cron_id_means_no_field`
- `test_server.py`：`test_cron_id_echoed_in_create_metadata_and_list`（create + metadata + list + delete）
- 全量 379 passed / 2 failed（预存 tomllib/deepseek_harness_runtime 缺失）/ 8 skipped

### 部署
- 镜像 `0.0.21-cron-id`（digest `sha256:05bc0aac...`）
- 节点 .142 上 `0.0.12g` 标签已重新指向新镜像
- 回滚标签 `rollback-before-0.0.21-cron-id` 指向旧镜像（`sha256:b73a5a0a...`）
- Pod `jiuwenswarm-multi-harness-dsh-gp7dl10g5y-5wy8k` 运行新镜像
- API 验证：`session.create` 和 `session.get_metadata` 均回显 `cron_id` ✅

### 完整因果链
1. cron scheduler 发 `session.create`，body 里有 `cron_id`（`scheduler.py:1788`）
2. DSH multi_harness `create_session_payload` **丢弃 `cron_id`**（修复前）
3. `session_metadata` 也**不返回 `cron_id`**
4. 前端调 `GET /sessions/{id}/live` → 网关调 runtime `session.get_metadata` → 无 `cron_id` → 返回 404
5. 前端检查 `session.cron_id` → 无 → 也不订阅

修复后：步骤 2-5 全部打通，`cron_id` 从 create 到 metadata 到 live 端点全链路回显。
DOC
echo "文档已更新"
echo ""
echo "=== git diff 统计 ==="
cd /root/lyl/code/agent-runtime-dsh-submit
git diff --stat

## 2026-12-28 15:40 — cron 输出不可见根因定位与修复（0.0.21-cron-id）

### 根因
cron 任务执行时，网关 /sessions/{id}/live 端点靠 runtime 返回的 data.cron_id
判定是否走 cron_live_bus（web_http_routes.py:478）。DSH multi_harness 的
create_session_payload 从不读取或回显 cron_id，session_metadata 也不返回 cron_id。
因此网关判定不是 cron 会话，返回 404，前端拿不到实时流 → 看不到 cron 输出。

agentserver（agent-core 原生实现）的 session metadata 带 cron_id，所以前端
能正常订阅 /sessions/{id}/live 并看到输出。

### 修复（全在 multi_harness 范围内）
1. sessions_api.py create_session_payload：从 body 读 cron_id 并回显到响应。
2. chat_service.py __init__：加 _cron_ids: dict[_SessionRef, str]（in-memory）。
3. chat_service.py 新增 remember_cron_id 方法：session.create 时存入 cron_id。
4. chat_service.py session_metadata：回显 cron_id。
5. chat_service.py session_list：每个会话回显 cron_id。
6. chat_service.py delete_session：清理 cron_id。
7. server.py session_create：提取 body 中的 cron_id，调 service.remember_cron_id。

### 测试
- test_sessions_api.py：test_cron_id_is_echoed_back、test_no_cron_id_means_no_field
- test_server.py：test_cron_id_echoed_in_create_metadata_and_list
- 全量 379 passed / 2 failed（预存 tomllib/deepseek_harness_runtime 缺失）/ 8 skipped

### 部署
- 镜像 0.0.21-cron-id（digest sha256:05bc0aac...）
- 节点 .142 上 0.0.12g 标签已重新指向新镜像
- 回滚标签 rollback-before-0.0.21-cron-id 指向旧镜像
- Pod jiuwenswarm-multi-harness-dsh-gp7dl10g5y-5wy8k 运行新镜像
- API 验证：session.create 和 session.get_metadata 均回显 cron_id
