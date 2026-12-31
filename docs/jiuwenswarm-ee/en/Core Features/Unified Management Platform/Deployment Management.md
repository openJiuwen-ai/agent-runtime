# Deployment Management

## Overview

**Deployment Management** deploys the product components into a specified Kubernetes namespace from Manager, or undeploys them from a namespace. Each operation is a deployment task. It runs in the background after you submit it, and you can track its progress and logs in the task details.

After a deployment succeeds, the services are registered under **Cluster Management** automatically. Continue in the cluster to configure admission, runtime resources, and Agent bindings.

## Prerequisites

Deployment tasks are run by the Manager service (manager-server) in its own environment, and that environment must meet the conditions in the table below. Manager checks them automatically when you open **Deployments**, open **New Task**, or select **Deploy a new cluster** when creating a cluster under **Cluster Management**.

| Check | Requirement |
| ---- | ---- |
| **Deployment switch** | The environment variable `MANAGER_DEPLOY_ENABLED` of the Manager service is not `false` |
| **Deploy tool directory** | Manager can locate the deploy tool directory, which contains `deploy.sh`. In the official image it is `/app/agent-runtime/deploy/jiuwenswarm-ee`. You can also set it with the environment variable `MANAGER_DEPLOY_TOOL_DIR` |
| **Required commands** | The `PATH` of the Manager service contains `yq`, plus `kubectl` (Kubernetes) or `curl` (OpenShift) |
| **Cluster credentials** | Kubernetes: when the environment variable `MANAGER_DEPLOY_KUBECONFIG` is set, the kubeconfig file it points to must exist. OpenShift: the token file pointed to by the environment variable `MANAGER_DEPLOY_TOKEN` must exist |

When Manager is installed from the official image through the deploy tool, the deploy tool directory and the required commands come with the image. When `MANAGER_DEPLOY_ENABLED` in the deploy tool is `true` (the default), the deploy tool also configures the cluster credentials for Manager while installing it. If your deployment set it to `false`, deploying from Manager is turned off. Change it back to `true` and reinstall the management plane. This switch in the deploy tool is not covered by the automatic check on the page. When you run Manager from source, prepare the items in the table yourself.

When a condition is not met, a banner at the top of the page says "The deployment toolkit is unavailable; only historical tasks can be viewed", followed by the reason after a colon. You cannot start a deployment or an undeploy until the problem is solved. On the **New deployment task** page you can still fill in the parameters, but **Start deployment** then fails with **Save failed** and the same reason. The reason text is shown in Chinese in either UI language. Handle each reason as follows:

| Reason | Cause | What to do |
| ---- | ---- | ---- |
| `部署功能未启用（MANAGER_DEPLOY_ENABLED）` (deploying from Manager is not enabled) | The Manager service was started with the environment variable `MANAGER_DEPLOY_ENABLED=false`. The page also shows **Deployment is disabled by the administrator**, and **New Task** cannot be selected | Remove the environment variable or set it to `true`, then restart the Manager service |
| `部署工具树不可用: <directory>` (deploy tool directory unavailable) | `deploy.sh` is not found under `<directory>` | When running from source, make sure `deploy/jiuwenswarm-ee/deploy.sh` exists in the repository, or point `MANAGER_DEPLOY_TOOL_DIR` to the deploy tool directory, then restart the Manager service. For an image-based installation, reinstall the management plane |
| `缺少依赖命令: <commands>` (required commands missing) | The listed commands are not found in the `PATH` of the Manager service. On Kubernetes the check covers `kubectl` and `yq`. On OpenShift it covers `curl` and `yq` | Install the missing commands in the environment where the Manager service runs, and make sure the service can find them. Restart the Manager service if you changed `PATH` |
| `kubeconfig 不存在: <path>` (kubeconfig not found) | The file pointed to by the environment variable `MANAGER_DEPLOY_KUBECONFIG` does not exist | Make sure the kubeconfig file exists at `<path>` and the Manager service can read it |
| `部署凭证 token 文件不存在: <path>` (credential token file not found) | OpenShift only. No access token is available: `MANAGER_DEPLOY_TOKEN` is not set (the reason then reads `（未配置 MANAGER_DEPLOY_TOKEN）`), or the file it points to does not exist | For a management plane installed with the deploy tool, the tool usually could not obtain a token when it installed Manager. Point `MANAGER_DEPLOY_TOKEN_FILE` in `.env.custom` to a token file, or run `oc login` on the deployment machine first, then run `./deploy.sh up manager` again |

After the problem is solved, open the page again or reload the browser. Manager runs the check again, and you can start a deployment once the banner is gone. **Refresh** in the upper right of the task list only reloads the task list and does not run the check.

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

**Undeploy** and **Unbind** are also available on each cluster card under **Cluster Management**, or in the **Actions** column of the list view. The three entry points cover different scopes:

| Entry point | Product components and PVC data | Cluster record |
| ---- | ---- | ---- |
| **Deployments → New Task** with the action set to **Undeploy** | Deleted | Kept |
| **Undeploy** on a cluster card under **Cluster Management** | An undeploy task is created for the namespace of the cluster and deletes them | Unbound, and the page switches to the details of that task |
| **Unbind** on a cluster card under **Cluster Management** | Untouched. The services in the cluster keep running | Unbound |

> Note: PVC data deleted by either undeploy entry point cannot be recovered. Before you undeploy, check the cluster and the namespace, and make sure the data is backed up or no longer needed.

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
