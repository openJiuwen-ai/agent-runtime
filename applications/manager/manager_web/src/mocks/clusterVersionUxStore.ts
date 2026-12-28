/**
 * 集群粒度版本 UX Mock（仅前端 localStorage）。
 * 发布时冻结当前集群配置快照；历史选中后可「加载」到集群页查看。
 */

import i18n from '../i18n';
import {
  checkPublishVersion,
  compareConfigVersion,
  maxConfigVersion,
  nextConfigVersion,
  normalizeConfigVersion,
} from '../utils/configVersion';

const STORAGE_KEY = 'manager.clusterVersionUx.v1';

/** 其他配置页各区块冻结快照（Mock）。旧版本可能缺此字段。 */
export type ClusterOtherSettingsSnapshot = {
  log_masking_rules: unknown[];
  content_masking: unknown | null;
  logging: unknown | null;
  audit_log: unknown | null;
  user_preference_default: unknown | null;
  workspace_quota_policies: unknown[];
  team_quota_policies: unknown[];
  team_swarmflow_policies: unknown[];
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
  /** 相对已发布版本有未发布修改（Mock 草稿） */
  draft_dirty: boolean;
  /** 草稿最近一次被标记的时间 */
  draft_updated_at: string | null;
  /** 未发布草稿冻结快照（便于加载回页面继续编辑） */
  draft_snapshot: ClusterVersionSnapshot | null;
};

/** 版本管理列表中草稿条目的伪版本号 */
export const CLUSTER_DRAFT_VERSION = '__draft__';

type StoreShape = {
  heads: Record<string, ClusterVersionHead>;
};

function nowIso(): string {
  return new Date().toISOString();
}

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function emptyHead(): ClusterVersionHead {
  return {
    published_version: null,
    versions: [],
    viewing_version: null,
    effective_version: null,
    draft_dirty: false,
    draft_updated_at: null,
    draft_snapshot: null,
  };
}

function migrateVersionValue(raw: string | null | undefined): string | null {
  if (raw == null || raw === '') return raw ?? null;
  return normalizeConfigVersion(raw);
}

function normalizeHead(head: ClusterVersionHead): ClusterVersionHead {
  const versions = (head.versions || []).map((row) => ({
    ...row,
    version: migrateVersionValue(row.version) || row.version,
  }));
  versions.sort((a, b) => compareConfigVersion(b.version, a.version));
  const viewing = migrateVersionValue(head.viewing_version ?? null);
  // 兼容旧数据：曾用 viewing_version 表示已下发
  const effective = migrateVersionValue(head.effective_version ?? viewing ?? null);
  const published = migrateVersionValue(head.published_version) ?? maxConfigVersion(versions);
  return {
    ...emptyHead(),
    ...head,
    versions,
    published_version: published,
    viewing_version: viewing,
    effective_version: effective,
    draft_dirty: Boolean(head.draft_dirty),
    draft_updated_at: head.draft_updated_at ?? null,
    draft_snapshot: head.draft_snapshot ?? null,
  };
}

function readStore(): StoreShape {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return { heads: {} };
    const parsed = JSON.parse(raw) as StoreShape;
    const heads: Record<string, ClusterVersionHead> = {};
    for (const [clusterId, head] of Object.entries(parsed.heads || {})) {
      heads[clusterId] = normalizeHead(head);
    }
    return { heads };
  } catch {
    return { heads: {} };
  }
}

function writeStore(store: StoreShape): void {
  window.localStorage.setItem(STORAGE_KEY, JSON.stringify(store));
}

function nextVersion(versions: ClusterVersion[]): string {
  return nextConfigVersion(versions);
}

function resolvePublishVersion(versions: ClusterVersion[], requested?: string): string {
  const check = checkPublishVersion(requested ?? nextVersion(versions), versions);
  if (!check.ok) {
    if (check.issue === 'empty') throw new Error(i18n.t('configVersion.enterVersion'));
    if (check.issue === 'format') throw new Error(i18n.t('configVersion.mustBeSemver'));
    throw new Error(i18n.t('configVersion.mustBeGreater', { latest: check.latest }));
  }
  return check.version;
}

export function getClusterVersionHead(clusterId: string): ClusterVersionHead {
  if (!clusterId) return emptyHead();
  const store = readStore();
  return clone(normalizeHead(store.heads[clusterId] || emptyHead()));
}

/** 配置有变更、尚未发布时标记草稿。 */
export function markClusterDraftDirty(
  clusterId: string,
  snapshot?: ClusterVersionSnapshot | null,
): ClusterVersionHead {
  if (!clusterId) return emptyHead();
  const store = readStore();
  const head = normalizeHead(store.heads[clusterId] || emptyHead());
  head.draft_dirty = true;
  head.draft_updated_at = nowIso();
  if (snapshot) {
    head.draft_snapshot = clone({ ...snapshot, cluster_id: clusterId, captured_at: nowIso() });
  }
  store.heads[clusterId] = head;
  writeStore(store);
  return clone(head);
}

/** 更新草稿快照内容（不改变 dirty 标记以外的状态）。 */
export function setClusterDraftSnapshot(
  clusterId: string,
  snapshot: ClusterVersionSnapshot,
): ClusterVersionHead {
  if (!clusterId) return emptyHead();
  const store = readStore();
  const head = normalizeHead(store.heads[clusterId] || emptyHead());
  head.draft_dirty = true;
  head.draft_updated_at = nowIso();
  head.draft_snapshot = clone({ ...snapshot, cluster_id: clusterId, captured_at: nowIso() });
  store.heads[clusterId] = head;
  writeStore(store);
  return clone(head);
}

/** 丢弃草稿标记（不回滚线上配置）。 */
export function clearClusterDraftDirty(clusterId: string): ClusterVersionHead {
  if (!clusterId) return emptyHead();
  const store = readStore();
  const head = normalizeHead(store.heads[clusterId] || emptyHead());
  head.draft_dirty = false;
  head.draft_updated_at = null;
  head.draft_snapshot = null;
  store.heads[clusterId] = head;
  writeStore(store);
  return clone(head);
}

export function publishClusterVersion(
  clusterId: string,
  snapshot: ClusterVersionSnapshot,
  changeSummary: string,
  version?: string,
): ClusterVersionHead {
  const store = readStore();
  const head = normalizeHead(store.heads[clusterId] || emptyHead());
  version = resolvePublishVersion(head.versions, version);
  const row: ClusterVersion = {
    version,
    published_at: nowIso(),
    published_by: 'you',
    change_summary: changeSummary.trim() || i18n.t('common.publishedVersionSummary', { version }),
    snapshot: clone({ ...snapshot, cluster_id: clusterId, captured_at: nowIso() }),
  };
  head.versions = [row, ...head.versions];
  head.published_version = version;
  head.viewing_version = null;
  head.draft_dirty = false;
  head.draft_updated_at = null;
  head.draft_snapshot = null;
  store.heads[clusterId] = head;
  writeStore(store);
  return clone(head);
}

export function getClusterVersion(clusterId: string, version: string): ClusterVersion | null {
  const head = getClusterVersionHead(clusterId);
  const key = migrateVersionValue(version) || version;
  return head.versions.find((row) => row.version === key) || null;
}

export function setClusterViewingVersion(clusterId: string, version: string | null): ClusterVersionHead {
  const store = readStore();
  const head = normalizeHead(store.heads[clusterId] || emptyHead());
  const key = version ? migrateVersionValue(version) || version : null;
  if (key && !head.versions.some((row) => row.version === key)) {
    return clone(head);
  }
  head.viewing_version = key;
  store.heads[clusterId] = head;
  writeStore(store);
  return clone(head);
}

/** 将指定版本标记为集群当前生效（最后一次下发），并加载到页面查看。 */
export function deployClusterVersion(clusterId: string, version: string): ClusterVersionHead {
  const store = readStore();
  const head = normalizeHead(store.heads[clusterId] || emptyHead());
  const key = migrateVersionValue(version) || version;
  if (!head.versions.some((row) => row.version === key)) {
    return clone(head);
  }
  head.effective_version = key;
  head.viewing_version = key;
  store.heads[clusterId] = head;
  writeStore(store);
  return clone(head);
}

/** 删除指定历史版本；若删的是当前已发布/生效/已加载版本，会回退指针。 */
export function deleteClusterVersion(clusterId: string, version: string): ClusterVersionHead {
  const store = readStore();
  const head = normalizeHead(store.heads[clusterId] || emptyHead());
  const key = migrateVersionValue(version) || version;
  const nextVersions = head.versions.filter((row) => row.version !== key);
  if (nextVersions.length === head.versions.length) return clone(head);
  nextVersions.sort((a, b) => compareConfigVersion(b.version, a.version));
  head.versions = nextVersions;
  if (head.published_version === key) {
    head.published_version = maxConfigVersion(nextVersions);
  }
  if (head.effective_version === key) {
    head.effective_version = maxConfigVersion(nextVersions);
  }
  if (head.viewing_version === key) {
    head.viewing_version = null;
  }
  store.heads[clusterId] = head;
  writeStore(store);
  return clone(head);
}

export function clearClusterVersionData(clusterId?: string): void {
  if (!clusterId) {
    window.localStorage.removeItem(STORAGE_KEY);
    return;
  }
  const store = readStore();
  delete store.heads[clusterId];
  writeStore(store);
}
