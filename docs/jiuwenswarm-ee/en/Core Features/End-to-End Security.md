# End-to-End Security

## Overview

JiuwenSwarm Enterprise Edition uses mutual TLS (mTLS) and certificate binding to protect HTTP traffic and server-sent events (SSE) between managed components. It verifies the identity of each service and checks whether that identity can use the requested API under the specified binding.

During the TLS handshake, the client verifies the server's certificate chain and validity period, checks the destination against the certificate's subject alternative names (SANs), and matches the certificate fingerprint against the expected fingerprint. The server requires a client certificate and reads it directly from the TLS connection. For each API, the server checks the service role associated with the fingerprint, followed by the binding ID and epoch in the request. Even if the same certificate authority (CA) issues certificates to two services, each service can call only the APIs allowed by its role and binding.

### Coverage

| Connection | Caller certificate role | Protected operations |
| --- | --- | --- |
| Manager → Gateway | `manager` | Deliver Gateway configuration. |
| Manager → Runtime | `manager` | Synchronize Runtime configuration. |
| Gateway → Runtime | `gateway` | Route sessions, send keepalives, clean up sessions, refresh configuration, and rebind sessions. |
| Gateway → AgentServer | `gateway` | Send internal HTTP requests to AgentServer and receive streaming responses over SSE. |

When Runtime creates an AgentServer on demand, it mounts the certificate material for the `agentserver` role in the main container and returns an HTTPS endpoint whose Pod DNS name matches the certificate's SAN. AgentServer replicas within a binding share the role certificate. Gateway, Runtime, AgentServer, and Manager each use a separate private key for their role. During an SSE response, AgentServer continues to check the binding and ends the stream if it detects that the binding is invalid or the certificate fingerprint is no longer trusted.

Separate controls govern HTTPS at the browser entry point, employee authentication, and user access to Agents. See the [Cluster Deployment Guide](../Getting%20Started/Cluster%20Deployment%20Guide.md), [Enterprise Authentication Service Integration](../Developer%20Guide/API%20Reference/Enterprise%20Authentication%20Service%20Integration.md), and [Cluster Admission](Unified%20Management%20Platform/Cluster%20Management/Cluster%20Admission.md), respectively.

## Workflow

1. Prepare the deployment tool and component images from the same release. Verify the databases and service endpoints for Gateway and Runtime.
2. Set `JIUWENSWARM_LINK_MTLS_MODE=enforce` in the deployment tool's `.env.custom` file and update the components in your deployment.
3. The tool issues or restores the role certificates and binding information, then mounts the required material in each component. Manager selects the corresponding binding for each managed instance.
4. Check the deployment logs and internal HTTPS health endpoints. Start a conversation to verify session routing, calls to AgentServer, and streaming responses.

## Deployment Configuration

### Prerequisites

- Use a deployment package and matching images that support mTLS on internal connections. The tool must be able to prepare and mount certificates. Gateway, Runtime, and AgentServer must support TLS listeners and role checks. Manager must support delivering configuration under the binding for each instance. The deployment node needs Docker and access to the databases and target Kubernetes namespace.
- Use a MySQL-compatible database or PostgreSQL supported by the deployment tool. Give Gateway and Runtime separate databases. With PostgreSQL, you can also use separate schemas in the same database. The deployment tool needs a writable database endpoint to store and restore certificate material.
- Confirm the internal service names and ports for Gateway and Runtime and the cluster DNS domain before deployment. Certificate verification uses these names. If an endpoint changes, check the corresponding certificates and binding records.

### Set the Authentication Mode

Set `JIUWENSWARM_LINK_MTLS_MODE` in `.env.custom`. The setting takes effect when you deploy it to the relevant processes.

| Value | Behavior |
| --- | --- |
| `off` (default) | Keep the existing transport and skip certificate generation and storage. |
| `observe` | Check existing local certificate material and continue to use the existing transport. |
| `enforce` | Use HTTPS with TLS 1.2 or later for managed internal connections. Require mutual certificate verification, role checks, and binding checks. Reject requests that fail authentication. |

```ini
JIUWENSWARM_LINK_MTLS_MODE=enforce
```

The deployment tool prepares a certificate, a private key, the public CA certificate, and an internal `profile.json` for each role. It also generates an mTLS deployment ID, binding ID, and binding epoch. The tool manages these values during initial deployment and routine upgrades.

### Deploy or Update Components

This example uses a Kubernetes deployment package that supports internal mTLS. After deploying the infrastructure services, run the following commands in the deployment package directory to update the product components and management suite. Replace `example-app` with your namespace. For infrastructure services and deployment order, see the [Cluster Deployment Guide](../Getting%20Started/Cluster%20Deployment%20Guide.md).

```bash
./deploy.sh up -n example-app
./deploy.sh up manager -n example-app
```

When switching from `off` to `enforce`, update the affected components together during a maintenance window. Gracefully shut down existing AgentServers that do not have certificates mounted so that Runtime can recreate them on demand.

### How Manager Binds Managed Instances

Manager uses the instance ID `cluster_id` to look up a record in `instance_link_binding`. It takes the Gateway and Runtime endpoints, trust bundle, and expected certificate fingerprints from that same record. It sets the `X-Jiuwenswarm-Mtls-Binding-Id` and `X-Jiuwenswarm-Mtls-Binding-Epoch` request headers from `mtls_binding_id` and `mtls_binding_epoch`, respectively.

- **Instances created by the same deployment tool**. If both configured endpoints match the Gateway and Runtime endpoints in the deployment record exactly, Manager registers the binding automatically during the first configuration sync.
- **Independently deployed instances**. First verify that Manager can reach the targets using a certificate chain it trusts. For an instance that is already registered, call `PUT /api/v1/instances/{cluster_id}/link-binding` as an administrator. Register `mtls_gateway_endpoint`, `mtls_runtime_endpoint`, the certificate fingerprints for each role, the binding ID and epoch, and the trust bundle reference `trust_bundle_ref`. Then synchronize the configuration. The endpoints must match the instance's `gateway_host` and `runtime_host` exactly in `host:port` format. Omit credentials, paths, query strings, and fragments.

For request fields and formats, see the [Manager instance link binding API schemas](https://gitcode.com/openJiuwen/agent-runtime/blob/develop/applications/manager/manager_server/src/manager_server/schemas/link_binding_schemas.py).

## Verify the Deployment

1. Look for `mTLS binding ready` in the deployment logs. Initial issuance reports `reused=false`. Redeployment with existing material reports `reused=true`. Reuse preserves the fingerprints, binding epoch, and expiration dates.
2. From the Gateway container, use Gateway's service identity to call the internal health endpoints for Gateway and Runtime. The example uses the default Deployment and container names. Adjust them for your environment. Expect `gateway 200` and `runtime 200`.

   ```bash
   kubectl -n example-app exec deployment/jiuwenswarm-gateway -c gateway -- python -c '
   import asyncio
   import httpx
   from openjiuwen_runtime.foundation.security.link_profile import load_service_identity

   async def main():
       identity = load_service_identity("gateway")
       for role, path in (("gateway", "/api/v1/ready"), ("runtime", "/healthz")):
           url = identity.endpoint(f"link://{role}{path}", role=role)
           async with httpx.AsyncClient(
               trust_env=False, timeout=5, **identity.client_kwargs(role=role)
           ) as client:
               response = await client.get(url)
               response.raise_for_status()
               print(role, response.status_code)

   asyncio.run(main())
   '
   ```

3. Sign in to the user console with an authorized account and start a conversation. Verify that Runtime routes the session, AgentServer runs the task, and the reply streams back. Check that the new AgentServer mounts the expected Secret and that routing uses an HTTPS endpoint with the Pod DNS name. Health endpoints verify TLS and certificate identity. Business APIs also check the caller's role and binding headers. See [Quick Start](../Getting%20Started/Quick%20Start.md) for session setup and access requirements.

## Certificate Storage and Maintenance

| Location | Contents |
| --- | --- |
| `link_binding_state` in the Gateway database | Binding records and the complete set of recoverable role credentials, including private keys. |
| `link_binding_state` in the Runtime database | Public binding state, certificate fingerprints, and the AgentServer Secret reference. |
| Kubernetes Secrets | `jiuwenswarm-link-gateway`, `jiuwenswarm-link-runtime`, `jiuwenswarm-link-agentserver`, and `jiuwenswarm-link-manager` store the material each role needs at runtime. |
| `instance_link_binding` in the Manager database | Mappings from instances in the built-in Manager to mTLS bindings, target certificate fingerprints, and trust bundle references. |

Certificates are initially valid for ten calendar years. When you redeploy with the same databases and managed endpoints, the tool reuses the existing certificates, private keys, and bindings. If a Secret is missing and the database contains a complete set of credentials, the tool can restore the original material. Deployment stops if the database and Secret disagree, a certificate has expired, or a service endpoint has changed. Resolve the reported cause before retrying.

The Gateway database and each role's Secret contain private keys. Restrict access to sensitive database fields, backups, and Secrets. When troubleshooting, record only public information such as status codes, fingerprints, and expiration dates. The tool discards the issuing CA's private key after initial issuance. Plan certificate rotation during a maintenance window. If a certificate is nearing expiration, a private key is compromised, or a binding changes, coordinate certificate reissuance, trust updates, and process restarts. When disabling mTLS, also update the affected components, existing AgentServers, and service endpoints together.

## FAQ

| Symptom | What to check |
| --- | --- |
| The logs do not show `mTLS binding ready`. | Check the version of the tool that ran `up`, the target namespace, and the `enforce` setting in `.env.custom`. Verify that the database is writable and that Gateway and Runtime use separate databases or schemas. |
| The TLS handshake fails or the HTTPS request ends prematurely. | Check the client certificate, CA trust, certificate validity, and whether the endpoint matches a SAN. Without a client certificate, the TLS layer may reject the connection before it returns an HTTP status code. |
| An API returns `403` and `LINK_BINDING_MISMATCH`. | Verify that the peer's certificate fingerprint belongs to a role the API permits. Check that the binding ID, epoch, and destination all come from the same binding record. |
| Health checks pass after switching to `enforce`, but existing conversations fail. | Check whether sessions still point to old AgentServers and whether each target now uses HTTPS with a certificate. Replace old instances according to the maintenance plan and retest the sessions. |
| The tool reports that the database and Secret disagree after an update. | Verify the source of the database and its backups, the current endpoints, and the binding material. Preserve the existing material for comparison and recover from one consistent, valid binding. |
