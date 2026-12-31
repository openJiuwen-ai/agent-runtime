/** 其他配置页各区块冻结快照。旧版本可能缺此字段。 */
export type ClusterOtherSettingsSnapshot = {
  log_masking_rules: unknown[];
  content_masking: unknown | null;
  logging: unknown | null;
  audit_log: unknown | null;
  user_preference_default: unknown | null;
  workspace_quota_policies: unknown[];
  team_quota_policies: unknown[];
  team_swarmflow_policies: unknown[];
  /** Pod 级记忆配置声明。旧版本可能缺此字段。 */
  memory_service?: unknown[];
  /** 采集失败的区块说明（权限不足等） */
  capture_notes?: string[];
};

export function emptyOtherSettingsSnapshot(): ClusterOtherSettingsSnapshot {
  return {
    log_masking_rules: [],
    content_masking: null,
    logging: null,
    audit_log: null,
    user_preference_default: null,
    workspace_quota_policies: [],
    team_quota_policies: [],
    team_swarmflow_policies: [],
  };
}

export function normalizeOtherSettings(
  value: ClusterOtherSettingsSnapshot | null | undefined,
): ClusterOtherSettingsSnapshot {
  const base = emptyOtherSettingsSnapshot();
  if (!value || typeof value !== 'object') return base;
  return {
    log_masking_rules: Array.isArray(value.log_masking_rules) ? value.log_masking_rules : [],
    content_masking: value.content_masking ?? null,
    logging: value.logging ?? null,
    audit_log: value.audit_log ?? null,
    user_preference_default: value.user_preference_default ?? null,
    workspace_quota_policies: Array.isArray(value.workspace_quota_policies)
      ? value.workspace_quota_policies
      : [],
    team_quota_policies: Array.isArray(value.team_quota_policies) ? value.team_quota_policies : [],
    team_swarmflow_policies: Array.isArray(value.team_swarmflow_policies)
      ? value.team_swarmflow_policies
      : [],
    memory_service: Array.isArray(value.memory_service) ? value.memory_service : undefined,
    capture_notes: Array.isArray(value.capture_notes) ? value.capture_notes : undefined,
  };
}

export type ClusterVersionSnapshot = {
  cluster_id: string;
  cluster_name: string;
  cluster_description?: string | null;
  gateway_host?: string | null;
  runtime_host?: string | null;
  admission: {
    users: Array<{
      subject_id?: string;
      user_id?: string;
      user_name?: string;
      login_policy?: string;
      enabled?: boolean;
      [k: string]: unknown;
    }>;
    orgs: Array<{
      subject_id?: string;
      org_id?: string;
      org_name?: string;
      login_policy?: string;
      enabled?: boolean;
      [k: string]: unknown;
    }>;
  };
  agents: Array<{
    resource_id: string;
    resource_name?: string | null;
    ref_template_id: string;
    enabled?: boolean;
    [k: string]: unknown;
  }>;
  runtimes: Array<{
    resource_id: string;
    resource_name?: string | null;
    ref_template_id: string;
    priority?: number;
    enabled?: boolean;
    [k: string]: unknown;
  }>;
  /** 其他配置（日志脱敏 / 配额 / 默认语言等） */
  other_settings?: ClusterOtherSettingsSnapshot;
  captured_at: string;
};

export type ClusterVersion = {
  version: string;
  published_at: string;
  published_by: string;
  change_summary: string;
  snapshot: ClusterVersionSnapshot;
};

export type ClusterVersionHead = {
  published_version: string | null;
  versions: ClusterVersion[];
  /** 当前在页面上加载查看的历史版本（不改变已发布 / 生效指针） */
  viewing_version: string | null;
  /** 当前集群生效配置（最后一次下发的版本） */
  effective_version: string | null;
  /** 相对已发布版本有未发布修改 */
  draft_dirty: boolean;
  /** 草稿最近一次被标记的时间 */
  draft_updated_at: string | null;
  /** 未发布草稿冻结快照（便于加载回页面继续编辑） */
  draft_snapshot: ClusterVersionSnapshot | null;
};

/** 版本管理列表中草稿条目的伪版本号 */
export const CLUSTER_DRAFT_VERSION = '__draft__';
