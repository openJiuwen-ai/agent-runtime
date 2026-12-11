# Multi-Tenant Isolation


## Overview

In an enterprise deployment, the same AgentServer serves multiple workspace identities at once. **Multi-tenant isolation** keeps runtime state and on-disk data from crossing identity boundaries: each identity gets its own Agent runtime instance and its own workspace directory. Sessions, memory, skills, and files stay within that identity’s scope.

Isolation is keyed by the **workspace identity triple**:

| Field | Meaning | Common sources |
| ---- | ---- | ---- |
| **User** (`user_id`) | Current operator | Signed-in user; IM message sender |
| **Organization** (`group_id`) | Organization or conversation space | Web organization / group; on IM channels often maps from `chat_id` |
| **Bot** (`bot_id`) | Currently bound Agent | Agent selected in the user console; on IM channels often the bot identifier |

The system builds a stable isolation key (`tenant_key`) from the triple and uses it to partition runtime caches and Enterprise Edition workspace directories. The same triple always maps to the same runtime instance and workspace; different triples do not share them.

Typical effects:

- User A and user B on the same cluster and the same AgentServer process cannot see each other’s workspace files or session artifacts.
- When the same user switches organization or Bot, each combination uses its own workspace and runtime context.
- Manager policies such as quotas and admission that are scoped by user / organization / Bot follow the same identity model.



## Isolation Scope

| Dimension | Enterprise Edition behavior |
| ---- | ---- |
| **Runtime** | Each workspace identity has its own Agent management instance. Requests run chat, skills, MCP, config reload, and similar operations only on that identity’s instance. |
| **Workspace directory** | The Enterprise Edition partitions workspace paths by isolation key. Files, memory stores, skill packages, and session artifacts land under that identity’s directory. |
| **In-process coexistence** | Multiple identities can share one AgentServer process. Per-request binding switches the current identity so reads and writes do not cross tenants. |
| **Cache and reclamation** | Idle identity runtime instances can be reclaimed by policy. A later request with the same isolation key rebuilds the instance; workspace data remains in the original directory. |



## How Identity Reaches the Runtime

After a request reaches the Gateway, the workspace identity is normalized before the request is forwarded to AgentServer:

1. **User console (Web)**: Obtain `user_id`, `group_id`, and `bot_id` from connection parameters or HTTP headers (commonly `X-User-Id`, `X-Group-Id`, and `X-Bot-Id`).
2. **IM channels**: Obtain `user_id`, `bot_id`, and `chat_id` from the inbound message (`chat_id` maps to `group_id`).
3. **Gateway**: Fill in or correct missing fields so every request sent to AgentServer carries a complete triple.
4. **AgentServer**: Resolve the isolation key from the triple, bind this request’s runtime instance and workspace path, then handle chat or other business APIs.

If identity is incomplete or not passed per the enterprise contract, the request may not land in the correct workspace. Symptoms include mixed data, missing historical files, or a quota subject that does not match. When integrating a custom channel or changing the Gateway, keep the triple consistent with the user console and IM conventions.


## Personal Edition Compatibility

The Personal Edition (or any mode that does not run enterprise multi-tenancy) keeps the original single-workspace behavior:

| Item | Enterprise Edition | Personal Edition |
| ---- | ---- | ---- |
| Runtime instance | Slotted by workspace identity; multiple instances can coexist | One fixed runtime instance in the process |
| Workspace path | Directories partitioned by isolation key | Original directory layout; not migrated to the enterprise partitioned scheme |
| Identity fields | Subjects must be distinguished by a complete triple | Even if some identity fields are present, they are not used for triple-based slotting |

Therefore, when upgrading from Personal Edition or comparing the two side by side, Personal Edition historical data paths and single-instance behavior stay unchanged; the enterprise side gets hard isolation by triple.

## Notes

- The isolation key is determined by the full triple. If `user_id` / `group_id` / `bot_id` are unchanged, the request still points to the same workspace; changing any field lands in a new isolation space.
- Map IM `chat_id` to Web `group_id` correctly per channel conventions so the same business subject does not become two workspaces across Web and IM.
- When cleaning or migrating workspaces, operate on isolation directories. Do not copy or share writable paths across identities.

## FAQ

| Symptom | Explanation and what to do |
| ---- | ---- |
| Two accounts can see each other’s workspace files | Check whether their request triples are the same. Under Enterprise Edition, different triples should land in different directories. |
| Custom-channel chats land in the wrong workspace | Check that the Gateway completes and forwards the full triple, and that field names and values match the user console contract. |
