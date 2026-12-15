# End-to-End Security

## Overview

JiuwenSwarm Enterprise Edition uses **mutual TLS (mTLS) and certificate binding** to protect internal HTTP requests and server-sent events (SSE) for conversations, session routing, and configuration updates. With mTLS enabled, each service verifies the other service's identity using certificates. The receiving service then checks whether the caller's role and the active binding permit access to the requested API.

When a user sends a message, the user console backend (Web Server) looks up the Gateway address for the selected cluster and forwards the request using its `web-server` certificate. Gateway validates the user session, checks cluster admission, and asks Runtime to route the session. Runtime returns the HTTPS endpoint for AgentServer and the binding information. Gateway verifies the binding and calls AgentServer directly. The reply streams back to the browser over SSE through Gateway and the user console backend.

### Protected Connections

| Connection | Caller certificate role | Protected operations |
| --- | --- | --- |
| User console backend → Gateway | `web-server` | Forward requests for sessions, messages, files, and sharing, and receive streaming replies. |
| Management backend (Manager) → Gateway | `manager` | Send configuration updates for templates, cluster resources, and quotas. |
| Manager → Runtime | `manager` | Synchronize Runtime configuration. |
| Gateway → Runtime | `gateway` | Route sessions, send keepalives, clean up sessions, refresh configuration, and rebind sessions. |
| Gateway → AgentServer | `gateway` | Send session requests and receive streaming responses over SSE. |
| Runtime → AgentServer | `runtime` | Check AgentServer health. |

The user console backend and Manager both connect to Gateway on port `19000`. Gateway checks the caller's role for each API. User console APIs require the `web-server` certificate. Management configuration APIs require the `manager` certificate.

**Configure HTTPS for browser access separately from internal mTLS.** Users access the user console over HTTPS without installing internal service certificates. The role certificates listed above do not apply to requests from the user console frontend to its backend, sign-in requests to Identity Center, or approval requests forwarded to Manager. For browser certificates, enterprise sign-in, and user access, see the [Cluster Deployment Guide](../Getting%20Started/Cluster%20Deployment%20Guide.md), [Enterprise Authentication Service Integration](../Developer%20Guide/API%20Reference/Enterprise%20Authentication%20Service%20Integration.md), and [Cluster Admission](Unified%20Management%20Platform/Cluster%20Management/Cluster%20Admission.md), respectively.

### Certificate and Binding Verification

1. **When a connection opens**, both services use TLS 1.2 or later. The client verifies the certificate chain and validity period, checks that the destination matches a subject alternative name (SAN) on the server certificate, and verifies the certificate's SHA-256 fingerprint before sending an application request. The server reads the client certificate from the TLS connection and checks that its fingerprint belongs to a role allowed to call the API.
2. **When a service forwards an application request**, it sends the binding ID (`X-Jiuwenswarm-Mtls-Binding-Id`) and binding epoch (`X-Jiuwenswarm-Mtls-Binding-Epoch`). The epoch identifies the current version of the binding. The user console backend overwrites any incoming values for these headers with its local binding values before forwarding the request to Gateway. Users do not need to set either header.
3. **When Runtime returns a session route**, Gateway compares the deployment ID, binding ID, and binding epoch with its local records. Gateway rejects the route if any value differs.
4. **While a response streams**, Gateway and AgentServer continue to check the binding. They stop sending data if the binding becomes invalid or they no longer trust the peer certificate.

## Workflow

1. Check the Runtime deployment mode, database settings, and cluster DNS configuration.
2. Enable mTLS in the deployment tool's `.env.custom` file and deploy the runtime, user console, and management components.
3. Register the cluster in Manager, verify the binding for that cluster, and synchronize the configuration.
4. Check the certificates and health endpoints. Start a session with an authorized account and verify that the reply streams to the browser.

## Deployment Configuration

### Prerequisites

- Use the Enterprise Edition deployment tool and matching component images. The tool requires `jq`, `yq`, and permission to read and create Secrets in the target namespace. When you run the tool outside the cluster, it also needs a local Docker daemon to run the certificate utility in the Runtime image.
- Verify that the deployment environment can reach a writable database endpoint. For MySQL or MariaDB, use separate databases for Gateway and Runtime. For PostgreSQL, you can also use separate schemas in the same database. If the deployment node cannot reach the database through its cluster service address, set `LINK_DB_CONNECT_HOST` in `.env.custom` to a database host that the certificate utility can reach.
- Check the cluster DNS domain. The default is `cluster.local`. If your cluster uses a different domain, set `AGENT_RUNTIME_LINK_MTLS_CLUSTER_DOMAIN` before the first deployment. The deployment tool uses this domain in service certificates, and Runtime uses it to construct AgentServer URLs.

### Enable mTLS for Internal Connections

The deployment tool sets `JIUWENSWARM_LINK_MTLS_MODE` to `off` by default, which disables mutual authentication on internal connections. To enable mTLS, set the following values in `.env.custom` in the deployment tool directory.

```ini
AGENT_RUNTIME_DEPLOY_MODE=full
JIUWENSWARM_LINK_MTLS_MODE=enforce
```

The deployment tool accepts only `off` and `enforce` for `JIUWENSWARM_LINK_MTLS_MODE`. **Only the `full` Runtime deployment mode supports `enforce`.** In this mode, Runtime creates AgentServer Pods on demand and mounts their certificates. The `routing` mode starts AgentServer in advance, and the `off` mode omits Runtime. Neither supports `enforce`.

This example deploys all components in the same Kubernetes namespace. After deploying the infrastructure services, run the following commands from the deployment tool directory. Replace `example-app` with your namespace. For details about infrastructure services and startup order, see the [Cluster Deployment Guide](../Getting%20Started/Cluster%20Deployment%20Guide.md).

```bash
# Deploy the runtime components, including Runtime and Gateway
./deploy.sh up -n example-app

# Deploy the user console and management components, including Web Server and Manager
./deploy.sh up manager -n example-app
```

On the first deployment, the tool issues a certificate for each of the five roles, saves the binding information, and creates a Secret for each role. With `--render-only`, the tool renders manifests and their Secret references. It does not issue certificates, write to the databases, or create Secrets.

### Verify the Cluster Binding

Manager uses the cluster ID (`cluster_id`) to look up the binding in `instance_link_binding`. When sending configuration updates, Manager uses the target endpoints, certificate fingerprints, trust bundle, and binding information from that record.

- **Clusters deployed together with Manager.** On the first configuration sync, Manager automatically registers the binding if the cluster has no binding record and both the Gateway and Runtime endpoints match the local certificate profile. The default endpoints are `jiuwenswarm-gateway:19000` and `jiuwenswarm-agent-runtime:8091`. Service DNS aliases in the same namespace also match, such as `jiuwenswarm-gateway.example-app.svc.cluster.local:19000`.
- **Independently deployed clusters.** First verify that the target services trust the Manager certificate and that Manager can verify their certificates. As an administrator, call `PUT /api/v1/instances/{cluster_id}/link-binding` to register the binding ID, epoch, target endpoints, and trust bundle reference. Include the certificate fingerprints for Manager, Gateway, Runtime, and AgentServer. The user console backend connects to Gateway using its own mounted certificate and binding information. You do not need to register the `web-server` fingerprint through this API.

In the binding request, enter each endpoint as `host:port` matching the cluster configuration. Omit paths and query strings. Managed service addresses and their DNS aliases in the same namespace automatically use HTTPS. For other external addresses, specify `https://` explicitly in the cluster configuration and verify that the certificate SAN and fingerprint match the target.

As an administrator, call `GET /api/v1/instances/{cluster_id}/link-binding` to confirm that the status is `bound` and check the target endpoints and binding epoch. For request fields and examples, see sections 4.8–4.10 of the [Manager API Reference (Chinese)](../../zh/开发文档/接口文档/管理面接口文档.md#48-建立-link-binding).

## Verify the Deployment

### Check Certificates and Services

Look for `Link mTLS certificate material and database binding are ready` in the deployment logs. Then run the following commands to check the Secrets for all five roles and the headless Service for AgentServer.

```bash
kubectl -n example-app get secret jiuwenswarm-link-web-server jiuwenswarm-link-manager \
  jiuwenswarm-link-gateway jiuwenswarm-link-runtime jiuwenswarm-link-agentserver
kubectl -n example-app get service jiuwenswarm-agentserver-headless
```

### Test Internal HTTPS Connections

This example tests two connections, from the user console backend to Gateway and from Gateway to Runtime. The commands use the default Deployment and container names and the certificates already mounted in the containers. You do not need to export private keys.

```bash
check_jiuwenswarm_link() {
  kubectl -n example-app exec -i "deployment/jiuwenswarm-$1" -c "$1" -- python3 - "$1" "$2" "$3" <<'PY'
import asyncio
import sys
import httpx
from openjiuwen_runtime.foundation.security.link_profile import load_service_identity

async def main():
    caller, target, path = sys.argv[1:]
    identity = load_service_identity(caller)
    url = identity.endpoint(f"link://{target}{path}", role=target)
    async with httpx.AsyncClient(
        trust_env=False, timeout=5, **identity.client_kwargs(role=target)
    ) as client:
        response = await client.get(url)
        response.raise_for_status()
        print(caller, "->", target, response.status_code)

asyncio.run(main())
PY
}

check_jiuwenswarm_link web-server gateway /api/health
check_jiuwenswarm_link gateway runtime /healthz
```

The output should include `web-server -> gateway 200` and `gateway -> runtime 200`. Both health endpoints check the client certificate and role without requiring the binding headers used by application requests. Also verify configuration delivery and a live conversation as described below.

### Verify Configuration Sync and Test a Conversation

1. Register the cluster in Manager and send the configuration. Verify that both Gateway and Runtime report a successful configuration sync. See [Create a Cluster](../Getting%20Started/Quick%20Start.md#5-create-a-cluster) in Quick Start.
2. Sign in to the user console with an authorized account and select an Agent in the target cluster. Go to **Tasks → New task** and send a message. Verify that the reply streams to the browser and finishes normally. See [Sessions](User%20Guide/Sessions.md).
3. Check that the new AgentServer Pod references `jiuwenswarm-link-agentserver`. In a default deployment, Runtime returns an endpoint in the format `https://<pod-name>.jiuwenswarm-agentserver-headless.<namespace>.svc.<cluster-dns-domain>:<port>`. Gateway uses this DNS name to verify the certificate.

## Certificate Storage and Maintenance

| Location | Contents |
| --- | --- |
| `link_binding_state` in the Gateway database | Binding records and recoverable certificate material for all five roles, including their private keys. |
| `link_binding_state` in the Runtime database | Public binding state, certificate fingerprints, and a reference to the AgentServer Secret. |
| Kubernetes Secrets | One Secret per role, each containing `ca.crt`, `tls.crt`, `tls.key`, and `profile.json`. |
| `instance_link_binding` in the Manager database | The binding for each cluster, target endpoints, certificate fingerprints, and trust bundle references. |

- **Certificate reuse and recovery.** Certificates are valid for ten calendar years from issuance. The deployment tool discards the private key of the issuing certificate authority (CA) after issuance. If the Gateway database contains complete, valid certificate material and the service addresses and DNS names still match, the tool reuses the certificates and binding on redeployment and restores any missing Secrets. The expiration dates stay the same.
- **AgentServer certificate mounts.** AgentServer replicas that share a binding use the same role certificate. Runtime mounts the certificate material as read-only in the main container and keeps it out of application sidecars. If the main container runs as a non-root user or the Pod sets `fsGroup`, the `link-material-init` container first creates a private copy. In this case, you can set `AGENT_RUNTIME_LINK_MTLS_SYNC_SIDECAR=on` to enable the `link-material-sync` sidecar, which is off by default. Certificate or binding changes still require a coordinated restart after the files synchronize.
- **Backups and certificate rotation.** Restrict access to the Gateway database, backups, and Secrets. When troubleshooting, record only public information such as status codes, fingerprints, and expiration dates. If a certificate is nearing expiration, a private key is compromised, or a binding changes, coordinate certificate rotation, trust updates, and component restarts during a maintenance window. If Manager returns `rotation_required=true` when you remove a binding, rotate the certificates and restart the runtime components to invalidate the previous identity.

## FAQ

| Symptom | What to check |
| --- | --- |
| Which Secret should I check for a certificate error in the user console? | For browser access, check the HTTPS certificate in `jiuwenswarm-web-tls`. The user console backend identifies itself to Gateway with the client certificate in `jiuwenswarm-link-web-server`. |
| Deployment reports `Link mTLS preparation failed`. | Check that the deployment environment can reach the Gateway and Runtime databases and that the database accounts can initialize the databases and tables. Verify that the existing certificate material is complete and valid. If a Secret conflicts with the database, preserve both copies while you check the backups and the source of the binding. |
| The TLS handshake fails before the client receives an HTTP status code. | Check that the caller has the correct client certificate mounted. Verify both certificates' validity periods, the CA trust chain, and whether the target address matches a SAN on the server certificate. |
| Sign-in succeeds, but sending a message returns `502`. | For `gateway link binding unavailable`, check the Gateway address for the selected cluster and the binding configuration on the user console backend. For `upstream unavailable`, check the Gateway service, DNS resolution, certificate validity, and the trust chain. |
| Manager returns `409` when registering a binding. | Check that the binding endpoints match the cluster configuration. Check whether the cluster already has a different active binding or another cluster already uses the same Gateway or Runtime endpoint. |
| An API returns `403` with `LINK_BINDING_MISMATCH`. | Check the caller's certificate role and fingerprint, the binding ID, and the epoch. If the response omits this code and says that the user or Agent was denied access, check the account, cluster admission, and resource permissions. |
| Health checks pass, but a session cannot resume or a streaming reply stops early. | Check that the AgentServer for the session is available, that the Pod DNS name matches the certificate, and that the certificate and binding remained valid throughout the response. |
