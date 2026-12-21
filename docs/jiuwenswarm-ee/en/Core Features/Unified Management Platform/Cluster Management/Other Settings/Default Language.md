# Default Language


## Overview

**Default Language** lets administrators configure cluster-level default language preferences for the user plane, covering two settings:

- **Default Language**: the default UI language of the user plane web console; users can still switch it themselves.
- **Default Model Response Language**: the language policy used by the model when replying to users who have not set a personal response language preference.

Both settings act as cluster-level defaults. They only affect users who have not set a personal language preference; users with a personal preference are not affected.


## Workflow

1. Navigate to **Cluster Management → Target Cluster → Other Settings**, then find the **Default Language** section.
2. Select the desired **Default Language** and **Default Model Response Language**, then save.
3. Changes are saved to the management plane and pushed to the cluster Gateway, without restarting services.


## Management Plane Configuration

### Entry

Open **Cluster Management**, select the target cluster, switch to the **Other Settings** tab, and choose **Default Language** from the left navigation.

### Settings

| Field | Options | Description | Default |
| ----- | ------- | ----------- | ------- |
| **Default Language** | `zh` (Chinese), `en` (English) | Default UI language for users without a personal language setting. | `zh` |
| **Default Model Response Language** | `auto` (follow user prompt language), `zh` (Chinese), `en` (English) | Model response language for users who have not set a personal preference. | `auto` |


## Effective Rules

- **Precedence**: User personal preference > Cluster default > System fallback (`zh` for UI language, `auto` for model response language).
- **Propagation**: On save, the management plane pushes the setting to Gateway first, and only after success persists the record in the management database. Pods are not restarted.
- **Import & Export**: Both settings are included in cluster configuration import/export.
