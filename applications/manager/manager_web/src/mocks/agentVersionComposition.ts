/**
 * Agent 版本「原子配置组成」Mock 结构。
 * 发布时把 template_ref 解析为可读的冻结快照（仅前端，不落库）。
 *
 * 注意：不要在此处 import versionUxStore，以免与 publish 路径形成循环依赖。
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

function mockHighlights(slot: string, name: string, templateId: string): Array<{ label: string; value: string }> {
  const kind = SLOT_KIND[slot] || 'other';
  if (kind === 'model') {
    return [
      { label: 'provider', value: 'mock-provider' },
      { label: 'model_id', value: `mock/${name || templateId}`.slice(0, 48) },
    ];
  }
  if (kind === 'skill') {
    return [
      { label: 'skill_id', value: templateId.slice(0, 12) },
      { label: 'package', value: 'frozen@publish' },
    ];
  }
  if (kind === 'mcp') {
    return [
      { label: 'transport', value: 'streamable-http' },
      { label: 'url', value: 'https://mcp.example.local/mock' },
    ];
  }
  if (kind === 'policy' || kind === 'config') {
    return [{ label: 'scope', value: 'template' }];
  }
  return [{ label: 'id', value: templateId.slice(0, 16) }];
}

function mockSnapshot(slot: string, row: LiveReferenceRow): Record<string, unknown> {
  const kind = SLOT_KIND[slot] || 'other';
  const base = {
    template_id: row.id,
    template_name: row.name,
    enabled: row.enabled,
    slot,
  };
  if (kind === 'model') {
    return {
      ...base,
      model_provider: 'mock-provider',
      model_id: `mock/${row.name || row.id}`,
      model_type: slot === 'embedding_model' ? 'embedding' : 'chat',
      api_base: 'https://api.example.local/v1',
      // 故意不放 api_key
    };
  }
  if (kind === 'skill') {
    return {
      ...base,
      skill_id: row.id.slice(0, 12),
      package_url: 'mock://skill-package',
      version_id: 'frozen',
    };
  }
  if (kind === 'mcp') {
    return {
      ...base,
      mcp_entry: {
        name: row.name,
        transport: 'streamable-http',
        url: 'https://mcp.example.local/mock',
      },
    };
  }
  return base;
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

function atomFromLive(row: LiveReferenceRow): FrozenAtom {
  return {
    slot: row.slot,
    kind: SLOT_KIND[row.slot] || 'other',
    template_id: row.id,
    template_name: row.name,
    enabled: row.enabled,
    dynamic: row.dynamic,
    error: row.error,
    catalog_path: row.path || null,
    highlights: row.highlights?.length ? row.highlights : mockHighlights(row.slot, row.name, row.id),
    snapshot: row.snapshot || mockSnapshot(row.slot, row),
  };
}

function atomFromRef(slot: string, id: string, dynamic = false): FrozenAtom {
  return {
    slot,
    kind: SLOT_KIND[slot] || 'other',
    template_id: id,
    template_name: id,
    enabled: true,
    dynamic,
    highlights: mockHighlights(slot, id, id),
    snapshot: {
      template_id: id,
      template_name: id,
      enabled: true,
      slot,
      note: dynamic
        ? i18n.t('agentVersionComposition.unresolvedRuntimeRef')
        : i18n.t('agentVersionComposition.unresolvedRefId'),
    },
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

  const flags = (payload.data && typeof payload.data === 'object'
    ? payload.data
    : {}) as Record<string, unknown>;

  return {
    self: {
      template_id: payload.template_id,
      template_name: payload.template_name,
      description: payload.description ?? null,
      enabled: payload.enabled ?? true,
      template_ref: payload.template_ref ?? {},
      custom_config: payload.custom_config ?? flags.custom_config ?? null,
      upload_local_skill: flags.upload_local_skill === true,
      allow_skill_publish: flags.allow_skill_publish === true,
      allow_custom_connector: flags.allow_custom_connector === true,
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

/**
 * 展示时：优先用已冻结 snapshot，但按 payload.template_ref 补齐缺失槽位，
 * 避免旧版本/错误发布只留下模型与技能。
 */
export function coerceAgentComposition(
  resolved: unknown,
  fallbackPayload?: Record<string, unknown> | null,
): AgentResolvedComposition | null {
  if (!fallbackPayload && isAgentResolvedComposition(resolved)) return resolved;
  if (!fallbackPayload) return null;
  const existing = isAgentResolvedComposition(resolved) ? resolved : null;
  return buildAgentResolvedComposition(
    fallbackPayload,
    existing ? liveRefsFromComposition(existing) : null,
  );
}
