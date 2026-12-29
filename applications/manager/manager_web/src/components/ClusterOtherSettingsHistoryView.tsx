import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useRouter } from '../router';
import {
  clusterSettingSections,
  type ClusterSettingSection,
} from '../utils/clusterNavigation';
import {
  normalizeOtherSettings,
  type ClusterOtherSettingsSnapshot,
  type ClusterVersionSnapshot,
} from '../mocks/clusterVersionUxStore';
import { Empty } from './Empty';
import '../pages/instance/ClusterOtherSettingsPanel.css';

type SettingMeta = {
  id: ClusterSettingSection;
  title: string;
  description: string;
};

type SettingGroup = {
  id: string;
  title: string;
  description: string;
  items: SettingMeta[];
};

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function pretty(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function KvBlock({ data }: { data: Record<string, unknown> | null }) {
  const { t } = useTranslation();
  if (!data) {
    return <Empty text={t('clusterOtherSettingsHistory.noConfigCapturedForThisVersion')} />;
  }
  const entries = Object.entries(data).filter(([key]) => !key.startsWith('_'));
  if (entries.length === 0) {
    return <Empty text={t('clusterOtherSettingsHistory.emptyConfig')} />;
  }
  return (
    <dl className="cluster-version-kv">
      {entries.map(([key, value]) => (
        <div key={key}>
          <dt className="mono">{key}</dt>
          <dd>
            {value == null || typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean'
              ? String(value ?? '—')
              : (
                <pre className="cluster-other-history__pre mono">{pretty(value)}</pre>
              )}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function ListTable({
  rows,
  columns,
  empty,
}: {
  rows: Record<string, unknown>[];
  columns: { key: string; label: string }[];
  empty: string;
}) {
  if (rows.length === 0) return <Empty text={empty} />;
  return (
    <div className="overflow-x-auto">
      <table className="table w-max min-w-full">
        <thead>
          <tr>
            {columns.map((col) => (
              <th key={col.key}>{col.label}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={String(row.rule_id || row.policy_id || row.id || index)}>
              {columns.map((col) => {
                const value = row[col.key];
                const text = value == null
                  ? '—'
                  : typeof value === 'object'
                    ? pretty(value)
                    : String(value);
                return (
                  <td key={col.key} className={typeof value === 'object' ? 'mono text-xs' : undefined}>
                    {text}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function sectionBody(
  id: ClusterSettingSection,
  snap: ClusterOtherSettingsSnapshot,
  t: (key: string) => string,
) {
  switch (id) {
    case 'log-masking':
      return (
        <ListTable
          rows={snap.log_masking_rules.map((row) => asRecord(row) || {})}
          columns={[
            { key: 'rule_name', label: t('instanceConfig.contentMasking.ruleTitle') },
            { key: 'pattern', label: t('clusterOtherSettingsHistory.pattern') },
            { key: 'replacement', label: t('clusterOtherSettingsHistory.replacement') },
            { key: 'priority', label: t('clusterWizard.resource.priority') },
            { key: 'enabled', label: t('common.enabled') },
          ]}
          empty={t('clusterOtherSettingsHistory.noLogMaskingRules')}
        />
      );
    case 'content-masking':
      return <KvBlock data={asRecord(snap.content_masking)} />;
    case 'logging':
      return <KvBlock data={asRecord(snap.logging)} />;
    case 'audit-log':
      return <KvBlock data={asRecord(snap.audit_log)} />;
    case 'workspace-quota':
      return (
        <ListTable
          rows={snap.workspace_quota_policies.map((row) => asRecord(row) || {})}
          columns={[
            { key: 'policy_name', label: t('instanceDetail.teamSwarmflow.policyName') },
            { key: 'priority', label: t('clusterWizard.resource.priority') },
            { key: 'limit_bytes', label: t('clusterOtherSettingsHistory.limit') },
            { key: 'enabled', label: t('common.enabled') },
          ]}
          empty={t('clusterOtherSettingsHistory.noWorkspaceQuotaPolicies')}
        />
      );
    case 'team-quota':
      return (
        <ListTable
          rows={snap.team_quota_policies.map((row) => asRecord(row) || {})}
          columns={[
            { key: 'policy_name', label: t('instanceDetail.teamSwarmflow.policyName') },
            { key: 'priority', label: t('clusterWizard.resource.priority') },
            { key: 'enabled', label: t('common.enabled') },
          ]}
          empty={t('clusterOtherSettingsHistory.noTeamQuotaPolicies')}
        />
      );
    case 'team-swarmflow':
      return (
        <ListTable
          rows={snap.team_swarmflow_policies.map((row) => asRecord(row) || {})}
          columns={[
            { key: 'policy_name', label: t('instanceDetail.teamSwarmflow.policyName') },
            { key: 'priority', label: t('clusterWizard.resource.priority') },
            { key: 'enabled', label: t('common.enabled') },
          ]}
          empty={t('clusterOtherSettingsHistory.noSwarmflowPolicies')}
        />
      );
    case 'other':
      return <KvBlock data={asRecord(snap.user_preference_default)} />;
    default:
      return <Empty text={t('clusterOtherSettingsHistory.unknownSection')} />;
  }
}

/** 历史版本：其他配置，布局对齐正式其他设置页（目录 + 卡片），内容只读。 */
export function ClusterOtherSettingsHistoryView({
  snapshot,
}: {
  snapshot: ClusterVersionSnapshot;
}) {
  const { t } = useTranslation();
  const { path, params, navigate } = useRouter();
  const other = normalizeOtherSettings(snapshot.other_settings);

  const requestedRaw = params.get('setting');
  const requested = requestedRaw === 'advanced' ? 'other' : requestedRaw;
  const initial = clusterSettingSections.includes(requested as ClusterSettingSection)
    ? (requested as ClusterSettingSection)
    : 'log-masking';
  const [active, setActive] = useState<ClusterSettingSection>(initial);
  const compactDirectory = useRef<HTMLLabelElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const sections = useRef<Partial<Record<ClusterSettingSection, HTMLElement>>>({});
  const pendingAnchor = useRef<ClusterSettingSection | null>(requested ? initial : null);
  const emittedQuery = useRef<string | null | undefined>(undefined);
  const route = useRef({ path, params, navigate });
  route.current = { path, params, navigate };

  const directoryOffset = useCallback((container: HTMLElement) => {
    const height = compactDirectory.current?.getBoundingClientRect().height || 0;
    return height ? height + (parseFloat(getComputedStyle(container).paddingTop) || 0) : 0;
  }, []);

  const writeAnchor = useCallback((id: ClusterSettingSection, replace: boolean) => {
    const current = route.current;
    if (!window.location.pathname.endsWith(current.path)) return;
    if (current.params.get('setting') === id) return;
    const query = new URLSearchParams(current.params);
    query.set('setting', id);
    emittedQuery.current = id;
    current.navigate(`${current.path}?${query}`, { replace });
  }, []);

  const alignAnchor = useCallback((id: ClusterSettingSection) => {
    const container = content.current?.closest<HTMLElement>('main.content');
    const section = sections.current[id];
    if (!container || !section) return;
    const top = section.getBoundingClientRect().top - container.getBoundingClientRect().top + container.scrollTop;
    const offset = directoryOffset(container) + 16;
    container.scrollTo({ top: Math.max(0, top - offset), behavior: 'auto' });
  }, [directoryOffset]);

  const locate = (id: ClusterSettingSection) => {
    pendingAnchor.current = id;
    setActive(id);
    alignAnchor(id);
    writeAnchor(id, false);
  };

  useEffect(() => {
    if (requested === emittedQuery.current) {
      emittedQuery.current = undefined;
      return;
    }
    if (!requested) {
      pendingAnchor.current = null;
      return;
    }
    if (!clusterSettingSections.includes(requested as ClusterSettingSection)) return;
    const id = requested as ClusterSettingSection;
    pendingAnchor.current = id;
    setActive(id);
    requestAnimationFrame(() => alignAnchor(id));
  }, [requested, alignAnchor]);

  const groups: SettingGroup[] = [
    {
      id: 'logs',
      title: t('redesign.otherSettings.logsGroupTitle'),
      description: t('redesign.otherSettings.logsGroupDesc'),
      items: [
        { id: 'log-masking', title: t('redesign.otherSettings.logMaskingTitle'), description: t('redesign.otherSettings.logMaskingDesc') },
        { id: 'content-masking', title: t('redesign.otherSettings.contentMaskingTitle'), description: t('redesign.otherSettings.contentMaskingDesc') },
        { id: 'logging', title: t('redesign.otherSettings.loggingTitle'), description: t('redesign.otherSettings.loggingDesc') },
        { id: 'audit-log', title: t('redesign.otherSettings.auditLogTitle'), description: t('redesign.otherSettings.auditLogDesc') },
      ],
    },
    {
      id: 'quotas',
      title: t('redesign.otherSettings.quotasGroupTitle'),
      description: t('redesign.otherSettings.quotasGroupDesc'),
      items: [
        { id: 'workspace-quota', title: t('redesign.otherSettings.workspaceQuotaTitle'), description: t('redesign.otherSettings.workspaceQuotaDesc') },
        { id: 'team-quota', title: t('redesign.otherSettings.teamQuotaTitle'), description: t('redesign.otherSettings.teamQuotaDesc') },
        { id: 'team-swarmflow', title: t('redesign.otherSettings.swarmflowTitle'), description: t('redesign.otherSettings.swarmflowDesc') },
      ],
    },
    {
      id: 'other-config',
      title: t('redesign.otherSettings.miscGroupTitle'),
      description: t('redesign.otherSettings.miscGroupDesc'),
      items: [
        { id: 'other', title: t('redesign.otherSettings.defaultLanguageTitle'), description: t('redesign.otherSettings.defaultLanguageDesc') },
      ],
    },
  ];

  return (
    <div className="flex min-w-0 flex-col gap-3">
      <div className="page-header cluster-resource-list__header w-full min-w-0 flex-wrap items-start gap-y-3">
        <div className="min-w-0">
          <h2 className="text-base font-semibold">
            {t('redesign.otherSettings.title')}
            <span className="tag ml-2">{t('clusterOtherSettingsHistory.historyReadOnly')}</span>
          </h2>
          <p className="text-sm text-muted">
            {t('clusterOtherSettingsHistory.frozenOtherSettingsSnapshotForThis')}
          </p>
        </div>
      </div>
      {other.capture_notes?.length ? (
        <p className="text-xs text-muted" role="note">
          {t('clusterOtherSettingsHistory.someSectionsFailedToCapture')}
          {other.capture_notes.join(' · ')}
        </p>
      ) : null}
      <section className="cluster-settings" aria-label={t('redesign.otherSettings.title')}>
        <div className="cluster-settings-layout">
          <label className="cluster-settings-compact-directory" ref={compactDirectory}>
            <span>{t('redesign.otherSettings.jumpToSetting')}</span>
            <select
              className="select"
              value={active}
              onChange={(event) => locate(event.target.value as ClusterSettingSection)}
            >
              {groups.map((group) => (
                <optgroup key={group.id} label={group.title}>
                  {group.items.map((item) => (
                    <option key={item.id} value={item.id}>{item.title}</option>
                  ))}
                </optgroup>
              ))}
            </select>
          </label>
          <nav className="cluster-settings-directory" aria-label={t('redesign.otherSettings.directory')}>
            {groups.map((group) => (
              <div className="cluster-settings-directory__group" key={group.id}>
                <h3>{group.title}</h3>
                {group.items.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    className={`cluster-settings-directory__item ${active === item.id ? 'active' : ''}`}
                    aria-current={active === item.id ? 'location' : undefined}
                    aria-controls={`cluster-setting-${item.id}`}
                    onClick={() => locate(item.id)}
                  >
                    <span>{item.title}</span>
                  </button>
                ))}
              </div>
            ))}
          </nav>
          <div className="cluster-settings-scroll" role="region" aria-label={t('redesign.otherSettings.content')}>
            <div className="cluster-settings-content" ref={content}>
              {groups.map((group) => (
                <div className="cluster-settings-group" key={group.id}>
                  <header className="cluster-settings-group__header">
                    <h3>{group.title}</h3>
                    <p>{group.description}</p>
                  </header>
                  {group.items.map((item) => (
                    <section
                      id={`cluster-setting-${item.id}`}
                      key={item.id}
                      ref={(node) => {
                        if (node) sections.current[item.id] = node;
                      }}
                      className="cluster-setting-card"
                      aria-labelledby={`cluster-setting-title-${item.id}`}
                    >
                      <header className="cluster-setting-card__header">
                        <div>
                          <h4 id={`cluster-setting-title-${item.id}`}>{item.title}</h4>
                          <p>{item.description}</p>
                        </div>
                        <span className="tag">{t('clusterOtherSettingsHistory.readOnly')}</span>
                      </header>
                      <div className="cluster-setting-card__body">
                        {sectionBody(item.id, other, t)}
                      </div>
                    </section>
                  ))}
                </div>
              ))}
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
