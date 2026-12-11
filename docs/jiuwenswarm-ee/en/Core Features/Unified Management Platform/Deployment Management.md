# Deployment Management

## Overview

**Deployment Management** deploys the product components into a specified Kubernetes namespace from Manager, or undeploys them from a namespace. Each operation is a deployment task. It runs in the background after you submit it, and you can track its progress and logs in the task details.

After a deployment succeeds, the services are registered under **Cluster Management** automatically. Continue in the cluster to configure admission, runtime resources, and Agent bindings.

## Workflow

1. Go to **Deployments** in the left navigation and select **New Task**.
2. Select the action, fill in the namespace and other parameters, and select **Start deployment**.
3. Track the progress and logs in the task details until the task finishes.
4. After the deployment succeeds, go to **Cluster Management** to continue configuring the cluster.

## Manager Configuration

### Task List

Go to **Deployments**. The list shows the task ID, namespace, instance name, deploy mode, result, phase, created by, created time, and actions. Use the search box to find a task by task ID, namespace, or instance name. Select **Detail** in the row to open the task details.

![Deployment task list](../../assets/Core%20Features/Unified%20Management%20Platform/Deployment%20Management/deployment-01-list.png)

### Create a Deployment Task

Select **New Task** to open the creation page. The left side explains the task flow (Submit task → Run in background → Review result) and the deploy tool version. Fill in the deployment parameters on the right. The task runs in the background after creation, and only one active task is allowed per namespace at a time.

![New deployment task](../../assets/Core%20Features/Unified%20Management%20Platform/Deployment%20Management/deployment-02-create.png)

| Field | Required | Description |
| ---- | ---- | ---- |
| **Action** | Yes | **Deploy** deploys or upgrades the product components into the target namespace. The operation is idempotent, and running it again performs an upgrade. **Undeploy** is described below |
| **Namespace** | Yes | Target Kubernetes namespace for the deployment. Up to 63 characters |
| **Instance Name** | Yes | Instance name auto-registered after a successful deployment. Up to 128 characters |
| **Cluster ID** | No | Leave blank to generate a UUID automatically. When filled in, this becomes the cluster ID and cannot be changed after registration. Up to 64 characters |
| **Deploy Mode** | Yes | **Full**: do not pre-start AgentServer. It is created on demand after the configuration is delivered. **Routing**: deploy a standalone AgentServer and include it in routing |
| **Wait Budget (seconds)** | No | Pod readiness wait budget, 60–14400 seconds. Leave empty to use the toolkit default |

**Service endpoint preview** at the bottom of the page shows the gateway and runtime config hosts used to register the instance after a successful deployment. When everything is correct, select **Start deployment**.

### Advanced Overrides

Expand **Advanced Overrides** to change the default parameters of the deploy tool. Leave a key empty to keep its default.

![Advanced Overrides](../../assets/Core%20Features/Unified%20Management%20Platform/Deployment%20Management/deployment-03-create-advanced.png)

- **Import from .env.custom**: paste the full .env.custom text and select **Parse & import**. The parsed values overwrite the matching keys below, and you can still edit each one afterwards.
- **Bulk Image Tag**: enter an image tag such as `0.0.10`. It is applied to all `*_IMAGE` keys.
- **Parameter keys**: fill in the keys group by group as listed below. Each key takes up to 512 characters. Only filled or changed keys are submitted. Leave sensitive keys empty to keep the saved defaults.

| Group | Keys that can be overridden |
| ---- | ---- |
| Images | `MARIADB_IMAGE`, `MYSQL_IMAGE`, `POSTGRESQL_IMAGE`, `REDIS_IMAGE`, `MINIO_IMAGE`, `AGENTSERVER_IMAGE`, `GATEWAY_IMAGE`, `WEB_IMAGE`, `WEB_SERVER_IMAGE`, `JIUWENBOX_IMAGE`, `AGENT_RUNTIME_IMAGE` |
| Replicas | `AGENT_SERVER_REPLICAS`, `GATEWAY_REPLICAS`, `WEB_REPLICAS`, `WEB_SERVER_REPLICAS` |
| Others | `AGENT_RUNTIME_DEPLOY_MODE`, `WEB_TLS_VERIFY` |

### Undeploy

When the action is **Undeploy**, only the namespace and instance name are needed. Select **Start undeploy**.

![Undeploy task](../../assets/Core%20Features/Unified%20Management%20Platform/Deployment%20Management/deployment-04-undeploy.png)

Undeploy removes the product components from the namespace in reverse order. PVC data is deleted as well and is unrecoverable. The cluster record and the business databases are kept.

### View Task Details

Select **Detail** in the task list to open the task details page.

![Deployment task details](../../assets/Core%20Features/Unified%20Management%20Platform/Deployment%20Management/deployment-05-detail.png)

The top of the page shows the task information:

| Field | Description |
| ---- | ---- |
| **Namespace** | Target namespace of the deployment |
| **Deploy Mode** | **Full** or **Routing** |
| **Tool Version** | Version of the deploy tool that ran the task |
| **Exit Code** | Exit code of the deploy script. It is 0 when the task succeeds |
| **Created By** / **Created At** | Who created the task and when |
| **Started At** / **Finished At** | When the task started and finished |

Below it is the execution status:

- **Progress**: four stages in order: Validate, Render, Preflight, and Apply. Completed stages are marked with ✓.
- **Components**: the deployment order and status of each component.
- **Deployment Logs**: output of the deployment process. Start here when you troubleshoot a failure.

After a successful deployment, the page says the cluster is available in Cluster management. Select **Go to Cluster management →** to continue there. Select **Refresh** in the upper right to reload.

## Notes

- Only one active deployment task is allowed per namespace at a time.
- Undeploy deletes the PVC data in the namespace, and the data cannot be recovered. Before you undeploy, make sure the data is backed up or no longer needed.
- The cluster ID cannot be changed after registration. If you have a naming convention, fill it in at deployment time.
