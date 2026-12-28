import { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  coerceRuntimeComposition,
  isRuntimeResolvedComposition,
  runtimeCompositionNeedsUpgrade,
  type FrozenContainer,
  type RuntimeContainerGroupId,
  type RuntimeResolvedComposition,
} from '../mocks/runtimeVersionComposition';
import { loadRuntimeContainers } from '../services/agentWorkspace';
import type { ContainerTemplate } from '../types';

const GROUP_LABEL: Record<RuntimeContainerGroupId, string> = {
  main: 'runtimeVersionComposition.groups.main',
  sidecar: 'runtimeVersionComposition.groups.sidecar',
  init: 'runtimeVersionComposition.groups.init',
};

const FIELD_LABEL: Record<string, string> = {
  template_id: 'runtimeVersionComposition.fields.template_id',
  template_name: 'runtimeVersionComposition.fields.template_name',
  description: 'runtimeVersionComposition.fields.description',
  enabled: 'runtimeVersionComposition.fields.enabled',
  namespace: 'runtimeVersionComposition.fields.namespace',
  node_name: 'runtimeVersionComposition.fields.node_name',
  fs_group: 'runtimeVersionComposition.fields.fs_group',
  pod_name: 'runtimeVersionComposition.fields.pod_name',
  sse_path: 'runtimeVersionComposition.fields.sse_path',
  main_container_id: 'runtimeVersionComposition.fields.main_container_id',
  sidecar_container_ids: 'runtimeVersionComposition.fields.sidecar_container_ids',
  init_sidecar_container_ids: 'runtimeVersionComposition.fields.init_sidecar_container_ids',
  main_image: 'runtimeVersionComposition.fields.main_image',
  min_idle_pods: 'runtimeVersionComposition.fields.min_idle_pods',
  pod_concurrency: 'runtimeVersionComposition.fields.pod_concurrency',
  scope_concurrency: 'runtimeVersionComposition.fields.scope_concurrency',
  pod_ttl: 'runtimeVersionComposition.fields.pod_ttl',
  session_ttl: 'runtimeVersionComposition.fields.session_ttl',
  message_timeout: 'runtimeVersionComposition.fields.message_timeout',
  ready_timeout: 'runtimeVersionComposition.fields.ready_timeout',
  ready_poll_interval: 'runtimeVersionComposition.fields.ready_poll_interval',
  periodic_refresh_enabled: 'runtimeVersionComposition.fields.periodic_refresh_enabled',
  periodic_refresh_times: 'runtimeVersionComposition.fields.periodic_refresh_times',
  periodic_refresh_timezone: 'runtimeVersionComposition.fields.periodic_refresh_timezone',
  volumes: 'runtimeVersionComposition.fields.volumes',
  pod_labels: 'runtimeVersionComposition.fields.pod_labels',
  data: 'runtimeVersionComposition.fields.data',
  container_id: 'runtimeVersionComposition.fields.container_id',
  name: 'runtimeVersionComposition.fields.name',
  image: 'runtimeVersionComposition.fields.image',
  image_pull_policy: 'runtimeVersionComposition.fields.image_pull_policy',
  ports: 'runtimeVersionComposition.fields.ports',
  env: 'runtimeVersionComposition.fields.env',
  env_from: 'runtimeVersionComposition.fields.env_from',
  resources: 'runtimeVersionComposition.fields.resources',
  volume_mounts: 'runtimeVersionComposition.fields.volume_mounts',
  security_context: 'runtimeVersionComposition.fields.security_context',
  readiness_probe: 'runtimeVersionComposition.fields.readiness_probe',
  command: 'runtimeVersionComposition.fields.command',
  args: 'runtimeVersionComposition.fields.args',
  restart_policy: 'runtimeVersionComposition.fields.restart_policy',
  role: 'runtimeVersionComposition.fields.role',
  error: 'runtimeVersionComposition.fields.error',
  note: 'runtimeVersionComposition.fields.note',
};

type Props = {
  resolvedPayload?: unknown;
  fallbackPayload?: Record<string, unknown> | null;
  catalog?: ContainerTemplate[] | null;
  emptyHint?: string;
  className?: string;
};

type NavItem =
  | { key: 'self'; kind: 'self' }
  | { key: string; kind: 'container'; container: FrozenContainer };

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

function FullFieldTable({
  data,
  t,
}: {
  data: Record<string, unknown>;
  t: (key: string, opts?: Record<string, unknown>) => string;
}) {
  const entries = Object.entries(data).filter(([key]) => key !== 'note' && key !== 'ref_version');
  if (!entries.length) {
    return <p className="text-sm text-muted">{t('runtimeVersionComposition.NoFields')}</p>;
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

function roleLabel(role: FrozenContainer['role'], t: (key: string, opts?: Record<string, unknown>) => string): string {
  return t(GROUP_LABEL[role]);
}

function DetailPane({
  composition,
  selected,
  t,
}: {
  composition: RuntimeResolvedComposition;
  selected: NavItem;
  t: (key: string, opts?: Record<string, unknown>) => string;
}) {
  if (selected.kind === 'self') {
    return (
      <div className="agent-version-detail__pane">
        <div className="agent-version-detail__pane-head">
          <div>
            <span className="text-muted text-xs">{t('runtimeVersionComposition.RuntimeTemplate')}</span>
            <h3>{String(composition.self.template_name || composition.self.template_id || '—')}</h3>
          </div>
        </div>
        <FullFieldTable data={composition.self} t={t} />
      </div>
    );
  }

  const container = selected.container;
  return (
    <div className="agent-version-detail__pane">
      <div className="agent-version-detail__pane-head">
        <div>
          <span className="text-muted text-xs">{roleLabel(container.role, t)}</span>
          <h3>{container.template_name || container.container_id}</h3>
          <p className="text-sm text-muted mt-1">
            <code>{container.template_id}</code>
            {container.container_id && container.container_id !== container.template_id
              ? <> · <code>{container.container_id}</code></>
              : null}
          </p>
        </div>
        <div className="flex flex-wrap gap-2 justify-end">
          <a
            className="btn sm"
            href="/manager/container-templates"
            target="_blank"
            rel="noopener noreferrer"
          >
            {t('runtimeVersionComposition.OpenContainerTemplates')} ↗
          </a>
        </div>
      </div>
      {container.error ? (
        <p className="text-danger text-sm mb-3" role="alert">
          {t('runtimeVersionComposition.ResourceCouldNotBeLoaded')}
          {container.error}
        </p>
      ) : null}
      <FullFieldTable
        data={{
          role: roleLabel(container.role, t),
          ...container.snapshot,
        }}
        t={t}
      />
    </div>
  );
}

function DetailLayout({
  composition,
  t,
}: {
  composition: RuntimeResolvedComposition;
  t: (key: string, opts?: Record<string, unknown>) => string;
}) {
  const navItems = useMemo<NavItem[]>(() => {
    const items: NavItem[] = [{ key: 'self', kind: 'self' }];
    for (const group of composition.groups) {
      for (const container of group.containers) {
        items.push({
          key: `${container.role}::${container.container_id}`,
          kind: 'container',
          container,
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
    contentRef.current?.scrollTo({ top: 0 });
  }, [selectedKey]);

  const selected = navItems.find((item) => item.key === selectedKey) || navItems[0];

  return (
    <div className="agent-version-detail">
      <aside className="agent-version-detail__nav" aria-label={t('runtimeVersionComposition.ConfigOutline')}>
        <button
          type="button"
          className={`agent-version-detail__nav-item${selected?.kind === 'self' ? ' is-active' : ''}`}
          onClick={() => setSelectedKey('self')}
        >
          <strong>
            {String(composition.self.template_name || composition.self.template_id || '—')}
          </strong>
          <small className="text-muted">{t('runtimeVersionComposition.RuntimeTemplate')}</small>
        </button>
        {composition.groups.map((group) => (
          <div key={group.id} className="agent-version-detail__nav-group">
            <div className="agent-version-detail__nav-group-title">
              {t(GROUP_LABEL[group.id])}
              <span className="tag ml-2">{group.containers.length}</span>
            </div>
            {group.containers.map((container) => {
              const key = `${container.role}::${container.container_id}`;
              return (
                <button
                  key={key}
                  type="button"
                  className={`agent-version-detail__nav-item${selectedKey === key ? ' is-active' : ''}`}
                  onClick={() => setSelectedKey(key)}
                >
                  <strong>{container.template_name || container.container_id}</strong>
                  <small className="text-muted">{roleLabel(container.role, t)}</small>
                </button>
              );
            })}
          </div>
        ))}
        {!composition.containers.length ? (
          <p className="text-xs text-muted p-2">
            {t('runtimeVersionComposition.NoContainerTemplates')}
          </p>
        ) : null}
      </aside>
      <div className="agent-version-detail__content" ref={contentRef}>
        {selected ? <DetailPane composition={composition} selected={selected} t={t} /> : null}
      </div>
    </div>
  );
}

/** 展示某个运行时模板版本冻结的自身配置与关联容器。 */
export function RuntimeVersionCompositionView({
  resolvedPayload,
  fallbackPayload,
  catalog,
  emptyHint,
  className,
}: Props) {
  const { t } = useTranslation();
  const [loadedCatalog, setLoadedCatalog] = useState<ContainerTemplate[] | null>(catalog ?? null);

  useEffect(() => {
    if (catalog?.length) {
      setLoadedCatalog(catalog);
      return;
    }
    if (!runtimeCompositionNeedsUpgrade(resolvedPayload, true)) return;
    let cancelled = false;
    void loadRuntimeContainers()
      .then((rows) => {
        if (!cancelled) setLoadedCatalog(rows);
      })
      .catch(() => {
        if (!cancelled) setLoadedCatalog([]);
      });
    return () => {
      cancelled = true;
    };
  }, [catalog, resolvedPayload]);

  const composition = useMemo(() => {
    const payload = fallbackPayload || {};
    const payloadComplete = Boolean(payload.main_container_id || payload.template_name);
    const resolvedSelf = isRuntimeResolvedComposition(resolvedPayload) ? resolvedPayload.self : null;
    const fallback = payloadComplete
      ? fallbackPayload
      : resolvedSelf && (resolvedSelf.main_container_id || resolvedSelf.template_name)
        ? { ...resolvedSelf, ...payload }
        : fallbackPayload;
    return coerceRuntimeComposition(resolvedPayload, fallback, catalog || loadedCatalog);
  }, [resolvedPayload, fallbackPayload, catalog, loadedCatalog]);

  if (!composition) {
    return (
      <p className="text-muted text-sm">
        {emptyHint || t('runtimeVersionComposition.NoFrozenCompositionToShow')}
      </p>
    );
  }

  return (
    <div className={className}>
      <DetailLayout composition={composition} t={t} />
    </div>
  );
}
