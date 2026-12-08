# Expert Packs


## Overview

An **Expert Pack** defines which experts and expert groups an Agent is allowed to install and use.

Administrators first select the allowed items in **Expert Packs** and save; then they select that pack in an Agent template, assign the template to a cluster, and grant access. Only then can users see, install, and select those experts or expert groups under **Expert Management** in a conversation. One Agent template can bind at most one Expert Pack. Until a pack is bound, the user plane has no installable experts or expert groups.

Typical uses:

- Administrators centrally define the experts and expert groups allowed by the enterprise; end users only install items from that set.
- The same Expert Pack is reused by multiple Agent templates; after you add or remove items and save, the change syncs to every cluster that uses those templates.
- Different Agent templates get different combinations—for example an engineering Agent uses code-review experts, while an office Agent uses document and presentation expert groups.

### Related configuration

Configure the following in `.env.custom` under the enterprise deployment directory (meanings and values are in the deploy package `.env.example`). Deployment steps that apply the configuration are in the [Cluster Deployment Guide](../../../Getting%20Started/Cluster%20Deployment%20Guide.md).

| Setting | Default | Description |
| ---- | ---- | ---- |
| `TEAM_SKILLS_HUB_BASE_URL` | Empty (in-process default `https://swarmskills.openjiuwen.com`) | Set at deploy time. Controls the service address used when the management plane loads the optional expert / expert-group catalog, and for related runtime-side requests. |


## Workflow overview

End-to-end activation:

1. On the management plane, go to **Workbench → Agent Resources → Expert Packs** and create an Expert Pack.
2. In **Workbench → Agent Templates**, under **Template references**, select that pack for the **Expert Pack** slot.
3. Assign that Agent template to a cluster and grant it to organizations or users.
4. Authorized users open the user-plane chat page, then install and select experts or expert groups from that pack under **Expert Management**.

## Management plane configuration


### Entry and list

Go to **Workbench → Agent Resources → Expert Packs**. The list shows template name, template description, **Contains**, Enabled, References, and Updated at. **Contains** counts items in the pack, for example “3 experts · 3 expert groups”. Search matches template name, template description, and asset IDs. The page header supports refresh and import; each row supports export.

![Expert Pack list](../../../assets/Core%20Features/Unified%20Management%20Platform/Agent%20Resources/Expert%20Packs/expert-package-01-list.png)


### Create an Expert Pack

Click **Create Expert Pack**. The page lists options in **Experts** and **Expert Groups** columns. Select at least one item, fill in the fields below, then click **Save**:

![Create Expert Pack](../../../assets/Core%20Features/Unified%20Management%20Platform/Agent%20Resources/Expert%20Packs/expert-package-02-create.png)


| Field | Description |
| ---- | ---- |
| **Template name** | Required. Display name on the management plane; shown when selecting an Expert Pack in an Agent template. Up to 128 characters. |
| **Template description** | Optional. Usage notes, up to 512 characters. |


### Edit, disable, and delete

- **Edit**: Click **Edit** on a row to change the name, description, or the selected experts / expert groups. When referenced by Agent templates on a cluster, saving pushes the change to the gateway and takes effect.
- **Disable**: Use the **Enabled** switch in the list. Only packs with **References** = 0 can be disabled; disable fails while Agent templates still reference them. Clear the selection on those Agent templates first, then disable the pack. When disabled, the pack no longer appears in the Agent template Expert Pack picker.
- **Delete**: Click **Delete** on a row. Only packs with **References** = 0 can be deleted; deletion fails while Agent templates still reference them. Clear the selection on those Agent templates first, then delete the pack.
- **References**: The number of Agent templates that reference this pack. Click it to open the Agent Templates page.


### Import and export

- **Export**: Click **Export** on a row to download that Expert Pack template.
- **Import**: Click **Import** in the page header and select a previously exported file. The new template ID is written on the management plane; you still must select it in an Agent template before it is delivered. If the same template ID already exists with identical content, the existing row is kept. If the same template ID exists with a different package combination, import fails and nothing is overwritten.


### Bind to an Agent template and assign to a cluster

An Expert Pack must be bound to the **Expert Pack** slot of an **Agent template**, then that Agent template must be assigned to a cluster, before it is delivered to the runtime plane.

1. **Bind the Expert Pack**: Go to **Workbench → Agent Templates**, create or edit the target template, select an enabled Expert Pack in the **Expert Pack** slot under **Template references**, and save. The slot accepts at most one entry. The guide next to the slot can return you to the Expert Packs page.

   ![Bind Expert Pack to an Agent template](../../../assets/Core%20Features/Unified%20Management%20Platform/Agent%20Resources/Expert%20Packs/expert-package-03-agent-template.png)

2. **Assign to a cluster**: Follow the **Add Agent** section in [Agent Resources](../Cluster%20Management/Cluster%20Configuration/Agent%20Resources.md#add-agent) to add the Agent template to a cluster and grant access.

## User plane usage

After an authorized user opens the user-plane chat page, click **Experts** on the left to open **Expert Management**. The expert plaza and expert-group plaza list the set bound to the current Agent, including items not yet installed.


### Install an expert

1. Open the **Expert plaza**.
2. Click **Install** on a card, or open the details and then click **Install**.
3. After installation, switch to **My Experts → Experts** to see the item.

![Expert plaza](../../../assets/Core%20Features/Unified%20Management%20Platform/Agent%20Resources/Expert%20Packs/expert-package-04-plaza.png)

![Installed expert under My Experts](../../../assets/Core%20Features/Unified%20Management%20Platform/Agent%20Resources/Expert%20Packs/expert-package-05-mine-expert.png)

When the conversation is in **single-Agent mode**, select an installed expert and then send. Cluster mode cannot select an expert.

![Select an installed expert in single-Agent mode](../../../assets/Core%20Features/Unified%20Management%20Platform/Agent%20Resources/Expert%20Packs/expert-package-08-single-agent.png)


### Install an expert group

1. Open the **Expert-group plaza**.
2. Click **Install** on a card, or open the details and then click **Install**.
3. After installation, switch to **My Experts → Expert Groups** to see the item.

![Expert-group plaza](../../../assets/Core%20Features/Unified%20Management%20Platform/Agent%20Resources/Expert%20Packs/expert-package-06-group-plaza.png)

![Installed expert group under My Experts](../../../assets/Core%20Features/Unified%20Management%20Platform/Agent%20Resources/Expert%20Packs/expert-package-07-mine-group.png)

To use an expert group, switch the conversation to **cluster mode** first. You can select a group only before the team session sends its first message; after that you cannot add or change the selection. In cluster mode, if a team skill is already selected, an expert group cannot be selected.

![Expert group selected in cluster mode](../../../assets/Core%20Features/Unified%20Management%20Platform/Agent%20Resources/Expert%20Packs/expert-package-09-cluster-mode.png)


## Notes

- After an administrator removes an expert or expert group from a pack that is already assigned to a cluster and saves, the change is delivered to clusters that reference the pack. After users refresh, the item no longer appears in the plaza, My Experts, or the input area, and already-installed items can no longer be selected.
- An Expert Pack that is no longer referenced by any Agent template can be deleted on the Expert Packs page.
