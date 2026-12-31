# Quick Start

This guide covers the shortest path from environment preparation to your first conversation in JiuwenSwarm Enterprise Edition: deploy the environment, complete the required configuration in Manager, and let the first member send the first message in the conversation UI.

## Quick Deployment

### Environment Preparation

Before installation, ensure the following requirements are met:

- Hardware: At least one compute node is enough to run. For the whole cluster, the minimum recommended resources are 4 CPU cores and 8 GB physical memory; 8 CPU cores and 16 GB physical memory are preferred. On multi-node setups, CPU architectures must match—all AMD64 or all ARM64.
- Operating system: Linux (Ubuntu 20.04 recommended)
- Runtime: A Kubernetes cluster must already be available. See the official guide: https://kubernetes.io/docs/setup/

### Preinstalled Software

| Tool | Version requirement | How to verify | Purpose |
|---|---|---|---|
| kubectl | Compatible with the cluster version | `kubectl get nodes` shows all nodes Ready | Cluster access |
| yq | mikefarah/yq v4+ (Go version) | `yq --version` | Render and edit YAML manifests |
| jq | No hard version requirement | `which jq` | Parse JSON |

> **Note**: For OpenShift clusters, also install an `oc` client that matches the OpenShift cluster major version. Use `oc version` to compare client and cluster versions, and use `oc` to log in to the cluster.

### Download the Deployment Toolkit

Get the deployment toolkit download URL `<download_url>` from the official site, and choose the package that matches the deployment node's CPU architecture (check with `uname -m`). For example, for version 0.0.12g:

| CPU architecture | Example download URL |
| -------- | ------------ |
| x86_64（amd64） | `https://openjiuwen-ci.obs.cn-north-4.myhuaweicloud.com/jiuwenswarm/JiuwenSwarm/JiuwenSwarm_DeployTool_OCP_0.0.12g_amd64.zip` |
| aarch64（arm64） | `https://openjiuwen-ci.obs.cn-north-4.myhuaweicloud.com/jiuwenswarm/JiuwenSwarm/JiuwenSwarm_DeployTool_OCP_0.0.12g_arm64.zip` |

On the deployment node, download the toolkit:

```
wget <download_url>
```

Unzip:

```
unzip <deploy-toolkit>.zip
```

Enter the extracted directory:

```
cd <deploy-toolkit-directory>
```

> Note: Run all subsequent deployment and operations commands from this extracted toolkit directory.

### Start Services

> Note: The default administrator account is `admin`, and the password is `admin`. Change the password immediately after the first sign-in: **Identity Center → Users** → find `admin` → **Edit** → fill in **Reset password** → **Save**.

**Install base services before deploying product components** (NFS storage, database, and object storage). Otherwise product components will fail to start because of missing dependencies:

```
./deploy.sh up nfs        # NFS storage (adapts to the deployment platform; see notes below)
./deploy.sh up mariadb    # Database (choose one: mariadb / mysql / postgresql; default MariaDB)
./deploy.sh up minio      # Object storage
```

For base service deployment guidance, see [Cluster Deployment Guide §2](Cluster Deployment Guide.md#2-deploy-base-servicesnfs-storage--database--object-storage).

Start Manager and the user console. `-n` specifies the namespace:

```
./deploy.sh up manager -n <namespace>
```

Start runtime-plane services (Gateway and Runtime by default):

```
./deploy.sh up -n <namespace>
```

After deployment, check the external ports for Manager and the user console:

```
kubectl get svc -n <namespace>
```

![View Manager and user console ports](../assets/Getting%20Started/Quick%20Start/gs-00-service-ports.png)

- Manager URL: `http://<server-address>:<manager-NodePort>`.
![Manager sign-in page](../assets/Getting%20Started/Quick%20Start/gs-00-admin-login.png)

- User console URL: `https://<server-address>:<user-console-NodePort>`.
![User console sign-in](../assets/Getting%20Started/Quick%20Start/gs-12-login.png)



## Manager Configuration

Sign in to Manager with the administrator account, then complete the following steps in order.

### 1. Create a User

Go to **Identity Center → Users**, click **+ New User**, and enter a user ID (for login), display name, and password. This account is used later to sign in to the conversation UI.

![New user](../assets/Getting%20Started/Quick%20Start/gs-02-new-member.png)

### 2. Create a Model

Go to **Agent Resources → Models**, click **+ New Model**, and fill in the model details.

![New model](../assets/Getting%20Started/Quick%20Start/gs-04-new-model.png)

### 3. Create an Agent Template

Go to **Agent Resources → Agent Templates**, click **+ New Agent Template**, enter a **Template Name**, and select the model you created as the **Default model**.

![Agent template](../assets/Getting%20Started/Quick%20Start/gs-06-agent-template.png)

### 4. Create a Runtime Template

Go to **Runtime Resources → Runtime Templates**. If a default configuration already exists, you can use it directly.

![Runtime template](../assets/Getting%20Started/Quick%20Start/gs-07-runtime-template.png)

If there is no default configuration, manually import the runtime template that the deployment toolkit generates during deployment (file path: `deploy-toolkit-directory/conf/agentserver.json`).

![Runtime template location](../assets/Getting%20Started/Quick%20Start/gs-06-template-location.png)


### 5. Create a Cluster

Go to **Cluster Management**, click **+ Create cluster**, and follow the guided setup.

1) Connect services: choose **Connect existing services**, enter the cluster name and the namespace used for the actual deployment, then click **Save and check connections** to continue.

![Register cluster](../assets/Getting%20Started/Quick%20Start/gs-08-new-cluster.png)

2) Configure cluster admission: click **Choose users or organizations**, select the user you created earlier, click **Add to admission list**, then click **Save and configure Agent resources**.

![Cluster admission](../assets/Getting%20Started/Quick%20Start/gs-09-admission.png)

3) Configure Agent resources: select the Agent template you configured earlier, then click **Save and configure runtime resources**.

  ![Cluster Agent configuration](../assets/Getting%20Started/Quick%20Start/gs-10-cluster-agent.png)

4) Configure runtime resources: select the runtime template you configured earlier, then click **Save and check/deploy config**.

  ![Cluster runtime configuration](../assets/Getting%20Started/Quick%20Start/gs-11-cluster-runtime.png)

5) Check and deploy config: review the current cluster configuration status and component connectivity, then click **Deploy config** at the bottom right to push the current configuration to the cluster, or click **Return to workspace**.

 ![Check and deploy config](../assets/Getting%20Started/Quick%20Start/gs-08-cluster-status.png)

6) In the configuration workspace, you can continue editing cluster settings as needed.

 ![Configuration workspace](../assets/Getting%20Started/Quick%20Start/gs-08-cluster-config-console.png)


## User Console Conversation

The user console **must be accessed over HTTPS**. Open the separate user console entry `https://<server-address>:<user-console-NodePort>/auth`, and sign in with the member account you created earlier. Click **Tasks → New task**, type a question in the input box and send it. When you receive a reply, your first conversation is complete.

![Conversation UI](../assets/Getting%20Started/Quick%20Start/gs-12-chat.png)

## FAQ

**How do I verify that the environment is ready?**

```
# Check the operating system
uname -s

# Check CPU architecture
uname -m

# Check CPU core count
nproc

# Check total memory size (GB)
free -g | grep Mem | awk '{print $2}'

# Verify Kubernetes node readiness
kubectl get nodes
```

**After sign-in, I see "The current account has no available Agent context combination"**

Check these three conditions one by one: 1. Whether the member or their organization is on the cluster admission list, not expired, and not denied; 2. Whether the Agent authorization scope covers that member; 3. Whether the runtime authorization scope covers that member.

**Cluster registration fails with "gateway health check failed"**

Manager cannot reach the Gateway address you entered. Confirm that the cluster is deployed, that the address matches the actual deployment, and that the Manager backend can reach that address.
