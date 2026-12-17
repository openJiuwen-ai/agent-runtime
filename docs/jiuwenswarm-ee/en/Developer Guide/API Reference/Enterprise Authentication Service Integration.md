# Enterprise Authentication Service Integration

> This guide uses Keycloak as an example to illustrate federated authentication in JiuwenSwarm Enterprise Edition. Configuration varies by identity provider framework and deployment environment. Before deploying, confirm your integration plan with the JiuwenSwarm development team.

JiuwenSwarm Enterprise Edition supports single sign-on (SSO) with an enterprise identity provider over OpenID Connect (OIDC). This guide uses Keycloak and the authorization code flow with PKCE (S256). After an employee signs in to Keycloak, JiuwenSwarm Identity Center validates the Keycloak access token and issues tokens for the platform session. Administrators assign platform roles and resource permissions in JiuwenSwarm.

## Prerequisites

- Deploy JiuwenSwarm Enterprise Edition and verify that you can reach Manager and the user console at their separate addresses. Have a local administrator account ready to check users and assign permissions after integration. See the [Cluster Deployment Guide](../../Getting%20Started/Cluster%20Deployment%20Guide.md).
- Prepare a Keycloak realm and at least one test user. This guide uses `company` as the realm, `https://sso.example.com/realms/company` as the issuer, and `https://jiuwen.example.com` as the user console address. Replace these values with yours.
- Use HTTPS in production. Both the employee's browser and the environment running Identity Center must be able to reach Keycloak and trust its TLS certificate. The issuer URL must match the `issuer` in the OIDC discovery document.

## Configure Keycloak

### Create an OIDC Client

In the Keycloak Admin Console, select the `company` realm and open **Clients > Create client**. Select **OpenID Connect** as the client type and set **Client ID** to `jiuwenswarm-web`. Configure the following fields. Depending on the Keycloak version, look for these fields under **Settings** or **Advanced**. See [Keycloak OIDC client configuration](https://www.keycloak.org/docs/latest/server_admin/#_oidc_clients).

| Keycloak field | Example value | Purpose |
| --- | --- | --- |
| **Client authentication** | `Off` | Register the browser as a public client that does not need a client secret. |
| **Standard flow** | On | Enable the authorization code flow. |
| **Direct access grants**, **Implicit flow** | Off | Use only the standard authorization code flow in this example. |
| **PKCE method** | `S256` | Require the browser to use S256 for PKCE. |
| **Valid redirect URIs** | `https://jiuwen.example.com/auth/federation/keycloak/callback` | Allow Keycloak to redirect the browser to JiuwenSwarm to finish sign-in. |
| **Valid post logout redirect URIs** | `https://jiuwen.example.com/auth/federation/keycloak/logout-callback` | Allow the browser to return to JiuwenSwarm after Keycloak sign-out. |
| **Web origins** | `https://jiuwen.example.com` | Allow cross-origin browser requests to Keycloak from this origin. Include only the scheme, host, and port in use. |

The `keycloak` segment in each callback URL is the Identity Center connection ID. If you customize `connection_id` in a configuration file, replace this segment in every callback URL. The table shows the user console URLs. To share the connection, register the full sign-in, silent renewal, and sign-out callback URLs for both Manager and the user console on the same client. Use the same connection ID in both sets of URLs and add both origins to **Web origins**.

### Configure the Access Token Audience

1. Go to **Clients > jiuwenswarm-web > Client scopes** and open the dedicated scope `jiuwenswarm-web-dedicated`.
2. Under **Mappers**, select **Configure a new mapper** or **Add mapper > By configuration**, then select **Audience**.
3. Set **Name** to `JiuwenSwarm Audience` and **Included Custom Audience** to `jiuwenswarm`. Turn on **Add to access token**, turn off **Add to ID token**, and save. Identity Center requires the access token's `aud` claim to include this value. See [Keycloak audience mapping](https://www.keycloak.org/docs/latest/server_admin/#_audience_hardcoded).

Under **Client scopes > Evaluate**, select a test user and inspect the generated access token. In this example, `iss` should be `https://sso.example.com/realms/company`, `azp` should be `jiuwenswarm-web`, and `aud` should include `jiuwenswarm`. Inspect claims in a controlled environment. Keep complete tokens out of logs and support tickets.

## Configure JiuwenSwarm Identity Center

We recommend configuring federated authentication with a [JSON file](#customize-connections). When you set `IDENTITY_FEDERATION_CONFIG_FILE`, Identity Center loads connections exclusively from that file and uses each connection’s own `surface` setting.

If you do not specify a JSON file, you can set the following three variables in the deployment tool's `.env.custom` file.

```dotenv
IDENTITY_SSO_SERVER_URL=https://sso.example.com/realms/company
IDENTITY_SSO_LOGIN_CLIENT_ID=jiuwenswarm-web
IDENTITY_SSO_TOKEN_AUDIENCE=jiuwenswarm
```

| Variable | Description |
| --- | --- |
| `IDENTITY_SSO_SERVER_URL` | The Keycloak realm's issuer URL. End the URL at the realm path. Identity Center appends `/.well-known/openid-configuration` to retrieve the discovery document. |
| `IDENTITY_SSO_LOGIN_CLIENT_ID` | The **Client ID** of the Keycloak client. |
| `IDENTITY_SSO_TOKEN_AUDIENCE` | The token audience agreed on with the identity provider. The Keycloak access token's `aud` must include this value. If other services, such as an enterprise egress gateway, also receive the token, it must satisfy their audience checks as well. |

Set all three `IDENTITY_SSO_*` variables together. For both SSO and legacy OIDC, `IDENTITY_FEDERATION_OIDC_SURFACE` defaults to `user` when omitted or empty. Set it to `manager` for Manager only. Other nonempty values fail validation.

Save the file and run `./deploy.sh up manager -n <namespace>` to deploy or update the management suite and pass the variables to the Identity container. See the [Cluster Deployment Guide](../../Getting%20Started/Cluster%20Deployment%20Guide.md) for deployment commands and components.

For an environment-based connection, the connection ID is `keycloak`, the button reads **Sign in with Keycloak**, and employees who sign in join the organization with ID `federated-keycloak`. Local accounts can still sign in with a username and password. Manager and the user console maintain independent sessions.

### Customize Connections

Use `IDENTITY_FEDERATION_CONFIG_FILE` to register multiple realms or customize button labels, target organizations, or claim mappings. Mount the JSON file in the Identity container and set the variable to its path inside the container. The example below omits `surface` to share a connection between Manager and the user console. It keeps the same organization ID as the environment variables.

```json
{
  "connections": [
    {
      "connection_id": "keycloak",
      "name": "Company SSO",
      "flow": "browser_pkce",
      "issuer": "https://sso.example.com/realms/company",
      "client_id": "jiuwenswarm-web",
      "organization_id": "federated-keycloak",
      "access_token_audience": "jiuwenswarm"
    }
  ]
}
```

**Upgrading an existing deployment**

**Environment-based connections remain user-only by default.** To share a connection, use a JSON file and omit `surface`. Keep the existing connection ID, issuer and organization ID. Register callbacks for both entry points and review Manager roles.

Earlier versions treated omitted `surface` in JSON files as user-only. The explicit `"surface": "manager,user"` setting still works. Omit the key to use the new default. An explicit `null` is invalid. For separate `server_code` callbacks, the `redirect_uri` map must include both entry points on a shared connection. To restrict access to one entry point, set `"surface": "user"` or `"surface": "manager"` before upgrading. When consolidating two connections, retain the connection ID, issuer, and organization whose account links you want to keep. Check Manager roles on those accounts. Accounts, permissions, and history from other connection IDs do not merge automatically.

Back up the environment variables, connection file, and client callback settings before upgrading. During a rolling upgrade, older instances do not record the entry point of a pending `server_code` sign-in. New instances reject callbacks for those requests. Restart sign-in after all instances are updated. To roll back, restore the original environment variables, connection file, and callback settings, sign in again, and verify the original platform user ID at each entry point.

- **Account links.** Once employees start using the connection, keep the connection ID, issuer, and target organization stable to preserve existing account links.
- **Private CA.** If Keycloak uses a private CA, specify the CA file inside the container with `ca_bundle` and configure employees' browsers to trust the CA.
- **Silent renewal.** Browser PKCE connections enable silent renewal by default. When enabled, register the full URL ending in `/auth/federation/<connection_id>/silent-callback` under **Valid redirect URIs** in Keycloak for that connection. To disable renewal, set `"automatic_silent_renew": false` for the connection.
- **Renewal failures.** If a network issue interrupts early renewal, the current token remains usable until it expires. If renewal still has not succeeded by then, the user console returns to the sign-in page and displays “Your login authorization has expired. Please sign in again.” The notice disappears when the user clicks the page.

## Verify Sign-In and Permissions

Check that the user console exposes the connection and its browser configuration. The following requests do not require sign-in. Verify that the first response lists `keycloak` and that the second response contains the expected `authority` and `client_id`.

```bash
BASE_URL=https://jiuwen.example.com
curl -fsS "$BASE_URL/idp/v1/auth/federation/connections"
curl -fsS "$BASE_URL/idp/v1/auth/federation/keycloak/configuration"
```

For a shared connection, repeat these requests at the Manager address and verify that both return the same connection ID. Sign in to each entry point with the same Keycloak account. The platform tokens should have the same `sub` and distinct `surface` values of `user` and `manager`.

1. In a private browser window, open `https://jiuwen.example.com/auth` and verify that **Sign in with Keycloak** appears.

   ![Sign in with Keycloak on the JiuwenSwarm user console](../../assets/Developer%20Guide/API%20Reference/Enterprise%20Authentication%20Service%20Integration/keycloak-user-sso-entry.jpg)

2. Select **Sign in with Keycloak**. Verify that the browser opens the Keycloak sign-in page for the `company` realm. Sign in with the test employee account and wait for the browser to return to JiuwenSwarm.

   ![Keycloak sign-in page for the company realm](../../assets/Developer%20Guide/API%20Reference/Enterprise%20Authentication%20Service%20Integration/keycloak-sign-in.png)

3. Sign in to Manager at its separate address with the local administrator account. Under **Identity Center > Users**, verify that the employee account exists. Under **Identity Center > Organizations**, verify that the employee belongs to the configured organization. Identity Center creates the organization on first sign-in if needed. It links each external account using the connection ID, issuer, and subject identifier `sub` so subsequent sign-ins use the same platform account. See [Users](../../Core%20Features/Unified%20Management%20Platform/Identity%20Center/Users.md) and [Organizations](../../Core%20Features/Unified%20Management%20Platform/Identity%20Center/Organizations.md).
4. Keycloak authenticates employees. JiuwenSwarm manages their platform roles. Assign [Roles](../../Core%20Features/Unified%20Management%20Platform/Identity%20Center/Roles.md) according to the employee's responsibilities. For access to Agents in the user console, also check [Cluster Admission](../../Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Cluster%20Admission.md) and the Agent and runtime settings. See [Quick Start](../../Getting%20Started/Quick%20Start.md).
5. Sign out of the user console. Verify that the browser completes Keycloak sign-out and returns to the user console sign-in page. Select the enterprise sign-in button again to check that the browser returns to the Keycloak sign-in page as expected.

## Integration APIs

The user console sign-in page calls the following endpoints in order through the user console address. Replace `{connection_id}` with the connection ID.

| Method and path | Purpose |
| --- | --- |
| `GET /idp/v1/auth/federation/connections` | List enabled enterprise connections. Each entry in `connections` includes the connection ID, display name, and sign-in flow. |
| `GET /idp/v1/auth/federation/{connection_id}/configuration` | Get the browser configuration, including the issuer `authority`, client ID `client_id`, `scope`, and silent renewal setting. |
| `POST /idp/v1/auth/federation/{connection_id}/token-login` | Send the Keycloak access token in `Authorization: Bearer <access_token>`. On success, receive the platform's `access_token`, `refresh_token`, `token_type`, and `expires_in`. |

After exchanging the authorization code with Keycloak, the browser submits the Keycloak access token to `token-login`. Identity Center checks the JWT's RS256 signature against Keycloak's published public keys. It verifies the issuer `iss`, audience `aud`, client identifier `azp`, subject `sub`, and token validity period before issuing platform tokens. Use the user console access token issued by Identity Center for subsequent user console API calls. Manager APIs require a Manager token obtained through a separate sign-in.

## FAQ

| Symptom | What to check |
| --- | --- |
| Only username and password fields appear. | For environment-based connections, check all three `IDENTITY_SSO_*` values and the `IDENTITY_FEDERATION_OIDC_SURFACE` restriction. For connection files, check the mount path and any `surface` restrictions. Confirm registration through `connections`. |
| The configuration request fails or the sign-in button does not open Keycloak. | From the Identity Center environment, check realm discovery, TLS trust, and the issuer. The authorization, token, and public key endpoints must share the issuer's origin. Browser requests to Keycloak must also match **Web origins**. |
| Keycloak rejects a redirect URI. | Compare the authorization request's `redirect_uri` with **Valid redirect URIs**, including the scheme, hostname, port, connection ID, and path. For sign-out errors, check **Valid post logout redirect URIs**. |
| `token-login` returns `401 invalid_external_access_token`. | Verify that you submitted a Keycloak access token. Check its expiration, signature, `iss`, `azp`, and whether `aud` includes the configured audience. Obtain a new token after updating the audience mapper. |
| `token-login` returns `403 disabled`. | An administrator can check whether the platform account is enabled under **Identity Center > Users**. |
| Sign-in succeeds, but the employee cannot access Manager features or use an Agent. | Manager requires separate sign-in and the appropriate platform role. For Agent access, check cluster admission and the Agent and runtime permissions in JiuwenSwarm. |
