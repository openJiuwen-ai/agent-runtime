# Agent Templates


## Overview

An **Agent template** is a reusable Agent configuration maintained by administrators in Manager. It combines resources from **Agent Resources**—for example which models to use, which prebuilt skills and connectors to enable, and which tool safety policy to apply. After the Agent template is configured on a cluster and authorized to organizations or users, users can select the authorized Agent in the user console and run it with that template’s configuration.

Typical uses:

- Prepare different Agents for different business scenarios—for example a customer-support assistant and an engineering assistant that use different models and skills.
- Configure the same Agent template on multiple clusters for centralized maintenance and single-place updates.
- Authorize different Agent templates by organization or user to control which capabilities each audience can use.

## End-to-End Flow

The full activation path is:

1. Create the required resources under **Agent Resources**, including at least one model.
2. Go to **Agent Resources → Agent Templates**, create an Agent template, and configure the **Default model** and resource slots under **Optional capabilities**.
3. Configure the Agent template on a cluster and authorize organizations or users.
4. After users sign in to the user console, they can use that Agent for conversations.

## Manager Configuration


### Create an Agent Template

Go to **Agent Resources → Agent Templates**, click **+ New Agent Template**, fill in the fields below, then click **Save**:

![Agent template](../../../assets/Getting%20Started/Quick%20Start/gs-06-agent-template.png)

| Field | Description |
| ---- | ---- |
| **Template Name** | Required. Display name in Manager and when selecting an Agent template in cluster configuration. Up to 128 characters. |
| **Description** | Optional. Purpose notes, up to 512 characters. |
| **Default model** | Required. Models available for Agent conversation and reasoning. Multi-select. Users can switch among these models in the user console; the first item is the startup default. The dropdown lists only enabled resources from the **Models** page. If no options appear, use **Go to Models** to create or enable models. |
| **Optional capabilities** | Add video / audio / vision / image-generation models, prebuilt skills, skill sources, preset connectors, tool safety policies, execution guardrails, advanced configuration, A2UI configuration, recommendation configuration, React configuration, embedding models, expert packages, extension config, and other slots as needed. Each dropdown lists only enabled resources from the corresponding resource page. If no options appear, use **Go to …** next to the slot to create or enable resources. |
| **Custom configuration** | Optional. A JSON object array read by AgentServer and shared by Agents that reference this template. See [Custom configuration](#custom-configuration). |


#### Custom configuration

**Custom configuration** is optional. Use it for extra settings beyond the slots that AgentServer reads. Enter a JSON object array; each element must be an object. Fields inside each object are defined by the feature that reads the configuration. When multiple Agents reference the same template, they share this configuration.

```json
[
  {
    "example_name": "Customer Support Assistant",
    "example_options": {
      "enabled": true
    }
  }
]
```

This example only shows the JSON structure. Leave the field blank or enter `[]` and save to clear an existing custom configuration.


### Edit, Disable, and Delete

- **Edit**: Click **Edit** on a row to change template details and slot references. If the template is already configured on a cluster, changes are pushed to the gateway and take effect after save.
- **Disable**: Use the **Enabled** switch in the list. When disabled, Agents on a cluster that reference this template cannot load its configuration.
- **Delete**: Click **Delete** on a row. Delete fails while a cluster Agent still references the template. Remove those Agents from the cluster configuration under **Cluster Management** first.


### Configure on a Cluster

An Agent template must be configured on a cluster and authorized before it is delivered to the runtime for users. See [Agent Resources](../Cluster%20Management/Agent%20Resources.md) and add the Agent template to the cluster with the appropriate authorization.

## Notes

- Changing an Agent template that is already configured on a cluster triggers a graceful drain and rebuild of all AgentServer pods under that runtime with the new configuration. Existing sessions are unaffected. New sessions may start more slowly during rebuild, and rapid consecutive changes may be temporarily rejected by capacity protection until the system recovers. Prefer making changes during low traffic.
