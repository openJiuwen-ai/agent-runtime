# Container Templates

## Overview

**Container Templates** are container specifications maintained by administrators. A template describes which image a container uses, which ports it exposes, how many resources it gets, and which security identity it runs with. A container template does not run by itself. It must be bound by a [Runtime Template](./Runtime%20Templates.md), and the runtime template must then be bound to a cluster, before it is used to start AgentServer or Sandbox containers.

Container templates serve two purposes:

- **AgentServer main container**: runs the Agent runtime and handles conversations, tool calls, and other workloads.
- **Sandbox SideCar container**: a sandbox container deployed in the same Pod as the main container, providing an isolated code execution environment.

Both kinds are maintained in the same list and referenced by runtime templates through the **Container ID**. For how to bind the main container and SideCars in a runtime template, see [Runtime Templates](./Runtime%20Templates.md).

## Workflow

1. In the left navigation, go to **Runtime Resources → Container Templates** and create container templates. The template for the AgentServer main container must declare a port named `sse` in **ports (JSON array)**.
2. Bind the main container and SideCars in **Runtime Resources → Runtime Templates**.
3. Bind the runtime template to a cluster. The configuration takes effect after it is delivered.
4. When a user session starts, the cluster starts containers according to the templates.

## Manager Configuration

### View Templates

Go to **Runtime Resources → Container Templates**. The list shows the template name (with the template ID underneath), container ID, image, enabled status, references, update time, and actions. Use the search box to find a template by template ID, name, description, container ID, or image. **References** is the number of runtime templates that bind this template. Select it to open the list of runtime templates that reference the template.

![Container Templates list](../../../assets/Core%20Features/Unified%20Management%20Platform/Runtime%20Resources/Container%20Templates/container-template-01-list.png)

### Create a Container Template

Select **New Container Template**, fill in the fields, and select **Save**. The form has six sections: Basic information, Image and container, Startup and environment, Resources and storage, Security settings, and Readiness probe. Fields marked with `*` are required. If a required field is empty or a value is malformed when you save, a message such as "Please fill in Template Name" is shown. Fix it before you save again.

**Basic information** and **Image and container**:

![New Container Template (basic information and image and container)](../../../assets/Core%20Features/Unified%20Management%20Platform/Runtime%20Resources/Container%20Templates/container-template-02-create.png)

| Field | Required | Description |
| ---- | ---- | ---- |
| **Template Name** | Yes | Up to 128 characters |
| **Description** | No | Up to 512 characters |
| **Container ID** | Yes | Business unique key. Runtime templates bind the container through this ID. Up to 100 characters |
| **Container Name** | Yes | Container name inside the Pod. The default is `agent`. Up to 128 characters |
| **Image** | Yes | Container image address. It must be an image that the cluster nodes can pull. Up to 512 characters |
| **Image Pull Policy** | No | `IfNotPresent` (default), `Always`, or `Never` |

**Startup and environment** (optional settings):

![New Container Template (startup and environment)](../../../assets/Core%20Features/Unified%20Management%20Platform/Runtime%20Resources/Container%20Templates/container-template-03-create-2.png)

| Field | Description |
| ---- | ---- |
| **Startup command** | JSON string array, e.g. `["python", "-m", "app"]`. Leave empty to use the image default |
| **Startup arguments** | JSON string array, e.g. `["--port", "8080"]`, passed in the specified order |
| **Restart policy (restartPolicy)** | `Always` (default), `OnFailure`, or `Never`. It only takes effect when a runtime template marks this container as an initContainer (started first). Regular containers follow the pod-level restart policy. `Always` is recommended for a resident self-healing init container |
| **ports (JSON array)** | Container port list in Kubernetes format, e.g. `[{"name":"sse","containerPort":8766}]`. **The AgentServer main container must include a port named `sse`**, which the runtime event stream routing relies on |
| **Environment variables** | `KEY=value`, one entry per line. To retain `valueFrom` references to Secrets, ConfigMaps, or Pod fields, use a JSON array instead |
| **envFrom (JSON array)** | Injects environment variables in bulk from a Secret or ConfigMap, e.g. `[{"secretRef":{"name":"deployment-secret"}}]` |

**Resources and storage** (optional settings) and **Security settings** (advanced settings):

![New Container Template (resources and storage, security settings)](../../../assets/Core%20Features/Unified%20Management%20Platform/Runtime%20Resources/Container%20Templates/container-template-04-create-3.png)

| Section | Field | Description |
| ---- | ---- | ---- |
| Resources and storage | **CPU request / Memory request** | Optional Kubernetes resource quantities, e.g. `100m`, `256Mi` |
| Resources and storage | **CPU limit / Memory limit** | Optional, e.g. `2`, `2Gi`. CPU accepts notations such as `500m`, `2`, and `0.5`. Memory must carry a `Ki/Mi/Gi/K/M/G` unit |
| Resources and storage | **volumeMounts (JSON array)** | Container volume mounts, e.g. `[{"name":"data","mountPath":"/data"}]`. Mount names must match Volumes in **Deployment and storage** of the runtime template. The volumes themselves are defined in the runtime template |
| Resources and storage | **Additional resource fields** | Expand to enter the full resource configuration (JSON object). Use it to retain and edit fields beyond the common ones above. If both are edited, the common controls above take precedence |
| Security settings | **runAsUser (optional) / runAsGroup (optional)** | User and group IDs the container runs as. Integers from 0 to 2147483647 |
| Security settings | **capabilities.add (comma separated)** | Extra Linux capabilities to grant, e.g. `SYS_ADMIN, NET_ADMIN` |
| Security settings | **seccompProfile.type** | `Not set` (default), `RuntimeDefault`, `Unconfined`, or `Localhost` |
| Security settings | **appArmorProfile.type** | `Not set` (default), `RuntimeDefault`, `Unconfined`, or `Localhost` |
| Security settings | **privileged** | When selected, the container runs in privileged mode |
| Security settings | **Additional security fields** | Expand to enter the full security configuration (JSON object). It follows the same rule as Additional resource fields |

**Readiness probe** (optional settings): select **Configure a readiness probe** and fill in the fields below. The probe determines when the container can accept requests.

![New Container Template (readiness probe)](../../../assets/Core%20Features/Unified%20Management%20Platform/Runtime%20Resources/Container%20Templates/container-template-05-create-4.png)

| Field | Description |
| ---- | ---- |
| **Configure a readiness probe** | Expands the probe parameters. Existing probes are retained |
| **Probe type** | `HTTP` (default), `TCP`, or `Custom (exec / gRPC)` |
| **Probe port** | Port number or a declared port name. The default is `8080`. Shown for the HTTP and TCP types |
| **Health check path** | The default is `/health`. Shown for the HTTP type only |
| **Probe initial delay (s)** | Default 5. Integer from 0 to 2147483647 |
| **Probe period (s)** | Default 5. Integer from 1 to 2147483647 |
| **Probe timeout (s)** | Default 3. Integer from 1 to 2147483647 |
| **Additional probe fields** | Expand to enter the full probe configuration (JSON object). It follows the same rule as Additional resource fields |

### Edit, Enable, Disable, and Delete

- **Edit**: select **Edit** in the row and save your changes. If the template is already referenced by a cluster, the change takes effect as the configuration is delivered.
- **Enable / disable**: use the switch in the **Enabled** column. A disabled template cannot be bound by runtime templates any more.
- **Delete**: select **Delete** in the row and confirm. Deletion is rejected while the template is still bound by runtime templates. Unbind it there first.
- **Export / import**: **Export** in the row downloads the template configuration file (JSON). **Import** on the list page imports such a file.

## Notes

- The **ports (JSON array)** of the AgentServer main container must include a port named `sse`. Otherwise the runtime routing cannot establish the event stream connection.
- `privileged` and `capabilities.add` enlarge the container's privileges. Enable them only for templates that truly need them, and prefer a smaller set of permissions.
- The image must be pullable in the target cluster (configure the image registry credentials according to your cluster deployment convention). Otherwise the Pod stays in an image pull failure state.
- volumeMounts can only reference volumes defined in Volumes of the runtime template. A volume in the runtime template that is not mounted by any container cannot be saved either.
