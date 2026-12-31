# Runtime Templates

## Overview

**Runtime Templates** are reusable Agent runtime pool profiles assembled from container templates. A template decides which containers to use (see [Container Templates](./Container%20Templates.md)), the capacity and timeout parameters of the instance pool, and the scheduling and storage settings of the Pods.

A runtime template does not take effect on its own. Bind it to a cluster and set its usage scope first (see [Runtime Resources](../Cluster%20Management/Runtime%20Resources.md)). The cluster then starts and manages AgentServer Pods according to the template: scaling out on demand when sessions arrive, and reclaiming idle Pods.

A runtime template binds two kinds of containers:

- **Main container template**: exactly one is required. It is the AgentServer main container that runs the Agent workload.
- **SideCar container templates**: optional, and more than one can be added. They are supporting containers such as the Sandbox, deployed in the same Pod as the main container.

## Workflow

1. In the left navigation, go to **Runtime Resources → Container Templates** and prepare the main container template and any Sandbox template you need.
2. Go to **Runtime Resources → Runtime Templates**, create a template, bind containers, and set the instance pool parameters.
3. Go to **Cluster Management**, enter the target cluster, and bind the template under **Runtime resources** with a usage scope.
4. After authorized users start sessions, the cluster starts and manages AgentServer Pods according to the template.

## Manager Configuration

### View Templates

Go to **Runtime Resources → Runtime Templates**. The list shows the template name (with the template ID underneath), template description, image, enabled status, update time, and actions. Use the search box to find a template by template ID, template name, template description, or AgentServer image.

![Runtime Templates list](../../../assets/Core%20Features/Unified%20Management%20Platform/Runtime%20Resources/Runtime%20Templates/runtime-template-01-list.png)

### Create a Runtime Template

Select **New Runtime Template**, fill in the fields, and select **Save**. The form has four sections: Basic information, Container configuration, Capacity and timeouts, and Deployment and storage. Fields marked with `*` are required. If a required field is empty or a value is out of range when you save, the form moves to that field and shows a message. Fix it before you save again.

**Basic information** and **Container configuration**:

![New Runtime Template (basic information and container configuration)](../../../assets/Core%20Features/Unified%20Management%20Platform/Runtime%20Resources/Runtime%20Templates/runtime-template-02-create.png)

| Field | Required | Description |
| ---- | ---- | ---- |
| **Template Name** | Yes | Up to 128 characters |
| **Template Description** | No | Up to 512 characters |
| **Main container template** | Yes | Select the AgentServer main container from the container templates. Its container ID and image are shown once selected. If no suitable container template exists yet, select **+ New Container Template** to create one first |
| **SideCar container templates** | No | Select **+ Add SideCar container template** to add supporting containers such as Sandbox. Each row selects one container template. Select **Remove** to delete the row |
| **initContainer (starts first)** | No | When selected, the SideCar runs as an init container that starts before the business containers. Combine it with the restart policy of the container template for a resident self-healing helper |

**Capacity and timeouts**: all fields are required and prefilled with defaults, so you can save the form without changing them. Values are integers up to 2147483647.

![New Runtime Template (capacity and timeouts)](../../../assets/Core%20Features/Unified%20Management%20Platform/Runtime%20Resources/Runtime%20Templates/runtime-template-03-create-2.png)

| Field | Range | Default | Description |
| ---- | ---- | ---- | ---- |
| **Min Idle Pods** | 0–2147483647 | 0 | Standby pods kept warm as soon as the configuration is delivered; 0 means on demand. Capped by the pool's maximum pod count |
| **Per-Pod Concurrency Limit** | 1–2147483647 | 2 | Sessions handled at the same time by one pod. A large value makes sessions compete for resources |
| **Scope Concurrency** | 1–2147483647 | 3 | Upper limit of sessions served at the same time by the pool. Max pods = ⌈Scope Concurrency ÷ Per-Pod Concurrency Limit⌉ |
| **Idle Pod TTL (s)** | 1–2147483647 | 300 | Idle pods beyond the standby count are reclaimed after this idle time |
| **Session TTL (s)** | 1–2147483647 | 60 | A session releases its concurrency slot after being idle for this long |
| **Message Timeout (s)** | 1–2147483647 | 600 | Maximum wait for a single message |
| **Gateway Ready Probe Timeout (s)** | 1–2147483647 | 300 | Maximum wait for a new pod to become ready. Exceeding it fails the launch |
| **Gateway Ready Probe Poll Interval (s)** | 1–2147483647 | 2 | Polling interval while waiting for a new pod. Smaller values detect readiness sooner |

**Deployment and storage**: advanced settings. In most cases you can keep the defaults. **Periodic AgentServer rebuild** is cleared by default. Once you select it, **Timezone** and **Trigger times** below it become required. The other fields are optional.

![New Runtime Template (deployment and storage)](../../../assets/Core%20Features/Unified%20Management%20Platform/Runtime%20Resources/Runtime%20Templates/runtime-template-04-create-3.png)

| Field | Format / range | Description |
| ---- | ---- | ---- |
| **Node Name (optional)** | Letters, digits, `-`, `.`, starting and ending with a letter or digit; up to 128 characters | Pins pods to one node. Leave empty for the scheduler |
| **fsGroup (optional, Pod volume ownership)** | Integer from 0 to 2147483647 | Owner group ID of pod volumes, for mounted file permissions. Leave empty to keep it unset |
| **Pod Name** | Up to 128 characters | Pod name prefix. Empty uses the default `agentserver` |
| **SSE Path** | Path | AgentServer event stream path. Empty uses the default `/api/v1/events/stream` |
| **K8s Kubeconfig Path** | Up to 512 characters | Path to the kubeconfig used to manage pods. Follow your deployment convention; it is usually left empty |
| **Volumes (JSON array)** | JSON array of objects | Pod-level volumes, e.g. `[{"name":"data","persistentVolumeClaim":{"claimName":"jiuwenswarm-pvc"}}]`. Each volume must be mounted by name in a main or Sandbox volumeMount, otherwise the template cannot be saved |
| **Pod Labels** | One Label Key / Label Value pair per row | Custom Kubernetes Pod labels. Select **+ Add label** to add rows. The system always sets `jiuwenswarm-component=agentserver` and `app=<podId>` (not configurable). The prefixes `kubernetes.io/` and `k8s.io/` are forbidden |
| **Periodic AgentServer rebuild** | Checkbox, cleared by default | Rebuilds the AgentServer pods of this template at the trigger times entered below. See below |
| **Timezone** | IANA timezone name | Required once periodic rebuild is selected. It is prefilled with `Asia/Shanghai`, and even if you clear it, the template is saved with `Asia/Shanghai`. Trigger times are read in this timezone. Pick one from the drop-down list of common zones |
| **Trigger times** | `HH:MM`, 00:00–23:59 | Required once periodic rebuild is selected. Enter at least one. Select **+ Add time** to enter more; duplicate times are merged. **Remove** is disabled while only one row is left |

Once periodic rebuild is selected, the cluster rebuilds the AgentServer pods of this template at each trigger time. Pods of other runtime templates are not affected, and each trigger time starts its own round. The rebuild works the same way as editing a delivered runtime template (see Notes): starting new sessions may be slower while it runs, so choose off-peak times. If a round cannot run within one hour after the trigger time (for example, the runtime service is restarting or busy), it is skipped for that day.

For what the pool parameters mean and how to tune them, see [Resource Elasticity](../../Resource%20Elasticity.md).

### Edit, Enable, Disable, and Delete

- **Edit**: select **Edit** in the row and save your changes. If the template is already referenced by a cluster, the change is delivered on save and the instance pool is managed with the new parameters.
- **Enable / disable**: use the switch in the **Enabled** column. A disabled template cannot be added to clusters.
- **Delete**: select **Delete** in the row, then select **Confirm** in the dialog.
- **Export / import**: **Export** in the row downloads the runtime pool definition file (JSON, including the bound container templates). **Import** on the list page imports such a file.

## Notes

- After you modify a runtime template that has been delivered, the AgentServer Pods under the related runtimes shut down gracefully and are rebuilt with the new configuration. Existing sessions are not affected, but starting new sessions may be slower during the rebuild. Make changes during off-peak hours.
- Increasing **Scope Concurrency** or **Per-Pod Concurrency Limit** raises the capacity ceiling, which is still bounded by the actual resources of the cluster. Make sure the CPU and memory limits in the container template are set appropriately.
- When **Min Idle Pods** is greater than the maximum pod count, the standby count is capped at the maximum pod count.
- Changing Pod Labels rebuilds the AgentServers under this template.
- Volumes and volumeMounts are matched by name. A volume that is not mounted by any container is rejected when you save. volumeMounts are entered in **Resources and storage** of the container template.
