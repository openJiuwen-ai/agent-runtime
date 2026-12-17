# Content Masking


## Overview

**Content masking** configures masking rules for content shown in the web console. Matched sensitive content has part of its characters hidden according to the display rule before it is returned to the web client. It only affects the copy shown in the web UI; it does not change history files or the context sent to the model.

Masking applies to the following web-facing content:

- Answers (including streaming output)
- Reasoning
- Tool call results
- History replay

Typical uses:

- Mask personal data such as mobile numbers, ID card numbers, and email addresses shown in the web console.
- Mask fields in tool results or answers that should not be shown directly to users.

### Notes

- Only **enabled** rules take part in masking. A matched fragment keeps its first 3 and last 4 characters, with the middle replaced by four full-width asterisks `＊＊＊＊` (full-width asterisks avoid conflicting with Markdown bold syntax). For shorter fragments the visible prefix/suffix shrinks so that at least 4 characters are hidden.
- When matches from different rules overlap, the longest matched span is kept; streaming output is split at delimiters and matched segment by segment.
- Configuration changes apply only to subsequent web outbound content. Historical files or content already shown on the page are not rewritten; reopening a session or replaying history applies the latest rules.
- Content masking applies to **web-facing display content** and is independent of [Log Masking](../Log%20Configuration/Log%20Masking.md), which applies to runtime logs.

### Delivery and Take Effect

1. When Manager saves the configuration, it first submits it to Gateway (`PUT /api/v1/content-masking`).
2. Gateway validates the rules strictly, writes them to the local enterprise table `content_masking_config` (a single row with an incrementing `revision`), and **hot-reloads in process**. Subsequent web outbound content is masked with the new rules; Gateway does not need a restart.
3. Gateway’s configuration poll periodically syncs this table as a fallback; Gateway also cold-loads the configuration from the local table at startup.
4. When the pushed configuration is deleted, Gateway deletes the rows in `content_masking_config` and falls back to `sensitive_mask` in `config.yaml`.

## End-to-End Flow

1. Open the target cluster’s **Other settings → Content masking**.
2. Turn the **Global switch** on or off as needed.
3. Click **Add rule** and fill in the rule name and match pattern.
4. Click **Save**. The configuration is delivered to Gateway and takes effect immediately.
5. To revoke the Manager-managed configuration, click **Delete pushed config**. Gateway falls back to `sensitive_mask` in `config.yaml`.

## Manager Configuration

### Entry Point

Go to **Cluster Management**, open the target cluster, switch to the **Other settings** tab, then select **Content masking** in the left directory.

### Settings

| Field | Description |
| ---- | ---- |
| **Global switch** | Master switch. When off, no rules are applied and original content is shown; when on, rules in the list are applied in order. |
| **Rule name** | Required, up to 64 characters, used to identify the rule. |
| **Match pattern** | Required, up to 256 characters, must be a valid regular expression. |

### Rule Limits

- Up to **32** rules can be configured.
- Regex pushed from Manager undergoes additional security validation: clearly unsafe expressions (such as `(.*)*`) and nested quantifiers (such as `(a+)+` and `((a|b)+)+`) are rejected to avoid catastrophic backtracking.
- A rule cannot be saved if its name or match pattern is empty; if a regex fails to compile, the specific rule is reported and saving is blocked.

### Delete Pushed Config

- The **Delete pushed config** button at the top of the page removes both the Manager record and the rows in Gateway’s local table. Gateway then falls back to `sensitive_mask` in `config.yaml`.
- Deletion cannot be undone; configure the rules again if you still need similar behavior.

## Notes

- Content masking only affects the copy shown in the web console. It does not modify persisted history files or the context sent to the model, so it does not change model reasoning results.
- Keep custom regex patterns as precise as possible to avoid masking normal content by mistake.
- Rule changes take effect immediately on Gateway after saving; AgentServer pods do not need to be rebuilt.
