/**
 * Agent 版本「原子配置组成」。
 * 把发布快照里的 template_ref 与冻结槽位行转成详情页可读结构。
 */

import i18n from '../i18n';
import { parseRefChain, TEMPLATE_REF_EDITOR_SLOTS } from '../utils/templateRef';

export type AtomKind =
  | 'model'
  | 'skill'
  | 'source'
  | 'mcp'
  | 'policy'
  | 'config'
  | 'expert'
  | 'other';

export type FrozenAtom = {
  slot: string;
  kind: AtomKind;
  template_id: string;
  template_name: string;
  enabled: boolean;
  dynamic?: boolean;
  error?: string | null;
  catalog_path?: string | null;
  /** 列表/卡片上的短字段 */
  highlights: Array<{ label: string; value: string }>;
  /** 展开后的冻结字段（不含密钥） */
  snapshot: Record<string, unknown>;
};

export type AtomGroupId = 'models' | 'capabilities' | 'guards' | 'other';

export type AtomGroup = {
  id: AtomGroupId;
  atoms: FrozenAtom[];
};

export type AgentResolvedComposition = {
  self: Record<string, unknown>;
  /** 扁平列表，便于检索 */
  atoms: FrozenAtom[];
  /** 按业务分组，便于详情页展示 */
  groups: AtomGroup[];
  note: string;
};

const SLOT_KIND: Record<string, AtomKind> = {
  default_model: 'model',
  video_model: 'model',
  audio_model: 'model',
  vision_model: 'model',
  image_gen_model: 'model',
  embedding_model: 'model',
  skill_prebuilt: 'skill',
  source_config: 'source',
  mcp: 'mcp',
  permissions: 'policy',
  execution_guard: 'policy',
  advanced_config: 'config',
  a2ui: 'config',
  recommendation: 'config',
  react: 'config',
  extension_config: 'config',
  expert_package: 'expert',
  a2a_access_policy: 'policy',
};

const SLOT_GROUP: Record<string, AtomGroupId> = {
  default_model: 'models',
  video_model: 'models',
  audio_model: 'models',
  vision_model: 'models',
  image_gen_model: 'models',
  embedding_model: 'models',
  // 技能 / 连接器 / 专家：都是 Agent 可挂载的能力，详情里归为一类
  skill_prebuilt: 'capabilities',
  source_config: 'capabilities',
  mcp: 'capabilities',
  extension_config: 'capabilities',
  expert_package: 'capabilities',
  permissions: 'guards',
  execution_guard: 'guards',
  a2a_access_policy: 'guards',
  // 高级配置是运行时能力开关（渐进式工具 / KV 亲和等），不是安全护栏
  advanced_config: 'other',
  a2ui: 'other',
  recommendation: 'other',
  react: 'other',
};

const GROUP_ORDER: AtomGroupId[] = ['models', 'capabilities', 'guards', 'other'];

export type LiveReferenceRow = {
  slot: string;
  id: string;
  name: string;
  enabled: boolean;
  path?: string;
  error: string | null;
  dynamic: boolean;
  highlights?: Array<{ label: string; value: string }>;
  snapshot?: Record<string, unknown>;
};

function unresolvedSnapshot(
  slot: string,
  row: Pick<LiveReferenceRow, 'id' | 'name' | 'enabled' | 'dynamic'>,
): Record<string, unknown> {
  return {
    template_id: row.id,
    template_name: row.name,
    enabled: row.enabled,
    slot,
    note: row.dynamic
      ? i18n.t('agentVersionComposition.unresolvedRuntimeRef')
      : i18n.t('agentVersionComposition.unresolvedRefId'),
  };
}

/** 组内槽位顺序对齐管理面左侧 Agent 资源菜单（技能 → 连接器 → 专家 …）。 */
const SLOT_NAV_ORDER = new Map<string, number>(
  TEMPLATE_REF_EDITOR_SLOTS.map((slot, index) => [slot, index]),
);

function slotNavRank(slot: string): number {
  return SLOT_NAV_ORDER.get(slot) ?? Number.MAX_SAFE_INTEGER;
}

function groupAtoms(atoms: FrozenAtom[]): AtomGroup[] {
  const buckets = new Map<AtomGroupId, FrozenAtom[]>();
  for (const id of GROUP_ORDER) buckets.set(id, []);
  for (const atom of atoms) {
    const gid = SLOT_GROUP[atom.slot] || 'other';
    buckets.get(gid)!.push(atom);
  }
  for (const list of buckets.values()) {
    list.sort((a, b) => {
      const bySlot = slotNavRank(a.slot) - slotNavRank(b.slot);
      if (bySlot !== 0) return bySlot;
      return a.template_name.localeCompare(b.template_name, 'zh');
    });
  }
  return GROUP_ORDER.map((id) => ({ id, atoms: buckets.get(id) || [] })).filter((g) => g.atoms.length > 0);
}

function liveKey(slot: string, id: string): string {
  return `${slot}::${id}`;
}

const SNAPSHOT_ID_KEYS = ['template_id', 'policy_id', 'container_id', 'id'] as const;
const SNAPSHOT_NAME_KEYS = ['template_name', 'policy_name', 'name'] as const;

function firstNonEmpty(row: Record<string, unknown>, keys: readonly string[]): string {
  for (const key of keys) {
    const text = String(row[key] ?? '').trim();
    if (text) return text;
  }
  return '';
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  return value as Record<string, unknown>;
}

function highlightValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
    return String(value);
  }
  return JSON.stringify(value);
}

/** Compact-card highlights derived from a frozen snapshot. */
export function highlightsFromSnapshot(
  slot: string,
  snapshot: Record<string, unknown>,
): Array<{ label: string; value: string }> {
  const kind = SLOT_KIND[slot] || 'other';
  if (kind === 'model') {
    return [
      { label: 'provider', value: highlightValue(snapshot.model_provider) },
      { label: 'model_id', value: highlightValue(snapshot.model_id) },
      ...(snapshot.model_type != null && snapshot.model_type !== ''
        ? [{ label: 'type', value: highlightValue(snapshot.model_type) }]
        : []),
    ];
  }
  if (kind === 'skill') {
    return [
      { label: 'skill_id', value: highlightValue(snapshot.skill_id) },
      { label: 'version_id', value: highlightValue(snapshot.version_id) },
    ];
  }
  if (kind === 'mcp') {
    const entry = asRecord(snapshot.mcp_entry) || {};
    return [
      { label: 'transport', value: highlightValue(entry.transport) },
      { label: 'url', value: highlightValue(entry.url) },
    ];
  }
  if (kind === 'source') {
    return [{ label: 'kind', value: highlightValue(snapshot.kind) }];
  }
  if (kind === 'expert') {
    const packages = snapshot.packages;
    return [{ label: 'packages', value: Array.isArray(packages) ? String(packages.length) : highlightValue(packages) }];
  }
  const id = firstNonEmpty(snapshot, SNAPSHOT_ID_KEYS);
  return id ? [{ label: 'id', value: id }] : [];
}

function atomFromLive(row: LiveReferenceRow): FrozenAtom {
  const snapshot = row.snapshot || unresolvedSnapshot(row.slot, row);
  return {
    slot: row.slot,
    kind: SLOT_KIND[row.slot] || 'other',
    template_id: row.id,
    template_name: row.name,
    enabled: row.enabled,
    dynamic: row.dynamic,
    error: row.error,
    catalog_path: row.path || null,
    highlights: row.highlights?.length
      ? row.highlights
      : highlightsFromSnapshot(row.slot, snapshot),
    snapshot,
  };
}

function atomFromRef(slot: string, id: string, dynamic = false): FrozenAtom {
  const snapshot = unresolvedSnapshot(slot, { id, name: id, enabled: true, dynamic });
  return {
    slot,
    kind: SLOT_KIND[slot] || 'other',
    template_id: id,
    template_name: id,
    enabled: true,
    dynamic,
    highlights: highlightsFromSnapshot(slot, snapshot),
    snapshot,
  };
}

/**
 * 以 payload.template_ref 为权威来源生成冻结组成；
 * liveRefs 仅用于补全名称 / 快照，不能反过来裁剪槽位。
 */
export function buildAgentResolvedComposition(
  payload: Record<string, unknown>,
  liveRefs?: LiveReferenceRow[] | null,
): AgentResolvedComposition {
  const liveByKey = new Map<string, LiveReferenceRow>();
  for (const row of liveRefs || []) {
    if (!row?.slot || !row?.id) continue;
    liveByKey.set(liveKey(row.slot, row.id), row);
  }

  const atoms: FrozenAtom[] = [];
  const seen = new Set<string>();
  const refs = (payload.template_ref || {}) as Record<string, string[]>;

  for (const [slot, values] of Object.entries(refs)) {
    for (const raw of values || []) {
      const text = String(raw || '').trim();
      if (!text) continue;
      const segments = parseRefChain(text).segments;
      const usable = segments.length
        ? segments
        : [{ mode: 'template' as const, templateId: text }];
      for (const segment of usable) {
        if (segment.mode !== 'template') {
          const key = liveKey(slot, text);
          if (seen.has(key)) continue;
          seen.add(key);
          const live = liveByKey.get(key);
          atoms.push(live ? atomFromLive(live) : atomFromRef(slot, text, true));
          continue;
        }
        const id = String(segment.templateId || '').trim();
        if (!id) continue;
        const key = liveKey(slot, id);
        if (seen.has(key)) continue;
        seen.add(key);
        const live = liveByKey.get(key);
        atoms.push(live ? atomFromLive(live) : atomFromRef(slot, id, false));
      }
    }
  }

  // 兜底：payload 里没有、但 liveRefs 仍有的条目（兼容旧数据）
  for (const row of liveRefs || []) {
    const key = liveKey(row.slot, row.id);
    if (seen.has(key)) continue;
    seen.add(key);
    atoms.push(atomFromLive(row));
  }

  const flags = (payload.data && typeof payload.data === 'object' && !Array.isArray(payload.data)
    ? payload.data
    : {}) as Record<string, unknown>;

  return {
    self: {
      ...payload,
      template_id: payload.template_id,
      template_name: payload.template_name,
      description: payload.description ?? null,
      enabled: payload.enabled ?? true,
      template_ref: payload.template_ref ?? {},
      custom_config: payload.custom_config ?? flags.custom_config ?? null,
      upload_local_skill: payload.upload_local_skill === true || flags.upload_local_skill === true,
      allow_skill_publish: payload.allow_skill_publish === true || flags.allow_skill_publish === true,
      allow_custom_connector: payload.allow_custom_connector === true || flags.allow_custom_connector === true,
    },
    atoms,
    groups: groupAtoms(atoms),
    note: i18n.t('agentVersionComposition.frozenNote'),
  };
}

export function isAgentResolvedComposition(value: unknown): value is AgentResolvedComposition {
  if (!value || typeof value !== 'object') return false;
  const row = value as AgentResolvedComposition;
  return Array.isArray(row.atoms) && Array.isArray(row.groups);
}

function liveRefsFromComposition(composition: AgentResolvedComposition): LiveReferenceRow[] {
  return composition.atoms.map((atom) => ({
    slot: atom.slot,
    id: atom.template_id,
    name: atom.template_name,
    enabled: atom.enabled,
    path: atom.catalog_path || undefined,
    error: atom.error ?? null,
    dynamic: !!atom.dynamic,
    highlights: atom.highlights,
    snapshot: atom.snapshot,
  }));
}

function isBackendSlotSnapshot(value: unknown): value is Record<string, unknown> {
  const row = asRecord(value);
  if (!row || isAgentResolvedComposition(row)) return false;
  return Object.values(row).some((item) => Array.isArray(item));
}

/** Convert published `{slot: [frozen rows]}` snapshots into live-ref rows. */
export function liveRefsFromBackendSnapshot(snapshot: unknown): LiveReferenceRow[] {
  if (!isBackendSlotSnapshot(snapshot)) return [];
  const rows: LiveReferenceRow[] = [];
  for (const [slot, value] of Object.entries(snapshot)) {
    if (!Array.isArray(value)) continue;
    for (const item of value) {
      const rec = asRecord(item);
      if (!rec) continue;
      const id = firstNonEmpty(rec, SNAPSHOT_ID_KEYS);
      if (!id) continue;
      rows.push({
        slot,
        id,
        name: firstNonEmpty(rec, SNAPSHOT_NAME_KEYS) || id,
        enabled: rec.enabled !== false,
        error: null,
        dynamic: false,
        highlights: highlightsFromSnapshot(slot, rec),
        snapshot: rec,
      });
    }
  }
  return rows;
}

function payloadFromBackendRefs(rows: LiveReferenceRow[]): Record<string, unknown> {
  const templateRef: Record<string, string[]> = {};
  for (const row of rows) {
    const list = templateRef[row.slot] || [];
    list.push(row.id);
    templateRef[row.slot] = list;
  }
  return { template_ref: templateRef };
}

/**
 * Show frozen snapshot details. Backend versions store `{slot: [rows]}`;
 * frozen compositions store `{atoms, groups}`. Fill missing slots from payload.template_ref.
 */
export function coerceAgentComposition(
  resolved: unknown,
  fallbackPayload?: Record<string, unknown> | null,
): AgentResolvedComposition | null {
  if (!fallbackPayload && isAgentResolvedComposition(resolved)) return resolved;
  const existing = isAgentResolvedComposition(resolved) ? resolved : null;
  const backendRefs = existing ? [] : liveRefsFromBackendSnapshot(resolved);
  const liveRefs = existing
    ? liveRefsFromComposition(existing)
    : backendRefs.length
      ? backendRefs
      : null;
  if (!fallbackPayload) {
    if (!liveRefs) return null;
    return buildAgentResolvedComposition(payloadFromBackendRefs(liveRefs), liveRefs);
  }
  return buildAgentResolvedComposition(fallbackPayload, liveRefs);
}
