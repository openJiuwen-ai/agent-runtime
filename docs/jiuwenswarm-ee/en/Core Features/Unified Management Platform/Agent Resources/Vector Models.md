# Vector Models


## Overview

An **embedding model** (vector model) is an Embedding connection configuration maintained centrally by administrators in Manager. It includes the service endpoint, API key, model ID, and related settings. It does not take effect by itself. It must be referenced by the **Embedding Models** slot on an **Agent template**, and that Agent template must be configured on a cluster before the settings are delivered to the runtime. Agents then convert text into vectors for semantic retrieval and memory-related capabilities.

After delivery, the runtime mainly uses this configuration for:

| Capability | Purpose |
| ---- | ---- |
| **Agent memory** | Vector indexing and semantic retrieval over workspace memory (for example `memory_search`). |
| **Coding memory** | Vector retrieval of coding-related memory in Code mode. |
| **Experience memory** | Similarity matching for experience tools (`experience_retrieve`, `experience_learn`, `experience_clear`). |

> Note: These capabilities depend on a real Embedding service for semantic matching. If no embedding model is configured on the Agent template, related semantic retrieval may degrade or become unavailable, but normal text conversation is unaffected.

Typical uses:

- Administrators centrally connect enterprise-purchased or privately deployed Embedding services so end users never configure API keys themselves.
- The same embedding model is reused by multiple Agent templates; one change syncs to every cluster that references it.
- Configure an embedding model on the Agent template when you need memory retrieval, coding memory, or experience memory.

## End-to-End Flow

The full activation path is:

1. Create an embedding model in Manager under **Agent Resources → Embedding Models**.
2. In **Agent Resources → Agent Templates**, under **Optional capabilities**, select that model for the **Embedding Models** slot.
3. Configure the Agent template on a cluster and authorize organizations or users.
4. After users sign in to the user console and use that Agent, the runtime vectorizes text with the embedding model from the template. No extra user action is required.

## Manager Configuration


### Create an Embedding Model

Go to **Agent Resources → Embedding Models**, click **+ New Embedding Model**, fill in the fields below, then click **Save**:

![New embedding model](../../../assets/Core%20Features/Unified%20Management%20Platform/Agent%20Resources/Vector%20Models/embedding-02-create.png)

| Field | Description |
| ---- | ---- |
| **Template Name** | Required. Display name in Manager and in Agent template embedding-model pickers. Up to 128 characters. |
| **Protocol** | Required. API protocol of the Embedding service. The current Manager option is `openai`. Choose it for services compatible with the OpenAI Embeddings API. |
| **API Base** | Required. Embedding service endpoint. Must be a valid `http(s)` URL, up to 512 characters. Production should use `https`. With `http`, the API key and request content are sent in plaintext. |
| **API Key** | Required. Credential for the Embedding service. Shown as masked input after entry, up to 4096 characters. |
| **Model ID** | Required. Upstream Embedding model name (the `model` parameter sent in calls), such as `text-embedding-3-small`. Up to 128 characters. |
| **Template Description** | Optional. Purpose notes, up to 512 characters. |


### Edit, Disable, and Delete

- **Edit**: Click **Edit** on a row to change template details. If the model is referenced by Agent templates on a cluster, changes are pushed to the gateway and take effect after save.
- **Disable**: Use the **Enabled** switch in the list. When disabled, the model no longer appears in Agent template embedding-model pickers, and Agents that already reference it cannot load it—equivalent to leaving that slot unconfigured.
- **Delete**: Click **Delete** on a row. Only embedding models with zero references can be deleted. Delete fails while an Agent template still references the model.


### Bind to an Agent Template and Configure on a Cluster

An embedding model must be bound to the **Embedding Models** slot on an **Agent template**, and that Agent template must be configured on a cluster, before it is delivered to the runtime. An Agent template can reference at most one embedding model.

1. **Bind the embedding model**: Go to **Agent Resources → Agent Templates**, create or edit the target template, select an enabled embedding model in the **Embedding Models** slot under **Optional capabilities**, then save.

   ![Bind embedding model to Agent template](../../../assets/Core%20Features/Unified%20Management%20Platform/Agent%20Resources/Vector%20Models/embedding-03-agent-template.png)

2. **Configure on a cluster**: See [Agent Resources](../Cluster%20Management/Agent%20Resources.md) and add the Agent template to the cluster with the appropriate authorization.

## User Console Usage

After a user signs in to the user console, the system loads the embedding model from the authorized Agent template automatically. No user-side configuration is required, and the user console has no separate embedding-model picker.

Notes:

- Enterprise Edition users cannot add or switch embedding models themselves.
- After an administrator changes the embedding model on an Agent template or updates the embedding model configuration itself, the change takes effect once the runtime refresh completes, and new sessions use the new configuration.

## Notes

- Changing an embedding model that is already referenced by Agents on a cluster triggers a graceful drain and rebuild of all AgentServer pods under that runtime with the new configuration. Existing sessions are unaffected. New sessions may start more slowly during rebuild, and rapid consecutive changes may be temporarily rejected by capacity protection until the system recovers. Prefer making changes during low traffic.
- API keys are stored only in Manager and delivered to the runtime. Exported files redact them; when you import a new embedding model across environments, enter the API key again.
