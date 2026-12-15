# Models


## Overview

A **model** is an LLM connection configuration maintained centrally by administrators in Manager. It includes the service endpoint, API key, model ID, and call settings such as timeout, headers, and model parameters. A model does not take effect by itself. It must be referenced by an **Agent template**, and that Agent template must be configured on a cluster before the settings are delivered to the runtime for user conversations.

An Agent template can reference multiple models by purpose. Each purpose is a **slot**. Slots fall into two categories:

- **Conversation model**: the **Default model**. It is the Agent’s primary conversation model and handles user intent understanding, text chat, task planning, and tool calls. Every conversation is driven by it, so it is required.
- **Multimodal models**: video, audio, vision, and image-generation models. These models are used by Agent **tools** and do not join the conversation directly. When a user sends video, audio, or images, or asks to generate an image, the conversation model calls the matching multimodal tool, the tool calls the corresponding multimodal model, and the result is returned to the conversation model to continue answering.

| Slot | Category | Required | Purpose | Capability requirements |
| ---- | ---- | ---- | ---- | ---- |
| **Default model** | Conversation model | Yes | Primary conversation model for text chat, task planning, tool calls, and related work | Must support **tool calling (function calling)** and multi-turn conversation |
| **Video model** | Multimodal model | No | Used by video-understanding tools for video Q&A, scene recognition, and similar tasks | Must support **video understanding** and video input |
| **Audio model** | Multimodal model | No | Used by audio-processing tools for speech-to-text, audio analysis, and similar tasks | Must support **speech recognition / audio understanding** |
| **Vision model** | Multimodal model | No | Used by image-processing tools for image Q&A, OCR, scene description, and similar tasks | Must support **image understanding** and image input |
| **Image generation model** | Multimodal model | No | Used by image-generation tools to create images from text descriptions | Must support **image generation** |

Multimodal models are optional and can be configured when those capabilities are needed. If a multimodal slot is empty, the related tool is not enabled and the Agent cannot handle that content type, but normal text conversation is unaffected. Multimodal models never replace the default model for conversation, and the conversation model never substitutes for an unconfigured multimodal model when processing media.

Typical uses:

- Administrators centrally connect enterprise-purchased or privately deployed LLM services so end users never configure API keys themselves.
- The same model is reused by multiple Agent templates; one change syncs to every cluster that references it.
- Different Agent templates use different models—for example, a low-cost general model for conversation and a dedicated vision model for image understanding.

## End-to-End Flow

The full activation path is:

1. Create a model in Manager under **Agent Resources → Models**.
2. In **Agent Resources → Agent Templates**, select that model for the **Default model** slot and other slots as needed.
3. Configure the Agent template on a cluster and authorize organizations or users.
4. After users sign in to the user console, conversations automatically use the models configured in the Agent template.

## Manager Configuration


### Create a Model

Go to **Agent Resources → Models**, click **+ New Model**, fill in the fields below, then click **Save**:

![New model](../../../assets/Core%20Features/Unified%20Management%20Platform/Agent%20Resources/Models/model-02-create.png)


| Field | Description |
| ---- | ---- |
| **Template Name** | Required. Display name in Manager and in Agent template model pickers. Up to 128 characters. |
| **Protocol** | Required. API protocol of the model service. Options: OpenAI, Anthropic, OpenRouter, DashScope, SiliconFlow, InferenceAffinity. Default: OpenAI. Choose OpenAI for services compatible with the OpenAI API. |
| **API Base** | Required. Model service endpoint. Must be a valid `http(s)` URL, up to 512 characters. Production should use `https`. With `http`, the API key and conversation content are sent in plaintext. |
| **API Key** | Required. Credential for the model service. Shown as masked input after entry, up to 4096 characters. |
| **Model ID** | Required. Model name on the service side (the `model` parameter sent in calls), such as `gpt-4o`. Up to 128 characters. |
| **Template Description** | Optional. Purpose notes, up to 512 characters. |
| **Model Type** | Optional. Multi-select: default (general chat), video, audio, vision, image_gen. Used to label capabilities and filter in the list. It does not change which models can be selected in Agent templates. |
| **Timeout (s)** | Required. Timeout for a single model call. Must be greater than 0. Default: 360. |
| **Verify SSL** | Optional. Whether to verify certificates when calling HTTPS endpoints. Default: off. **Must be enabled in production.** Disable only in test environments that use self-signed certificates. When disabled, API keys and conversation content may be exposed to man-in-the-middle risks. |
| **Headers** | Optional. Custom request headers for model calls, as a JSON object, for example `{"X-Trace-Id": "demo"}`. |
| **Model Parameters** | Optional. Parameters passed in model calls, as a JSON object, for example `{"temperature": 0.7}`. |



### Edit, Disable, and Delete


- **Edit**: Click **Edit** on a row to change template details. If the model is referenced by Agent templates on a cluster, changes are pushed to the gateway and take effect after save.
- **Disable**: Use the **Enabled** switch in the list. When disabled, the model no longer appears in Agent template model pickers, and Agents that already reference it cannot load it—equivalent to leaving that slot unconfigured.
- **Delete**: Click **Delete** on a row. Only models with zero references can be deleted. Delete fails while an Agent template still references the model.


### Bind to an Agent Template and Configure on a Cluster

A model must be bound to an **Agent template** slot, and that Agent template must be configured on a cluster, before it is delivered to the runtime.

1. **Bind the model**: Go to **Agent Resources → Agent Templates**, create or edit the target template, select an enabled model in the **Default model** slot, and choose video, audio, vision, or image-generation models under **Optional capabilities** as needed, then save.

![Agent template](../../../assets/Core%20Features/Unified%20Management%20Platform/Agent%20Resources/Models/model-06-agent-template-slots.png)

2. **Configure on a cluster**: See [Agent Resources](../Cluster%20Management/Agent%20Resources.md) and add the Agent template to the cluster with the appropriate authorization.

## User Console Usage

After a user signs in to the user console, the system loads models from the authorized Agent template automatically. No user-side model configuration is required. The model used by the current Agent appears at the lower right of the conversation input box:

![Conversation UI](../../../assets/Core%20Features/Unified%20Management%20Platform/Agent%20Resources/Models/model-07-user-chat.png)

Notes:

- In the Enterprise Edition user console, users can switch among the models configured as **Default model** on the authorized Agent template. They cannot add models in settings.
- After an administrator changes the model on an Agent template or updates the model configuration itself, the change takes effect once the runtime refresh completes, and new sessions use the new configuration.



## Notes

- Changing a model that is already referenced by Agents on a cluster triggers a graceful drain and rebuild of all AgentServer pods under that runtime with the new configuration. Existing sessions are unaffected. New sessions may start more slowly during rebuild, and rapid consecutive changes may be temporarily rejected by capacity protection until the system recovers. Prefer making changes during low traffic.
- API keys are stored only in Manager and delivered to the runtime. Exported files redact them; when you import a new model across environments, enter the API key again.
