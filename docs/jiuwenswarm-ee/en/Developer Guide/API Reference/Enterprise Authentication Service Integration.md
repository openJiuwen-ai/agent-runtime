# Enterprise Authentication Service Integration

> This guide uses Keycloak as an example to illustrate federated authentication in JiuwenSwarm Enterprise Edition. Configuration varies by identity provider framework and deployment environment. Before deploying, confirm your integration plan with the JiuwenSwarm development team.

JiuwenSwarm Enterprise Edition supports single sign-on (SSO) with an enterprise identity provider over OpenID Connect (OIDC). This guide uses Keycloak and the authorization code flow with PKCE (S256). After an employee signs in to Keycloak, JiuwenSwarm Identity Center validates the Keycloak access token and issues tokens for the platform session. Administrators assign platform roles and resource permissions in JiuwenSwarm.

## Prerequisites

- Deploy JiuwenSwarm Enterprise Edition and verify that you can reach Manager and the user console at their separate addresses. Have a local administrator account ready to check users and assign permissions after integration. See the [Cluster Deployment Guide](../../Getting%20Started/Cluster%20Deployment%20Guide.md).
- Prepare a Keycloak realm and at least one test user. Company A uses the `company` realm with issuer `https://sso.example.com/realms/company`. To include Company B, also prepare the `partner` realm and a test user.
- Replace the example user console address `https://jiuwen.example.com` and Manager address `https://manager.example.com` with the addresses that employees use in their browsers, including any nondefault ports.
- Use HTTPS in production. Both the employee's browser and the environment running Identity Center must be able to reach Keycloak and trust its TLS certificate. The issuer URL must match the `issuer` in the OIDC discovery document.

## Choose a Sign-In Flow

Each connection’s `flow` determines who exchanges the authorization code for tokens at Keycloak. Both flows use the authorization code grant with PKCE (S256). The separate `surface` setting controls where the connection is available.

When you omit `flow` in JSON, the default is **browser_pkce**. We recommend it for new integrations when your organization allows public clients and enterprise access tokens in the browser, and the browser can reach the Keycloak token endpoint directly.

| Flow | When to use it | Benefits | Considerations |
| --- | --- | --- | --- |
| `browser_pkce` | Browsers can exchange codes directly with Keycloak. | No client secret to manage. Supports silent renewal in the browser. | Configure allowed web origins. The browser handles the enterprise access token. |
| `server_code` | Your organization requires a client secret, or browsers can reach the sign-in page but cannot call the token endpoint directly. | Identity Center exchanges the code and keeps the client secret on the server. | Protect and rotate the secret, register Identity Center callbacks, and plan for sign-in without the browser flow’s silent renewal settings. |

## Configure Keycloak

### Create an OIDC Client

In the Keycloak Admin Console, select the `company` realm and open **Clients > Create client**. Select **OpenID Connect** and configure the client for the chosen flow. Field locations vary by version. See [Keycloak OIDC client configuration](https://www.keycloak.org/docs/latest/server_admin/#_oidc_clients).

#### browser_pkce (public client)

Set **Client ID** to `jiuwenswarm-web`. Keycloak redirects the browser to the Web application with an authorization code. The browser exchanges the code and PKCE verifier for tokens and submits the enterprise access token to Identity Center for validation and session creation.

In the Keycloak Admin Console, select the `company` realm and go to **Clients > jiuwenswarm-web > Settings**. Configure the first four rows under **Capability config** and the last three under **Access settings**.

| Keycloak field | Example value | Purpose |
| --- | --- | --- |
| **Client authentication** | `Off` | Register the browser as a public client that does not need a client secret. |
| **Standard flow** | On | Enable the authorization code flow. |
| **Direct access grants**, **Implicit flow** | Off | Use only the standard authorization code flow in this example. |
| **PKCE method** | `S256` | Require the browser to generate an S256 code challenge for Keycloak to verify during token exchange. |
| **Valid redirect URIs** | See all 4 entries below | Allow Keycloak to redirect the browser to JiuwenSwarm to finish sign-in. |
| **Valid post logout redirect URIs** | See all 2 entries below | Allow the browser to return to JiuwenSwarm after Keycloak sign-out. |
| **Web origins** | See all 2 entries below | Allow cross-origin browser requests to Keycloak from this origin. Include only the scheme, host, and port in use. |

Company A uses one connection for both the user console and Manager. The `company-a` segment in the callback URLs must match `connection_id` in the JSON file. Enter each group in the matching field under **Access settings**, one entry per line. Click **Save** when finished.

**Valid redirect URIs** (4 entries)

```text
https://jiuwen.example.com/auth/federation/company-a/callback
https://jiuwen.example.com/auth/federation/company-a/silent-callback
https://manager.example.com/auth/federation/company-a/callback
https://manager.example.com/auth/federation/company-a/silent-callback
```

**Valid post logout redirect URIs** (2 entries)

```text
https://jiuwen.example.com/auth/federation/company-a/logout-callback
https://manager.example.com/auth/federation/company-a/logout-callback
```

**Web origins** (2 entries)

```text
https://jiuwen.example.com
https://manager.example.com
```

#### server_code (confidential client)

Keycloak redirects the browser to the Identity Center callback. Identity Center exchanges the authorization code using the PKCE verifier and client secret, validates the tokens, and redirects the browser back to the original sign-in page. The page redeems a one-time `federation_code` issued by Identity Center for platform tokens.

1. Set **Client ID** to `jiuwenswarm-server`. After creating the client, select the `company` realm in the Keycloak Admin Console and go to **Clients > jiuwenswarm-server > Settings**.
2. Under **Capability config**, enable **Client authentication** and **Standard flow**, disable **Direct access grants** and **Implicit flow**, and set **PKCE method** to `S256`. Click **Save**.
3. On the client’s **Credentials** tab, copy **Client secret** into `client_secret` in the Identity Center JSON file. Check that the issuer’s discovery document lists `client_secret_post` in `token_endpoint_auth_methods_supported`.
4. Return to **Settings > Access settings**. Under **Valid redirect URIs**, add the following two Identity Center callback URLs as separate entries and click **Save**. Keep `/idp/v1/` in each path. The URLs must match `redirect_uri.user` and `redirect_uri.manager` in the JSON file, respectively.

```text
https://jiuwen.example.com/idp/v1/auth/federation/company-a/callback
https://manager.example.com/idp/v1/auth/federation/company-a/callback
```

### Configure the Access Token Audience

Both flows require an audience. The steps below use `jiuwenswarm-web`. For `server_code`, configure the mapper in the dedicated scope of `jiuwenswarm-server` and verify that `azp` is `jiuwenswarm-server`.

1. Go to **Clients > jiuwenswarm-web > Client scopes** and open the dedicated scope `jiuwenswarm-web-dedicated`.
2. Under **Mappers**, select **Configure a new mapper** or **Add mapper > By configuration**, then select **Audience**.
3. Set **Name** to `JiuwenSwarm Audience` and **Included Custom Audience** to `jiuwenswarm`. Turn on **Add to access token**, turn off **Add to ID token**, and save. Identity Center requires the access token's `aud` claim to include this value. See [Keycloak audience mapping](https://www.keycloak.org/docs/latest/server_admin/#_audience_hardcoded).

Under **Client scopes > Evaluate**, select a test user and inspect the generated access token. In this example, `iss` should be `https://sso.example.com/realms/company`, `azp` should be `jiuwenswarm-web`, and `aud` should include `jiuwenswarm`. Inspect claims in a controlled environment. Keep complete tokens out of logs and support tickets.

For Company B in the `browser_pkce` example, create a separate client in the `partner` realm with the same audience. This example reuses the client ID `jiuwenswarm-web` in that realm. Register only the three user console callback URLs, replacing `company-a` with `company-b`. Set **Web origins** to `https://jiuwen.example.com` only.

## Configure JiuwenSwarm Identity Center

Configure federated authentication in a JSON file. Mount the file in the Identity container and set `IDENTITY_FEDERATION_CONFIG_FILE` in the deployment tool’s `.env.custom` to the file path inside the container.

### Customize Connections

Choose one flow per connection. Use either example as a standalone file. Define `company-a` only once per file.

#### browser_pkce example (default)

In this example, Company A uses one connection for both the user console and Manager. Company B offers sign-in only in the user console. To configure only Company A, keep just the first entry in `connections`.

```json
{
  "connections": [
    {
      "connection_id": "company-a",
      "name": "your Company A account",
      "flow": "browser_pkce",
      "surface": "manager,user",
      "issuer": "https://sso.example.com/realms/company",
      "client_id": "jiuwenswarm-web",
      "organization_id": "company-employees",
      "access_token_audience": "jiuwenswarm"
    },
    {
      "connection_id": "company-b",
      "name": "your Company B account",
      "flow": "browser_pkce",
      "surface": "user",
      "issuer": "https://sso.example.com/realms/partner",
      "client_id": "jiuwenswarm-web",
      "organization_id": "partner-employees",
      "access_token_audience": "jiuwenswarm"
    }
  ]
}
```

#### server_code example

This example connects only Company A. The two entry points use different domains, so set separate `user` and `manager` callbacks. Replace `REPLACE_WITH_CLIENT_SECRET` with the actual client secret. Restrict read access to the configuration file and keep real secrets out of source control.

```json
{
  "connections": [
    {
      "connection_id": "company-a",
      "name": "your Company A account",
      "flow": "server_code",
      "surface": "manager,user",
      "issuer": "https://sso.example.com/realms/company",
      "client_id": "jiuwenswarm-server",
      "client_secret": "REPLACE_WITH_CLIENT_SECRET",
      "redirect_uri": {
        "user": "https://jiuwen.example.com/idp/v1/auth/federation/company-a/callback",
        "manager": "https://manager.example.com/idp/v1/auth/federation/company-a/callback"
      },
      "organization_id": "company-employees",
      "access_token_audience": "jiuwenswarm"
    }
  ]
}
```

For one entry point, `redirect_uri` can be a single full callback URL. If you use an object, its keys must match the enabled entry points exactly. If you omit `surface`, include both `user` and `manager` keys.

**Enterprise access token handoff.** With `server_code`, the client secret stays on the server. The default `handoff_access_token` setting is `true`, so the browser still receives the enterprise access token in the `exchange` response. If your policy prohibits this, confirm that downstream services do not need the token and set `handoff_access_token` to `false`.

### Connection Settings and Deployment

- `name` supplies the text that follows **Sign in with**. For example, `"name": "your Company A account"` produces **Sign in with your Company A account**. To rename the button, change only `name`.
- `connection_id` identifies the connection in JiuwenSwarm and must be unique in the file. `client_id` is the **Client ID** registered in Keycloak.
- `surface` specifies where the connection is available. In JSON, omit this field or set it to `"manager,user"` or `"user, manager"` to share the connection across both entry points. To enable only one entry point, specify `"user"` or `"manager"`. Enabling the Manager entry point does not grant management permissions.
- **Account links.** Once employees start using the connection, keep the connection ID, issuer, and target organization stable to preserve existing account links. To add an entry point, update `surface` on the existing connection and register the callbacks for the new entry point according to the selected flow.
- **Private CA.** If Keycloak uses a private CA, specify the CA file inside the container with `ca_bundle` and configure employees' browsers to trust the CA.
- **Silent renewal.** Browser PKCE connections enable silent renewal by default. When enabled, register the full URL ending in `/auth/federation/<connection_id>/silent-callback` under **Valid redirect URIs** in Keycloak for that connection. To disable renewal, set `"automatic_silent_renew": false` for the connection.
- **Renewal failures.** If a network issue interrupts early renewal, the current token remains usable until it expires. If renewal still has not succeeded by then, the user console returns to the sign-in page and displays “Your login authorization has expired. Please sign in again.” The notice disappears when the user clicks the page.

**Upgrading an existing deployment**

Earlier versions enabled only the user console when a JSON file omitted `surface`. After the upgrade, omitting the field enables both entry points. To restrict access to one entry point, set `"surface": "user"` or `"surface": "manager"` before upgrading. An explicit `null` is invalid.

A single connection configured through environment variables still defaults to the user console only. When migrating to JSON or consolidating two connections, keep the `connection_id`, issuer, and organization ID of the accounts you want to retain. For example, if your connection used `keycloak` and `federated-keycloak`, keep those IDs and use `keycloak` in the callback paths. If both entry points share the connection, register callbacks for both and review Manager roles. Accounts, permissions, and history from other connections do not merge automatically.

Back up the environment variables, connection file, and client callback settings before upgrading. During a rolling upgrade, older instances do not record the entry point of a pending `server_code` sign-in. New instances reject callbacks for those requests. Restart sign-in after all instances are updated. To roll back, restore the original environment variables, connection file, and callback settings, sign in again, and verify the original platform user ID at each entry point.

Save the configuration and run `./deploy.sh up manager -n <namespace>` to deploy or update the management suite. See the [Cluster Deployment Guide](../../Getting%20Started/Cluster%20Deployment%20Guide.md) for deployment commands and components.

Local accounts can still sign in with a username and password. Manager and the user console maintain independent sessions.

## Verify Sign-In and Permissions

These requests do not require sign-in. Use the first two commands to verify each connection and its `flow`. Only run the last two for `browser_pkce` to compare `authority` and `client_id` with the Keycloak configuration.

```bash
USER_URL=https://jiuwen.example.com
MANAGER_URL=https://manager.example.com
curl -fsS "$USER_URL/idp/v1/auth/federation/connections?surface=user"
curl -fsS "$MANAGER_URL/idp/v1/auth/federation/connections?surface=manager"

# browser_pkce only
curl -fsS "$USER_URL/idp/v1/auth/federation/company-a/configuration?surface=user"
curl -fsS "$MANAGER_URL/idp/v1/auth/federation/company-a/configuration?surface=manager"
```

- For a shared connection, verify that both entry points return the same `connection_id`. Sign in to each with the same Keycloak account. The two platform access tokens should have the same `sub` and distinct `surface` values of `user` and `manager`.
- With the `server_code` example, both entry points should list only `company-a`. Sign in from each one. Verify that the browser returns to the originating entry point through its own `/idp/v1/auth/federation/company-a/callback` and that `exchange` succeeds.
- The screenshots and steps below use the two-company `browser_pkce` example.

1. In a private window, open the user console at `https://jiuwen.example.com/auth` and Manager at `https://manager.example.com/auth`. The user console should offer **Sign in with your Company A account** and **Sign in with your Company B account**. Manager should offer only **Sign in with your Company A account** for enterprise sign-in.

   ![The user console on the left offers Company A and Company B. Manager on the right offers only Company A.](../../assets/Developer%20Guide/API%20Reference/Enterprise%20Authentication%20Service%20Integration/enterprise-login-entries.png)

2. In the user console, select **Sign in with your Company A account**. Verify that the browser opens the Keycloak sign-in page for the `company` realm. Sign in with the test employee account and wait for the browser to return to JiuwenSwarm.

   ![Keycloak sign-in page for the company realm](../../assets/Developer%20Guide/API%20Reference/Enterprise%20Authentication%20Service%20Integration/keycloak-sign-in.png)

3. Sign in to Manager at its separate address with the local administrator account. Under **Identity Center > Users**, verify that the employee account exists. Under **Identity Center > Organizations**, verify that the employee belongs to the configured organization. Identity Center creates the organization on first sign-in if needed. It links each external account using the connection ID, issuer, and subject identifier `sub` so subsequent sign-ins use the same platform account. See [Users](../../Core%20Features/Unified%20Management%20Platform/Identity%20Center/Users.md) and [Organizations](../../Core%20Features/Unified%20Management%20Platform/Identity%20Center/Organizations.md).
4. Keycloak authenticates employees. JiuwenSwarm manages their platform roles. Assign [Roles](../../Core%20Features/Unified%20Management%20Platform/Identity%20Center/Roles.md) according to the employee's responsibilities. In a new private window, sign in to Manager with the same employee account. Verify that the user ID is unchanged and that the user list contains no duplicate record. For access to Agents in the user console, also check [Cluster Admission](../../Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Cluster%20Admission.md) and the Agent and runtime settings. See [Quick Start](../../Getting%20Started/Quick%20Start.md).
5. Sign out of the user console. Verify that the browser completes Keycloak sign-out and returns to the user console sign-in page. Select the enterprise sign-in button again to check that the browser returns to the Keycloak sign-in page as expected.

## Integration APIs

Both entry points query `connections` first, then use the endpoints for the returned `flow`. Replace `{connection_id}` with the configured connection ID. Requests from the sign-in page specify `?surface=user` for the user console or `?surface=manager` for Manager. Use `"manager,user"` only in the connection configuration. Keycloak redirects to the registered callback URL.

| Flow | Method and path | Purpose |
| --- | --- | --- |
| Both | `GET /idp/v1/auth/federation/connections` | List enabled enterprise connections. Each entry in `connections` includes the connection ID, display name, and sign-in flow. |
| `browser_pkce` | `GET /idp/v1/auth/federation/{connection_id}/configuration` | Get the browser configuration, including the issuer `authority`, client ID `client_id`, `scope`, and silent renewal setting. |
| `browser_pkce` | `POST /idp/v1/auth/federation/{connection_id}/token-login` | Send the Keycloak access token in `Authorization: Bearer <access_token>`. On success, receive the platform's `access_token`, `refresh_token`, `token_type`, and `expires_in`. |
| `server_code` | `GET /idp/v1/auth/federation/{connection_id}/login` | Start sign-in and redirect the browser to Keycloak. |
| `server_code` | `GET /idp/v1/auth/federation/{connection_id}/callback` | Identity Center receives the Keycloak callback, verifies the login request, and exchanges the authorization code. |
| `server_code` | `POST /idp/v1/auth/federation/exchange` | The page submits the one-time login code as `code` to obtain platform tokens for the current entry point. |

With `browser_pkce`, the browser submits the enterprise access token to `token-login`. With `server_code`, Identity Center obtains the tokens directly from Keycloak. Identity Center checks the JWT's RS256 signature against Keycloak's published public keys. It verifies the issuer `iss`, audience `aud`, client identifier `azp`, subject `sub`, and token validity period before issuing platform tokens. Use the user console access token issued by Identity Center for subsequent user console API calls. Manager APIs require a Manager token obtained through a separate sign-in.

## FAQ

| Symptom | What to check |
| --- | --- |
| An expected enterprise sign-in button is missing. | Check that the JSON file is mounted in the Identity container, `IDENTITY_FEDERATION_CONFIG_FILE` points to it, and `surface` includes the current entry point. Verify registration through the `connections` endpoint at that entry point. |
| One employee has two platform accounts after signing in to both entry points. | Check that both entry points use the same connection, issuer, and `sub`. Renaming the button leaves account links unchanged. Existing duplicate accounts require separate handling. |
| The configuration request fails or the sign-in button does not open Keycloak. | From the Identity Center environment, check realm discovery, TLS trust, and the issuer. The authorization, token, and public key endpoints must share the issuer's origin. For `browser_pkce`, browser requests to Keycloak must also match **Web origins**. |
| Sign-in fails after a `server_code` callback. | Check the `redirect_uri` for this entry point, the client secret, and support for `client_secret_post`. Verify that login, callback, and `exchange` use the same entry point and that the browser retains the login cookie. |
| Keycloak rejects a redirect URI. | Compare the authorization request's `redirect_uri` with **Valid redirect URIs**, including the scheme, hostname, port, connection ID, and path. For sign-out errors, check **Valid post logout redirect URIs**. |
| `token-login` returns `401 invalid_external_access_token`. | Verify that you submitted a Keycloak access token. Check its expiration, signature, `iss`, `azp`, and whether `aud` includes the configured audience. Obtain a new token after updating the audience mapper. |
| `token-login` returns `403 disabled`. | An administrator can check whether the platform account is enabled under **Identity Center > Users**. |
| Sign-in succeeds, but the employee cannot access Manager features or use an Agent. | Manager requires separate sign-in and the appropriate platform role. For Agent access, check cluster admission and the Agent and runtime permissions in JiuwenSwarm. |
