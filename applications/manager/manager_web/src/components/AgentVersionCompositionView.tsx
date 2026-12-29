import { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  coerceAgentComposition,
  type AgentResolvedComposition,
  type AtomGroupId,
  type FrozenAtom,
} from '../mocks/agentVersionComposition';
import { SLOT_HINT_PAGE_KEY, slotCatalogHref } from '../utils/slotCatalogNav';

const GROUP_LABEL: Record<AtomGroupId, string> = {
  models: 'agentVersionComposition.groups.models',
  // 业界常见统称 Tools：相对模型/护栏，涵盖 skill、MCP 连接器、专家包等可挂载能力
  capabilities: 'agentVersionComposition.groups.capabilities',
  guards: 'agentVersionComposition.groups.guards',
  other: 'agentVersionComposition.groups.other',
};

const FIELD_LABEL: Record<string, string> = {
  template_id: 'agentVersionComposition.fields.template_id',
  template_name: 'agentVersionComposition.fields.template_name',
  description: 'agentVersionComposition.fields.description',
  enabled: 'agentVersionComposition.fields.enabled',
  slot: 'agentVersionComposition.fields.slot',
  model_provider: 'agentVersionComposition.fields.model_provider',
  model_id: 'agentVersionComposition.fields.model_id',
  model_type: 'agentVersionComposition.fields.model_type',
  api_base: 'agentVersionComposition.fields.api_base',
  parameters: 'agentVersionComposition.fields.parameters',
  timeout: 'agentVersionComposition.fields.timeout',
  retry_count: 'agentVersionComposition.fields.retry_count',
  verify_ssl: 'agentVersionComposition.fields.verify_ssl',
  skill_id: 'agentVersionComposition.fields.skill_id',
  package_url: 'agentVersionComposition.fields.package_url',
  source_id: 'agentVersionComposition.fields.source_id',
  version_id: 'agentVersionComposition.fields.version_id',
  mcp_entry: 'agentVersionComposition.fields.mcp_entry',
  kind: 'agentVersionComposition.fields.kind',
  source_entry: 'agentVersionComposition.fields.source_entry',
  body: 'agentVersionComposition.fields.body',
  packages: 'agentVersionComposition.fields.packages',
  progressive_tool_enabled: 'agentVersionComposition.fields.progressive_tool_enabled',
  progressive_tool_optimize: 'agentVersionComposition.fields.progressive_tool_optimize',
  a4p_enabled: 'agentVersionComposition.fields.a4p_enabled',
  enable_kv_cache_affinity: 'agentVersionComposition.fields.enable_kv_cache_affinity',
  a2ui_enabled: 'agentVersionComposition.fields.a2ui_enabled',
  protocol_version: 'agentVersionComposition.fields.protocol_version',
  stream_validation_enabled: 'agentVersionComposition.fields.stream_validation_enabled',
  dev_smoke_tools_enabled: 'agentVersionComposition.fields.dev_smoke_tools_enabled',
  topic_enabled: 'agentVersionComposition.fields.topic_enabled',
  prompt_enabled: 'agentVersionComposition.fields.prompt_enabled',
  model: 'agentVersionComposition.fields.model',
  custom_config: 'agentVersionComposition.fields.custom_config',
  template_ref: 'agentVersionComposition.fields.template_ref',
  upload_local_skill: 'agentVersionComposition.fields.upload_local_skill',
  allow_skill_publish: 'agentVersionComposition.fields.allow_skill_publish',
  allow_custom_connector: 'agentVersionComposition.fields.allow_custom_connector',
  component: 'agentVersionComposition.fields.component',
  hook_type: 'agentVersionComposition.fields.hook_type',
  revision: 'agentVersionComposition.fields.revision',
};

type Props = {
  resolvedPayload?: unknown;
  fallbackPayload?: Record<string, unknown> | null;
  /** detail：版本弹窗完整字段；compact：摘要列表 */
  variant?: 'detail' | 'compact';
  emptyHint?: string;
  className?: string;
};

type NavItem =
  | { key: 'self'; kind: 'self' }
  | { key: string; kind: 'atom'; atom: FrozenAtom; groupId: AtomGroupId };

function fieldLabel(key: string, t: (key: string, opts?: Record<string, unknown>) => string): string {
  const mapped = FIELD_LABEL[key];
  return mapped ? t(mapped) : key;
}

function formatScalar(value: unknown, t: (key: string, opts?: Record<string, unknown>) => string): string {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value === 'boolean') return value ? t('common.yes') : t('common.no');
  if (typeof value === 'number' || typeof value === 'string') return String(value);
  return '';
}

function FieldValue({ value, t }: { value: unknown; t: (key: string, opts?: Record<string, unknown>) => string }) {
  const scalar = formatScalar(value, t);
  if (scalar) return <span>{scalar}</span>;
  return (
    <pre className="agent-version-field__json mono text-xs">
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

/** 完整字段表：展开 snapshot / self 的全部键值。 */
function FullFieldTable({
  data,
  t,
}: {
  data: Record<string, unknown>;
  t: (key: string, opts?: Record<string, unknown>) => string;
}) {
  const entries = Object.entries(data).filter(([key]) => key !== 'note' && key !== 'ref_version');
  if (!entries.length) {
    return <p className="text-sm text-muted">{t('agentVersionComposition.NoFields')}</p>;
  }
  return (
    <dl className="agent-version-fields">
      {entries.map(([key, value]) => (
        <div className="agent-version-fields__row" key={key}>
          <dt title={key}>{fieldLabel(key, t)}</dt>
          <dd>
            <FieldValue value={value} t={t} />
          </dd>
        </div>
      ))}
    </dl>
  );
}

function CompactAtomCard({
  atom,
  slotLabel,
}: {
  atom: FrozenAtom;
  slotLabel: string;
}) {
  return (
    <div className="agent-atom-card">
      <div className="agent-atom-card__main">
        <div className="agent-atom-card__meta">
          <span className="text-muted text-xs">{slotLabel}</span>
          <h3>{atom.template_name || atom.template_id}</h3>
          <p className="text-sm text-muted agent-atom-card__id">
            <code>{atom.template_id}</code>
          </p>
          {atom.highlights?.length ? (
            <dl className="agent-atom-card__highlights">
              {atom.highlights.map((row) => (
                <div key={`${row.label}-${row.value}`}>
                  <dt>{row.label}</dt>
                  <dd>{row.value}</dd>
                </div>
              ))}
            </dl>
          ) : null}
        </div>
      </div>
    </div>
  );
}

function DetailPane({
  composition,
  selected,
  t,
}: {
  composition: AgentResolvedComposition;
  selected: NavItem;
  t: (key: string, opts?: Record<string, unknown>) => string;
}) {
  if (selected.kind === 'self') {
    return (
      <div className="agent-version-detail__pane">
        <div className="agent-version-detail__pane-head">
          <div>
            <span className="text-muted text-xs">{t('agentVersionComposition.AgentTemplate')}</span>
            <h3>{String(composition.self.template_name || composition.self.template_id || '—')}</h3>
          </div>
        </div>
        <FullFieldTable data={composition.self} t={t} />
      </div>
    );
  }

  const atom = selected.atom;
  const slotLabel = t(`policies.templateRef.slots.${atom.slot}`, { defaultValue: atom.slot });
  const catalogHref = slotCatalogHref(atom.slot);
  const hintPageKey = SLOT_HINT_PAGE_KEY[atom.slot];
  const fields: Record<string, unknown> = {
    slot: slotLabel,
    ...atom.snapshot,
  };

  return (
    <div className="agent-version-detail__pane">
      <div className="agent-version-detail__pane-head">
        <div>
          <span className="text-muted text-xs">{slotLabel}</span>
          <h3>{atom.template_name || atom.template_id}</h3>
          <p className="text-sm text-muted mt-1">
            <code>{atom.template_id}</code>
          </p>
        </div>
        {catalogHref && hintPageKey ? (
          <div className="flex flex-wrap gap-2 justify-end">
            <a
              className="btn sm"
              href={catalogHref}
              target="_blank"
              rel="noopener noreferrer"
            >
              {t('guide.gotoPageLink', { page: t(hintPageKey) })} ↗
            </a>
          </div>
        ) : null}
      </div>
      {atom.error ? (
        <p className="text-danger text-sm mb-3" role="alert">
          {t('agentVersionComposition.ResourceCouldNotBeLoaded')}
          {atom.error}
        </p>
      ) : null}
      <FullFieldTable data={fields} t={t} />
    </div>
  );
}

function DetailLayout({
  composition,
  t,
}: {
  composition: AgentResolvedComposition;
  t: (key: string, opts?: Record<string, unknown>) => string;
}) {
  const navItems = useMemo<NavItem[]>(() => {
    const items: NavItem[] = [{ key: 'self', kind: 'self' }];
    for (const group of composition.groups) {
      for (const atom of group.atoms) {
        items.push({
          key: `${atom.slot}::${atom.template_id}`,
          kind: 'atom',
          atom,
          groupId: group.id,
        });
      }
    }
    return items;
  }, [composition]);

  const [selectedKey, setSelectedKey] = useState(navItems[0]?.key || 'self');
  const contentRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!navItems.some((item) => item.key === selectedKey)) {
      setSelectedKey(navItems[0]?.key || 'self');
    }
  }, [navItems, selectedKey]);

  useEffect(() => {
    // 切换左侧项时，右侧详情滚回顶部，避免还停在上一项的阅读位置
    contentRef.current?.scrollTo({ top: 0 });
  }, [selectedKey]);

  const selected = navItems.find((item) => item.key === selectedKey) || navItems[0];

  const selectItem = (key: string) => {
    setSelectedKey(key);
  };

  return (
    <div className="agent-version-detail">
      <aside className="agent-version-detail__nav" aria-label={t('agentVersionComposition.ConfigOutline')}>
        <button
          type="button"
          className={`agent-version-detail__nav-item${selected?.kind === 'self' ? ' is-active' : ''}`}
          onClick={() => selectItem('self')}
        >
          <strong>
            {String(composition.self.template_name || composition.self.template_id || '—')}
          </strong>
          <small className="text-muted">{t('agentVersionComposition.AgentTemplate')}</small>
        </button>
        {composition.groups.map((group) => (
          <div key={group.id} className="agent-version-detail__nav-group">
            <div className="agent-version-detail__nav-group-title">
              {t(GROUP_LABEL[group.id])}
              <span className="tag ml-2">{group.atoms.length}</span>
            </div>
            {group.atoms.map((atom) => {
              const key = `${atom.slot}::${atom.template_id}`;
              return (
                <button
                  key={key}
                  type="button"
                  className={`agent-version-detail__nav-item${selectedKey === key ? ' is-active' : ''}`}
                  onClick={() => selectItem(key)}
                >
                  <strong>{atom.template_name || atom.template_id}</strong>
                  <small className="text-muted">
                    {t(`policies.templateRef.slots.${atom.slot}`, { defaultValue: atom.slot })}
                  </small>
                </button>
              );
            })}
          </div>
        ))}
        {!composition.atoms.length ? (
          <p className="text-xs text-muted p-2">
            {t('agentVersionComposition.NoAtomicConfigs')}
          </p>
        ) : null}
      </aside>
      <div className="agent-version-detail__content" ref={contentRef}>
        {selected ? <DetailPane composition={composition} selected={selected} t={t} /> : null}
      </div>
    </div>
  );
}

function CompactBody({
  composition,
  t,
}: {
  composition: AgentResolvedComposition;
  t: (key: string, opts?: Record<string, unknown>) => string;
}) {
  if (!composition.atoms.length) {
    return (
      <p className="overview-empty" style={{ padding: '24px 12px' }}>
        {t('agentVersionComposition.ThisVersionHasNoAtomicConfigs')}
      </p>
    );
  }
  return (
    <div className="agent-composition">
      {composition.groups.map((group) => (
        <section key={group.id} className="agent-composition__group">
          <div className="agent-composition__group-head">
            <h3>
              {t(GROUP_LABEL[group.id])}
              <span className="tag ml-2">{group.atoms.length}</span>
            </h3>
          </div>
          <div className="agent-reference-list" style={{ marginTop: 8 }}>
            {group.atoms.map((atom, index) => (
              <CompactAtomCard
                key={`${atom.slot}-${atom.template_id}-${index}`}
                atom={atom}
                slotLabel={t(`policies.templateRef.slots.${atom.slot}`, { defaultValue: atom.slot })}
              />
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}

/** 展示某个 Agent 版本冻结的模型 / 技能等原子配置组成。 */
export function AgentVersionCompositionView({
  resolvedPayload,
  fallbackPayload,
  variant = 'detail',
  emptyHint,
  className,
}: Props) {
  const { t } = useTranslation();

  const composition = useMemo(
    () => coerceAgentComposition(resolvedPayload, fallbackPayload),
    [resolvedPayload, fallbackPayload],
  );

  if (!composition) {
    return (
      <p className="text-muted text-sm">
        {emptyHint || t('agentVersionComposition.NoFrozenCompositionToShow')}
      </p>
    );
  }

  return (
    <div className={className}>
      {variant === 'detail' ? (
        <DetailLayout composition={composition} t={t} />
      ) : (
        <CompactBody composition={composition} t={t} />
      )}
    </div>
  );
}
