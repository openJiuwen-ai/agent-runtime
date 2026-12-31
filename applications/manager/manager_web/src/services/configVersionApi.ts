/**
 * 配置版本管理 API：模板草稿/发布/历史，集群草稿/发布/下发。
 * 前端 UI 仍沿用既有 Head / Snapshot 形状，由本模块做字段映射。
 */

import { http } from './api';
import {
  normalizeOtherSettings,
  type ClusterOtherSettingsSnapshot,
  type ClusterVersion,
  type ClusterVersionHead,
  type ClusterVersionSnapshot,
} from '../types/clusterVersion';
import type { TemplateVersion, TemplateVersionHead } from '../types/templateVersion';

export type TemplateVersionKind = 'agent-templates' | 'service-config-templates';

export function templateVersionKind(resourceKind: string): TemplateVersionKind | null {
  if (resourceKind === 'agent_template' || resourceKind === 'agent-templates') {
    return 'agent-templates';
  }
  if (resourceKind === 'service_config_template' || resourceKind === 'service-config-templates') {
    return 'service-config-templates';
  }
  return null;
}

type BackendDraft = {
  base_version?: string | null;
  ref_snapshot?: Record<string, unknown> | null;
  updated_at?: string | null;
  data?: unknown;
} | null;

type BackendTemplateVersion = {
  version: string;
  description?: string | null;
  created_at?: string | null;
  created_by?: string | null;
  ref_snapshot?: Record<string, unknown> | null;
  snapshot?: Record<string, unknown> | null;
};

type BackendTemplateHead = {
  latest_version?: string | null;
  next_version?: string | null;
  draft?: BackendDraft;
  versions?: BackendTemplateVersion[];
};

type BackendClusterVersion = {
  cluster_id?: string;
  version: string;
  description?: string | null;
  created_at?: string | null;
  created_by?: string | null;
  is_effective?: boolean;
  basic_snapshot?: Record<string, unknown> | null;
  admission_snapshot?: { users?: unknown[]; orgs?: unknown[] } | null;
  agent_resource_snapshot?: Array<Record<string, unknown>> | null;
  runtime_resource_snapshot?: Array<Record<string, unknown>> | null;
  other_config_snapshot?: ClusterOtherSettingsSnapshot | Record<string, unknown> | null;
};

type BackendClusterDraft = BackendClusterVersion & {
  base_version?: string | null;
  updated_at?: string | null;
};

type BackendClusterHead = {
  latest_version?: string | null;
  next_version?: string | null;
  effective_version?: string | null;
  draft?: BackendClusterDraft | null;
  versions?: BackendClusterVersion[];
};

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

export function mapTemplateVersion(row: BackendTemplateVersion): TemplateVersion {
  const payload = asRecord(row.ref_snapshot);
  const snapshot = row.snapshot && typeof row.snapshot === 'object'
    ? (row.snapshot as Record<string, unknown>)
    : null;
  return {
    version: row.version,
    published_at: row.created_at || '',
    published_by: row.created_by || '',
    change_summary: row.description || '',
    payload,
    resolved_payload: snapshot,
  };
}

export function emptyTemplateHead(): TemplateVersionHead {
  return { published_version: null, draft_dirty: false, draft_updated_at: null, versions: [] };
}

export function mapTemplateHead(head: BackendTemplateHead): TemplateVersionHead {
  const versions = (head.versions || []).map(mapTemplateVersion);
  return {
    published_version: head.latest_version || null,
    draft_dirty: Boolean(head.draft),
    draft_updated_at: head.draft?.updated_at || null,
    versions,
  };
}

export function mapClusterSnapshot(
  clusterId: string,
  row: BackendClusterVersion | BackendClusterDraft | null | undefined,
): ClusterVersionSnapshot {
  const basic = asRecord(row?.basic_snapshot);
  const admission = row?.admission_snapshot && typeof row.admission_snapshot === 'object'
    ? row.admission_snapshot
    : {};
  const other = row?.other_config_snapshot && typeof row.other_config_snapshot === 'object'
    ? (row.other_config_snapshot as ClusterOtherSettingsSnapshot)
    : null;
  const agents = Array.isArray(row?.agent_resource_snapshot) ? row!.agent_resource_snapshot! : [];
  const runtimes = Array.isArray(row?.runtime_resource_snapshot) ? row!.runtime_resource_snapshot! : [];
  return {
    cluster_id: String(basic.cluster_id || row?.cluster_id || clusterId),
    cluster_name: String(basic.cluster_name || ''),
    cluster_description: (basic.description as string | null | undefined) ?? null,
    gateway_host: (basic.gateway_host as string | null | undefined) ?? null,
    runtime_host: (basic.runtime_host as string | null | undefined) ?? null,
    admission: {
      users: Array.isArray(admission.users) ? admission.users as ClusterVersionSnapshot['admission']['users'] : [],
      orgs: Array.isArray(admission.orgs) ? admission.orgs as ClusterVersionSnapshot['admission']['orgs'] : [],
    },
    agents: agents.map((item) => ({
      resource_id: String(item.resource_id || ''),
      resource_name: (item.resource_name as string | null | undefined) ?? null,
      ref_template_id: String(item.ref_template_id || ''),
      enabled: item.enabled !== false,
      ...item,
    })),
    runtimes: runtimes.map((item) => ({
      resource_id: String(item.resource_id || ''),
      resource_name: (item.resource_name as string | null | undefined) ?? null,
      ref_template_id: String(item.ref_template_id || ''),
      priority: typeof item.priority === 'number' ? item.priority : Number(item.priority) || 0,
      enabled: item.enabled !== false,
      ...item,
    })),
    other_settings: normalizeOtherSettings(other),
    captured_at: String(row?.created_at || (row as BackendClusterDraft | undefined)?.updated_at || new Date().toISOString()),
  };
}

export function mapClusterVersion(clusterId: string, row: BackendClusterVersion): ClusterVersion {
  return {
    version: row.version,
    published_at: row.created_at || '',
    published_by: row.created_by || '',
    change_summary: row.description || '',
    snapshot: mapClusterSnapshot(clusterId, row),
  };
}

export function emptyClusterHead(): ClusterVersionHead {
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

export function mapClusterHead(clusterId: string, head: BackendClusterHead): ClusterVersionHead {
  const versions = (head.versions || []).map((row) => mapClusterVersion(clusterId, row));
  const draft = head.draft || null;
  return {
    published_version: head.latest_version || null,
    versions,
    viewing_version: null,
    effective_version: head.effective_version || null,
    draft_dirty: Boolean(draft),
    draft_updated_at: draft?.updated_at || null,
    draft_snapshot: draft ? mapClusterSnapshot(clusterId, draft) : null,
  };
}

function templateBase(kind: TemplateVersionKind, templateId: string): string {
  return `/v1/${kind}/${encodeURIComponent(templateId)}`;
}

export const TemplateVersionApi = {
  head: async (kind: TemplateVersionKind, templateId: string): Promise<TemplateVersionHead> => {
    const data = await http<BackendTemplateHead>(`${templateBase(kind, templateId)}/versions/head`);
    return mapTemplateHead(data || {});
  },
  listVersions: async (kind: TemplateVersionKind, templateId: string): Promise<TemplateVersion[]> => {
    const data = await http<{ items?: BackendTemplateVersion[] }>(
      `${templateBase(kind, templateId)}/versions`,
    );
    return (data.items || []).map(mapTemplateVersion);
  },
  getVersion: async (
    kind: TemplateVersionKind,
    templateId: string,
    version: string,
  ): Promise<TemplateVersion> => {
    const data = await http<BackendTemplateVersion>(
      `${templateBase(kind, templateId)}/versions/${encodeURIComponent(version)}`,
    );
    return mapTemplateVersion(data);
  },
  saveDraft: (
    kind: TemplateVersionKind,
    templateId: string,
    body: { ref_snapshot?: Record<string, unknown> | null; data?: Record<string, unknown> | null } = {},
  ) =>
    http<BackendDraft>(`${templateBase(kind, templateId)}/draft`, {
      method: 'PUT',
      body,
    }),
  deleteDraft: (kind: TemplateVersionKind, templateId: string) =>
    http<{ removed: boolean }>(`${templateBase(kind, templateId)}/draft`, { method: 'DELETE' }),
  publish: (
    kind: TemplateVersionKind,
    templateId: string,
    body: { version?: string; description?: string } = {},
  ) =>
    http<BackendTemplateVersion>(`${templateBase(kind, templateId)}/versions`, {
      method: 'POST',
      body,
    }),
  deleteVersion: (kind: TemplateVersionKind, templateId: string, version: string) =>
    http<{ removed: boolean }>(
      `${templateBase(kind, templateId)}/versions/${encodeURIComponent(version)}`,
      { method: 'DELETE' },
    ),
  latestVersion: async (kind: TemplateVersionKind, templateId: string): Promise<string | null> => {
    const head = await TemplateVersionApi.head(kind, templateId);
    return head.published_version;
  },
};

function clusterBase(clusterId: string): string {
  return `/v1/instances/${encodeURIComponent(clusterId)}/config`;
}

export const ClusterConfigVersionApi = {
  head: async (clusterId: string): Promise<ClusterVersionHead> => {
    const data = await http<BackendClusterHead>(`${clusterBase(clusterId)}/versions/head`);
    return mapClusterHead(clusterId, data || {});
  },
  getVersion: async (clusterId: string, version: string): Promise<ClusterVersion> => {
    const data = await http<BackendClusterVersion>(
      `${clusterBase(clusterId)}/versions/${encodeURIComponent(version)}`,
    );
    return mapClusterVersion(clusterId, data);
  },
  saveDraft: (clusterId: string, body: Record<string, unknown> = {}) =>
    http<BackendClusterDraft>(`${clusterBase(clusterId)}/draft`, {
      method: 'PUT',
      body,
    }),
  deleteDraft: (clusterId: string) =>
    http<{ removed: boolean }>(`${clusterBase(clusterId)}/draft`, { method: 'DELETE' }),
  publish: (clusterId: string, body: { version?: string; description?: string } = {}) =>
    http<BackendClusterVersion>(`${clusterBase(clusterId)}/versions`, {
      method: 'POST',
      body,
    }),
  deleteVersion: (clusterId: string, version: string) =>
    http<{ removed: boolean }>(
      `${clusterBase(clusterId)}/versions/${encodeURIComponent(version)}`,
      { method: 'DELETE' },
    ),
  deploy: (clusterId: string, version: string) =>
    http<BackendClusterVersion>(
      `${clusterBase(clusterId)}/versions/${encodeURIComponent(version)}/deploy`,
      { method: 'POST' },
    ),
};
