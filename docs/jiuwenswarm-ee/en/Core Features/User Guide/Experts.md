# Experts

## Overview

An **expert** is a specialized capability role you can select by scenario; an **expert group** is a set of related experts for collaboration in cluster mode. After administrators define which experts and expert groups the current Agent may use through an Expert Pack, users install them under **Expert Management** on the user plane, then select them in a conversation according to the mode.

The **Experts** entry on the left of the user plane opens **Expert Management**: the expert plaza and expert-group plaza list the set bound to the current Agent (including items not yet installed), and **My Experts** shows installed items. Single-Agent mode selects one expert; cluster mode selects an expert group. Management-plane configuration of Expert Packs is described in [Expert Packs](../Unified%20Management%20Platform/Agent%20Resources/Expert%20Packs.md).

Typical uses:

- In single-Agent mode, install and select experts such as code review or document writing so the conversation handles tasks with the matching specialty.
- In cluster mode, install an expert group and select it before the team session sends its first message, so roles collaborate as a set.
- After an administrator updates an Expert Pack, refresh the page, install from the latest available list, or stop using experts and expert groups that are no longer provided.

## User plane usage

After an authorized user opens the user-plane chat page, click **Experts** on the left to open **Expert Management**. The expert plaza and expert-group plaza list the set bound to the current Agent, including items not yet installed.


### Install an expert

1. Open the **Expert plaza**.
2. Click **Install** on a card, or open the details and then click **Install**.
3. After installation, switch to **My Experts → Experts** to see the item.

![Expert plaza](../../assets/Core%20Features/Unified%20Management%20Platform/Agent%20Resources/Expert%20Packs/expert-package-04-plaza.png)

![Installed expert under My Experts](../../assets/Core%20Features/Unified%20Management%20Platform/Agent%20Resources/Expert%20Packs/expert-package-05-mine-expert.png)

When the conversation is in **single-Agent mode**, select an installed expert and then send. Cluster mode cannot select an expert.

![Select an installed expert in single-Agent mode](../../assets/Core%20Features/Unified%20Management%20Platform/Agent%20Resources/Expert%20Packs/expert-package-08-single-agent.png)


### Install an expert group

1. Open the **Expert-group plaza**.
2. Click **Install** on a card, or open the details and then click **Install**.
3. After installation, switch to **My Experts → Expert Groups** to see the item.

![Expert-group plaza](../../assets/Core%20Features/Unified%20Management%20Platform/Agent%20Resources/Expert%20Packs/expert-package-06-group-plaza.png)

![Installed expert group under My Experts](../../assets/Core%20Features/Unified%20Management%20Platform/Agent%20Resources/Expert%20Packs/expert-package-07-mine-group.png)

To use an expert group, switch the conversation to **cluster mode** first. You can select a group only before the team session sends its first message; after that you cannot add or change the selection. In cluster mode, if a team skill is already selected, an expert group cannot be selected.

![Expert group selected in cluster mode](../../assets/Core%20Features/Unified%20Management%20Platform/Agent%20Resources/Expert%20Packs/expert-package-09-cluster-mode.png)
