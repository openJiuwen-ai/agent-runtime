/**
 * 运行时模板版本「容器组成」Mock 结构。
 * 发布时把主容器 / SideCar / Init 解析为可读的冻结快照（仅前端，不落库）。
 *
 * 注意：不要在此处 import versionUxStore，以免与 publish 路径形成循环依赖。
 */

import i18n from '../i18n';
import type { ContainerTemplate } from '../types';

export type RuntimeContainerRole = 'main' | 'sidecar' | 'init';

export type FrozenContainer = {
  role: RuntimeContainerRole;
  container_id: string;
  template_id: string;
  template_name: string;
  enabled: boolean;
  error?: string | null;
  snapshot: Record<string, unknown>;
};

export type RuntimeContainerGroupId = 'main' | 'sidecar' | 'init';

export type RuntimeContainerGroup = {
  id: RuntimeContainerGroupId;
  containers: FrozenContainer[];
};

export type RuntimeResolvedComposition = {
  self: Record<string, unknown>;
  containers: FrozenContainer[];
  groups: RuntimeContainerGroup[];
  note: string;
};

const GROUP_ORDER: RuntimeContainerGroupId[] = ['main', 'sidecar', 'init'];

const SELF_OMIT = new Set([
  'id',
  'created_at',
  'updated_at',
  'kubeconfig',
  'bound_containers',
  'note',
]);

function omitSecrets(data: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(data)) {
    if (SELF_OMIT.has(key)) continue;
    if (/api_key|auth_headers|secret|password|token|kubeconfig/i.test(key)) continue;
    if (value === undefined) continue;
    out[key] = value;
  }
  return out;
}

function asStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.map((item) => String(item || '').trim()).filter(Boolean);
}

function containerSnapshot(row: ContainerTemplate): Record<string, unknown> {
  const { id: _id, reference_count: _ref, created_at: _c, updated_at: _u, data, ...rest } = row;
  return omitSecrets({
    ...rest,
    ...(data && typeof data === 'object' ? { data } : {}),
  });
}

function placeholderContainer(
  role: RuntimeContainerRole,
  containerId: string,
): FrozenContainer {
  return {
    role,
    container_id: containerId,
    template_id: containerId,
    template_name: containerId,
    enabled: true,
    error: null,
    snapshot: {
      container_id: containerId,
      note: i18n.t('runtimeVersionComposition.unresolvedContainer'),
    },
  };
}

function containerFromCatalog(
  role: RuntimeContainerRole,
  containerId: string,
  catalog: Map<string, ContainerTemplate>,
): FrozenContainer {
  const row = catalog.get(containerId);
  if (!row) {
    return {
      ...placeholderContainer(role, containerId),
      error: i18n.t('runtimeVersionComposition.containerMissing'),
      snapshot: {
        container_id: containerId,
        error: i18n.t('runtimeVersionComposition.containerMissing'),
      },
    };
  }
  return {
    role,
    container_id: row.container_id,
    template_id: row.template_id,
    template_name: row.template_name,
    enabled: row.enabled,
    error: null,
    snapshot: containerSnapshot(row),
  };
}

function catalogMap(rows?: ContainerTemplate[] | null): Map<string, ContainerTemplate> {
  const map = new Map<string, ContainerTemplate>();
  for (const row of rows || []) {
    if (row?.container_id) map.set(row.container_id, row);
  }
  return map;
}

function groupContainers(containers: FrozenContainer[]): RuntimeContainerGroup[] {
  const buckets = new Map<RuntimeContainerGroupId, FrozenContainer[]>();
  for (const id of GROUP_ORDER) buckets.set(id, []);
  for (const item of containers) {
    buckets.get(item.role)?.push(item);
  }
  return GROUP_ORDER
    .map((id) => ({ id, containers: buckets.get(id) || [] }))
    .filter((group) => group.containers.length > 0);
}

function selfFromPayload(payload: Record<string, unknown>): Record<string, unknown> {
  return omitSecrets({
    template_id: payload.template_id,
    template_name: payload.template_name,
    description: payload.description ?? null,
    enabled: payload.enabled ?? true,
    namespace: payload.namespace,
    node_name: payload.node_name ?? null,
    fs_group: payload.fs_group ?? null,
    pod_name: payload.pod_name,
    sse_path: payload.sse_path,
    main_container_id: payload.main_container_id ?? null,
    sidecar_container_ids: payload.sidecar_container_ids ?? [],
    init_sidecar_container_ids: payload.init_sidecar_container_ids ?? [],
    main_image: payload.main_image ?? null,
    min_idle_pods: payload.min_idle_pods,
    pod_concurrency: payload.pod_concurrency,
    scope_concurrency: payload.scope_concurrency,
    pod_ttl: payload.pod_ttl,
    session_ttl: payload.session_ttl,
    message_timeout: payload.message_timeout,
    ready_timeout: payload.ready_timeout,
    ready_poll_interval: payload.ready_poll_interval,
    periodic_refresh_enabled: payload.periodic_refresh_enabled ?? false,
    periodic_refresh_times: payload.periodic_refresh_times ?? [],
    periodic_refresh_timezone: payload.periodic_refresh_timezone,
    volumes: payload.volumes ?? null,
    pod_labels: payload.pod_labels ?? null,
    data: payload.data ?? null,
  });
}

/** 按发布时的容器绑定生成冻结组成；catalog 用于补全容器模板详情。 */
export function buildRuntimeResolvedComposition(
  payload: Record<string, unknown>,
  catalogRows?: ContainerTemplate[] | null,
): RuntimeResolvedComposition {
  const catalog = catalogMap(catalogRows);
  const containers: FrozenContainer[] = [];
  const mainId = String(payload.main_container_id || '').trim();
  if (mainId) {
    containers.push(
      catalog.size
        ? containerFromCatalog('main', mainId, catalog)
        : placeholderContainer('main', mainId),
    );
  }

  const initIds = new Set(asStringList(payload.init_sidecar_container_ids));
  for (const containerId of asStringList(payload.sidecar_container_ids)) {
    const role: RuntimeContainerRole = initIds.has(containerId) ? 'init' : 'sidecar';
    containers.push(
      catalog.size
        ? containerFromCatalog(role, containerId, catalog)
        : placeholderContainer(role, containerId),
    );
  }

  return {
    self: selfFromPayload(payload),
    containers,
    groups: groupContainers(containers),
    note: i18n.t('runtimeVersionComposition.frozenNote'),
  };
}

export function isRuntimeResolvedComposition(value: unknown): value is RuntimeResolvedComposition {
  if (!value || typeof value !== 'object') return false;
  const row = value as RuntimeResolvedComposition;
  return Array.isArray(row.containers) && Array.isArray(row.groups);
}

function containersNeedCatalog(composition: RuntimeResolvedComposition): boolean {
  return composition.containers.some((item) => {
    if (item.error) return false;
    const snap = item.snapshot || {};
    return snap.template_name == null && snap.image == null;
  });
}

/**
 * 展示时：已冻结且容器详情齐全则直接用；否则按 payload 与目录补齐。
 */
export function coerceRuntimeComposition(
  resolved: unknown,
  fallbackPayload?: Record<string, unknown> | null,
  catalogRows?: ContainerTemplate[] | null,
): RuntimeResolvedComposition | null {
  if (isRuntimeResolvedComposition(resolved) && !containersNeedCatalog(resolved)) {
    return resolved;
  }
  const payload = fallbackPayload
    || (isRuntimeResolvedComposition(resolved) ? resolved.self : null);
  if (!payload) return isRuntimeResolvedComposition(resolved) ? resolved : null;
  return buildRuntimeResolvedComposition(payload, catalogRows);
}

export function runtimeCompositionNeedsUpgrade(
  resolved: unknown,
  catalogReady: boolean,
): boolean {
  if (!catalogReady) return false;
  if (!isRuntimeResolvedComposition(resolved)) return true;
  return containersNeedCatalog(resolved);
}
