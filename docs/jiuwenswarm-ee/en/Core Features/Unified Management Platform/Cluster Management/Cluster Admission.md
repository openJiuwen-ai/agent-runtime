# Cluster Admission


## Overview

**Cluster Admission** controls which users can sign in to a cluster’s user console. Administrators can grant admission by organization or by user, and set a login permission (Allow or Deny) and an expiration time for each admission record.

Typical uses:

- Admit an entire organization so every member of a department can use a cluster.
- Set an expiration time for temporary users so login access ends automatically when it expires.
- Within an admitted organization, set **Deny** for a specific user to block that user’s login.

## Admission Rules

When a user signs in to a cluster, the system collects that user’s own admission records and the admission records of the organizations the user belongs to, then evaluates them as follows:

- Only **Enabled** records that have not expired take part in the evaluation.
- If any record has login permission **Deny**, the user cannot sign in. **Deny takes priority over Allow**.
- When there is no Deny record, the user can sign in if at least one record is **Allow**.
- With no valid records, the user cannot sign in.

For example, if Organization A is admitted with **Allow**, and member Alice also has a separate **Deny** admission record, other members of Organization A can sign in, but Alice cannot.

## Manager Configuration


### Entry Point

Go to **Cluster Management**, open the target cluster, then switch to the **Admission** tab. The page shows **Admitted Organizations** and **Admitted Users**. Both areas are managed the same way.

![Cluster admission (users)](../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Cluster%20Admission/cluster-admission-01-users.png)


### Add Admission

In **Admitted Organizations** or **Admitted Users**, click **+ Add Organizations** or **+ Add Users**, fill in the fields below, then click **Confirm**:

![Add admitted users](../../../assets/Core%20Features/Unified%20Management%20Platform/Cluster%20Management/Cluster%20Admission/cluster-admission-02-add-users.png)

| Field | Description |
| ---- | ---- |
| **Select organizations / users** | Required. Multi-select. The list shows only organizations or users not yet added to this cluster. If no options appear, use links such as **Open User Management →** in the dialog to create them under **Identity Center**. |
| **Login Permission** | Required. **Allow** or **Deny**. Default: **Allow**. Deny takes priority over Allow. |
| **Expires At** | Optional. The admission record becomes invalid after this time. Leave empty for no expiration. |


### Edit and Remove

- **Change login permission**: Switch **Allow** or **Deny** directly in the **Login Permission** column.
- **Enable / disable**: Use the **Enabled** switch in the list. When disabled, the record no longer takes part in evaluation, but the configuration is kept and can be re-enabled at any time.
- **Delete**: Click **Delete** on a row, or select multiple records and click **Delete** in the page header to remove them in bulk.

## Notes

- Admission changes take effect immediately. After a user is removed, disabled, or an admission expires, the next visit to that cluster is rejected. No redeploy is required.
- Organization admission applies to all members of the organization. Member changes do not require reconfiguring admission.
- Users who are not admitted to any cluster see a message such as “This account has no accessible clusters. Contact an administrator to grant admission” when signing in to the user console.
