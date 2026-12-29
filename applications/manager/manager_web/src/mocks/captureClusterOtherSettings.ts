import {
  AuditLogApi,
  ContentMaskingApi,
  LogMaskingRuleApi,
  LoggingApi,
  TeamQuotaApi,
  TeamSwarmflowApi,
  UserPreferenceDefaultApi,
  WorkspaceQuotaApi,
} from '../services/api';
import { collectPages } from '../utils/overview';
import {
  emptyOtherSettingsSnapshot,
  type ClusterOtherSettingsSnapshot,
} from './clusterVersionUxStore';

async function soft<T>(
  label: string,
  run: () => Promise<T>,
  notes: string[],
): Promise<T | null> {
  try {
    return await run();
  } catch (e) {
    notes.push(`${label}: ${(e as Error).message || 'failed'}`);
    return null;
  }
}

/** 发布时采集「其他配置」全量只读快照；单区块失败不阻断整体发布。 */
export async function captureClusterOtherSettings(
  instanceId: string,
): Promise<ClusterOtherSettingsSnapshot> {
  const notes: string[] = [];
  const snapshot = emptyOtherSettingsSnapshot();

  const [
    logMasking,
    contentMasking,
    logging,
    auditLog,
    preference,
    workspaceQuota,
    teamQuota,
    swarmflow,
  ] = await Promise.all([
    soft('log-masking', () => LogMaskingRuleApi.list(instanceId), notes),
    soft('content-masking', () => ContentMaskingApi.get(instanceId), notes),
    soft('logging', () => LoggingApi.get(instanceId), notes),
    soft('audit-log', () => AuditLogApi.get(instanceId), notes),
    soft('user-preference-default', () => UserPreferenceDefaultApi.get(instanceId), notes),
    soft(
      'workspace-quota',
      () => collectPages((page, page_size) => WorkspaceQuotaApi.list(instanceId, { page, page_size })),
      notes,
    ),
    soft('team-quota', () => TeamQuotaApi.list(instanceId), notes),
    soft('team-swarmflow', () => TeamSwarmflowApi.list(instanceId), notes),
  ]);

  snapshot.log_masking_rules = logMasking?.items ?? [];
  snapshot.content_masking = contentMasking;
  snapshot.logging = logging;
  snapshot.audit_log = auditLog;
  snapshot.user_preference_default = preference;
  snapshot.workspace_quota_policies = workspaceQuota ?? [];
  snapshot.team_quota_policies = teamQuota?.items ?? [];
  snapshot.team_swarmflow_policies = swarmflow?.items ?? [];
  if (notes.length) snapshot.capture_notes = notes;
  return snapshot;
}
