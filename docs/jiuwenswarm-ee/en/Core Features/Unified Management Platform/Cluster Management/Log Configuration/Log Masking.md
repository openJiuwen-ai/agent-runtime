# Log Masking


## Overview

**Log masking** replaces sensitive content with a mask (or a mask plus a fingerprint) according to regex rules when the runtime writes logs. This reduces the risk of API keys, passwords, phone numbers, ID numbers, and similar secrets ending up in log files.

Administrators maintain rules per cluster in Manager. After save, rules are delivered to the gateway and take effect with the runtime configuration. When a cluster is created, the system seeds a set of **builtin** rules. You can also add **custom** rules as needed.

Typical uses:

- Mask personal data in logs such as email addresses, mobile numbers, and ID card numbers.
- Mask sensitive values in key-value pairs such as `password`, `api_key`, and `token`, optionally with a fingerprint so you can correlate the same secret across log lines during troubleshooting.
- Strip large Base64 image Data URIs from logs to avoid log bloat.


### Masking Scope

Masking applies to logs **newly written** by runtime components. Manager only maintains the rules; it does not perform masking. Components where masking applies:

| Component | Description |
| ---- | ---- |
| **Gateway** | Logs written by Gateway are masked by enabled rules |
| **AgentServer** | Logs written by AgentServer are masked by enabled rules |

Notes:

- Only logs produced after a rule change are affected. Historical logs already on disk are not rewritten.
- Only **Enabled** rules take part in masking, applied in ascending priority order.
- When the business-side master switch is off, Gateway and AgentServer do not apply the rules on this page (see **Related configuration** below).


### Delivery and Take Effect

When Manager saves a create / update / disable / delete, it first syncs rules to Gateway, then writes them to the Manager database. Gateway and AgentServer update differently:


#### Gateway

1. Receives rules pushed from Manager and writes them to this cluster’s enterprise database (`log_masking_rule`).
2. **In-process hot reload**: Immediately reloads enabled rules from the enterprise database into this process’s masking engine. Subsequent Gateway logs are masked with the new rules; Gateway does not need a restart.
3. A configuration poll also acts as self-healing: it periodically syncs `log_masking_rule` from the enterprise database and refreshes the in-process engine again.


#### AgentServer

AgentServer **does not hot-reload in process**. After Gateway writes the database and completes its own hot reload, Runtime gracefully drains the related AgentServer pods and rebuilds them with the new configuration. Existing sessions are unaffected. Newly started AgentServer instances run with the latest configuration.


### Related Configuration

Configure the following item in `.env.custom` under the enterprise deployment directory, and apply it through the deployment process. For deployment and configuration steps, see [Cluster Deployment Guide](../../../../Getting%20Started/Cluster%20Deployment%20Guide.md).

| Setting | Default | Description |
| ---- | ---- | ---- |
| `LOG_MASK_ENABLED` | `true` | Master switch for **built-in business log masking**. Injected into Gateway and AgentServer. When `true`, written logs are masked by enabled rules on this page; when `false`, the business side does not mask. |

## End-to-End Flow

1. Open the target cluster’s **Other settings → Log masking**.
2. Confirm whether the builtin rules meet your needs; disable or delete rules you do not need.
3. Create custom masking rules as needed (match regex, replacement text, priority, and related fields).
4. After save, the configuration is delivered to the gateway and triggers a runtime refresh. Newly produced logs are then masked by the rules.

## Manager Configuration


### Entry Point

Go to **Cluster Management**, open the target cluster, switch to the **Other settings** tab, then select **Log masking** in the left directory.

![Log masking list](../../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Log%20Configuration/Log%20Masking/log-masking-01-list.png)



### Builtin Rules

When a cluster first becomes ready, the system automatically delivers the following builtin rules (source **Builtin**), all enabled by default:

| Rule Name | Rule ID | Default Priority | With Fingerprint | Purpose |
| ---- | ---- | ---- | ---- | ---- |
| **Data URI Image** | `builtin_data_image` | 10 | No | Replace `data:image/...;base64,...` with a short placeholder so large Base64 blobs are not written to logs |
| **Email** | `builtin_email` | 20 | No | Mask common email addresses |
| **Mobile Number** | `builtin_cn_mobile` | 30 | No | Mask mainland China mobile numbers (optional `+86` prefix) |
| **ID Card** | `builtin_cn_id_card` | 40 | No | Mask 18-digit ID card numbers |
| **Sensitive KV** | `builtin_kv_sensitive` | 50 | Yes | Mask sensitive values in key-value pairs such as password, api_key, token, and authorization, and attach a fingerprint |

Builtin rules can be edited, disabled, or deleted the same way as custom rules.


### Create a Masking Rule

Click **+ New Rule**, fill in the fields below, then click **Save**:

![New masking rule](../../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Log%20Configuration/Log%20Masking/log-masking-02-create.png)

| Field | Description |
| ---- | ---- |
| **Rule Name** | Required. Display name in Manager, up to 128 characters. |
| **Priority** | Required. Integer. Enabled rules are applied in **ascending** priority order. Enabled rules in the same cluster cannot share a priority. |
| **Description** | Optional. Purpose notes, up to 512 characters. |
| **Match Regex Pattern** | Required. Regex used to match content to mask, up to 512 characters. Must be a valid regex. Expressions with clearly unsafe nested wildcards (such as `(.*)*`) or that are too slow on probe samples are rejected. |
| **Replacement** | Required. Text written to the log after a match. Default `******`, up to 64 characters, no newlines. You can use regex backreferences (for example `\g<prefix>******`) to keep the key name and mask only the value. |
| **With fingerprint** | Optional. Off by default. When on, the masked result appends an irreversible fingerprint to the replacement text so you can tell whether multiple log occurrences refer to the same secret; when off, only the replacement text is used. |

New rules have source **Custom**.


### Edit, Disable, and Delete

- **Edit**: Click **Edit** on a row to change the name, description, regex, replacement text, priority, and fingerprint setting.
- **Disable**: Use the **Enabled** switch in the list. When disabled, the rule no longer takes part in masking, but the configuration is kept and can be re-enabled at any time. Re-enabling fails if the priority conflicts with another enabled rule.
- **Delete**: Click **Delete** on a row. Deletion cannot be undone; create a new rule if you still need similar behavior.

## Notes

- Gateway rule changes can hot-reload immediately. AgentServer depends on pod rebuild; prefer bulk rule changes during low traffic.
- Keep custom regex patterns as precise as possible. Overly broad matches can mask normal business fields by mistake, and complex backtracking expressions can hurt log-write performance.
- For rules such as **Sensitive KV** that have **With fingerprint** enabled, the fingerprint is only for correlating the same secret and cannot reverse the original value.
