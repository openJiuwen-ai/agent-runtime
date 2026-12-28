/**
 * 版本管理 UX Mock（仅前端 localStorage）。
 * 按 resourceKind + resourceId 存草稿指针与历史版本，嵌在真实业务页里试用交互。
 */

import i18n from '../i18n';
import { buildAgentResolvedComposition } from './agentVersionComposition';
import { buildRuntimeResolvedComposition } from './runtimeVersionComposition';
import {
  checkPublishVersion,
  compareConfigVersion,
  maxConfigVersion,
  nextConfigVersion,
  normalizeConfigVersion,
} from '../utils/configVersion';

const STORAGE_KEY = 'manager.versionUxEmbed.v1';

export type MockVersion = {
  version: string;
  published_at: string;
  published_by: string;
  change_summary: string;
  payload: Record<string, unknown>;
  resolved_payload?: Record<string, unknown> | null;
};

export type MockHead = {
  published_version: string | null;
  draft_dirty: boolean;
  draft_updated_at: string | null;
  versions: MockVersion[];
};

/** 集群绑定 pin：key = `${clusterId}::${resourceId}` */
export type MockPinMap = Record<string, string | null>;

type StoreShape = {
  heads: Record<string, MockHead>;
  pins: MockPinMap;
};

function nowIso(): string {
  return new Date().toISOString();
}

function headKey(kind: string, id: string): string {
  return `${kind}::${id}`;
}

function pinKey(clusterId: string, resourceId: string): string {
  return `${clusterId}::${resourceId}`;
}

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function emptyStore(): StoreShape {
  return { heads: {}, pins: {} };
}

function migrateVersionValue(raw: string | null | undefined): string | null {
  if (raw == null || raw === '') return raw ?? null;
  return normalizeConfigVersion(raw);
}

function normalizeHead(head: MockHead): MockHead {
  const versions = (head.versions || []).map((row) => ({
    ...row,
    version: migrateVersionValue(row.version) || row.version,
  }));
  versions.sort((a, b) => compareConfigVersion(b.version, a.version));
  return {
    published_version: migrateVersionValue(head.published_version) ?? maxConfigVersion(versions),
    draft_dirty: Boolean(head.draft_dirty),
    draft_updated_at: head.draft_updated_at ?? null,
    versions,
  };
}

function readStore(): StoreShape {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return emptyStore();
    const parsed = JSON.parse(raw) as StoreShape;
    const heads: Record<string, MockHead> = {};
    for (const [key, head] of Object.entries(parsed.heads || {})) {
      heads[key] = normalizeHead(head);
    }
    const pins: MockPinMap = {};
    for (const [key, value] of Object.entries(parsed.pins || {})) {
      pins[key] = value == null ? null : migrateVersionValue(value);
    }
    return { heads, pins };
  } catch {
    return emptyStore();
  }
}

function writeStore(store: StoreShape): void {
  window.localStorage.setItem(STORAGE_KEY, JSON.stringify(store));
}

function nextVersion(versions: MockVersion[]): string {
  return nextConfigVersion(versions);
}

function resolvePublishVersion(versions: MockVersion[], requested?: string): string {
  const check = checkPublishVersion(requested ?? nextVersion(versions), versions);
  if (!check.ok) {
    if (check.issue === 'empty') throw new Error(i18n.t('configVersion.enterVersion'));
    if (check.issue === 'format') throw new Error(i18n.t('configVersion.mustBeSemver'));
    throw new Error(i18n.t('configVersion.mustBeGreater', { latest: check.latest }));
  }
  return check.version;
}

function seedHead(kind: string, id: string, seedPayload?: Record<string, unknown>): MockHead {
  const payload = seedPayload || {
    template_id: id,
    note: 'mock bootstrap',
  };
  return {
    published_version: '1.0.0',
    draft_dirty: false,
    draft_updated_at: null,
    versions: [
      {
        version: '1.0.0',
        published_at: nowIso(),
        published_by: 'mock',
        change_summary: i18n.t('common.mockInitialVersion'),
        payload: clone(payload),
        resolved_payload:
          kind === 'agent_template'
            ? buildAgentResolvedComposition(payload)
            : kind === 'service_config_template'
              ? buildRuntimeResolvedComposition(payload)
              : null,
      },
    ],
  };
}

export function getMockHead(
  kind: string,
  id: string,
  seedPayload?: Record<string, unknown>,
): MockHead {
  if (!id) {
    return { published_version: null, draft_dirty: false, draft_updated_at: null, versions: [] };
  }
  const store = readStore();
  const key = headKey(kind, id);
  const existing = store.heads[key];
  if (existing) return clone(normalizeHead(existing));
  const created = seedHead(kind, id, seedPayload);
  store.heads[key] = created;
  writeStore(store);
  return clone(created);
}

export function markMockDraftDirty(kind: string, id: string): MockHead {
  const store = readStore();
  const key = headKey(kind, id);
  const head = store.heads[key] || seedHead(kind, id);
  head.draft_dirty = true;
  head.draft_updated_at = nowIso();
  store.heads[key] = head;
  writeStore(store);
  return clone(head);
}

export function publishMockVersion(
  kind: string,
  id: string,
  payload: Record<string, unknown>,
  changeSummary: string,
  resolvedPayload?: Record<string, unknown> | null,
  version?: string,
): MockHead {
  const store = readStore();
  const key = headKey(kind, id);
  const head = store.heads[key] || seedHead(kind, id, payload);
  version = resolvePublishVersion(head.versions, version);
  const resolved =
    resolvedPayload !== undefined
      ? resolvedPayload
      : kind === 'agent_template'
        ? buildAgentResolvedComposition(payload)
        : kind === 'service_config_template'
          ? buildRuntimeResolvedComposition(payload)
          : null;
  head.versions = [
    {
      version,
      published_at: nowIso(),
      published_by: 'you',
      change_summary: changeSummary.trim() || i18n.t('common.publishedVersionSummary', { version }),
      payload: clone(payload),
      resolved_payload: resolved,
    },
    ...head.versions,
  ];
  head.published_version = version;
  head.draft_dirty = false;
  head.draft_updated_at = null;
  store.heads[key] = head;
  writeStore(store);
  return clone(head);
}

/** 删除指定历史版本；若删的是当前已发布版本，回退到列表中最新剩余版本。 */
export function deleteMockVersion(kind: string, id: string, version: string): MockHead {
  const store = readStore();
  const key = headKey(kind, id);
  const head = store.heads[key];
  if (!head) return getMockHead(kind, id);
  const keyVersion = migrateVersionValue(version) || version;
  const nextVersions = head.versions.filter((row) => row.version !== keyVersion);
  if (nextVersions.length === head.versions.length) return clone(head);
  nextVersions.sort((a, b) => compareConfigVersion(b.version, a.version));
  head.versions = nextVersions;
  if (head.published_version === keyVersion) {
    head.published_version = maxConfigVersion(nextVersions);
  }
  // 清理仍指向已删版本的集群 pin
  for (const [pinId, pinned] of Object.entries(store.pins)) {
    if (pinned === keyVersion && pinId.endsWith(`::${id}`)) {
      store.pins[pinId] = null;
    }
  }
  store.heads[key] = head;
  writeStore(store);
  return clone(head);
}

export function getMockVersion(kind: string, id: string, version: string): MockVersion | null {
  const head = getMockHead(kind, id);
  const keyVersion = migrateVersionValue(version) || version;
  return head.versions.find((row) => row.version === keyVersion) || null;
}

export function clearMockDraftDirty(kind: string, id: string): MockHead {
  const store = readStore();
  const key = headKey(kind, id);
  const head = store.heads[key] || seedHead(kind, id);
  head.draft_dirty = false;
  head.draft_updated_at = null;
  store.heads[key] = head;
  writeStore(store);
  return clone(head);
}

export function isMockVersionBound(templateId: string, version: string): boolean {
  if (!templateId || !version) return false;
  const keyVersion = migrateVersionValue(version) || version;
  const store = readStore();
  return Object.entries(store.pins).some(([pinId, pinned]) => (
    pinId.endsWith(`::${templateId}`) && pinned === keyVersion
  ));
}

export function getMockPin(clusterId: string, resourceId: string): string | null | undefined {
  const store = readStore();
  const key = pinKey(clusterId, resourceId);
  if (!(key in store.pins)) return undefined;
  return store.pins[key];
}

export function setMockPin(
  clusterId: string,
  resourceId: string,
  refVersion: string | null,
): void {
  const store = readStore();
  store.pins[pinKey(clusterId, resourceId)] =
    refVersion == null ? null : migrateVersionValue(refVersion);
  writeStore(store);
}

export function effectiveMockVersion(
  kind: string,
  templateId: string,
  pin: string | null | undefined,
): string | null {
  if (pin) return migrateVersionValue(pin);
  return getMockHead(kind, templateId).published_version;
}

export function clearAllMockVersionData(): void {
  window.localStorage.removeItem(STORAGE_KEY);
}

/** 用更完整的冻结组成覆盖某版本的 resolved_payload（仅前端 Mock）。 */
export function patchMockVersionResolvedPayload(
  kind: string,
  id: string,
  version: string,
  resolvedPayload: Record<string, unknown>,
): MockHead {
  const store = readStore();
  const key = headKey(kind, id);
  const head = store.heads[key];
  if (!head) return getMockHead(kind, id);
  const keyVersion = migrateVersionValue(version) || version;
  const target = head.versions.find((row) => row.version === keyVersion);
  if (!target) return clone(head);
  target.resolved_payload = clone(resolvedPayload);
  store.heads[key] = head;
  writeStore(store);
  return clone(head);
}
