import { useTranslation } from 'react-i18next';
import { Empty } from './Empty';
import { formatTime } from '../utils/format';
import { ClusterContentHeading } from '../pages/instance/ClusterContentHeading';
import type { ClusterVersionSnapshot } from '../mocks/clusterVersionUxStore';
import '../pages/instance/instanceAccessPanel/InstanceAdmissionSections.css';

const IA = 'instanceDetail.accessPanel.instance';

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' ? (value as Record<string, unknown>) : {};
}

function subjectId(row: Record<string, unknown>): string {
  return String(row.subject_id || row.user_id || row.org_id || row.group_id || '—');
}

function displayName(row: Record<string, unknown>, fallbackId: string): string {
  const name = row.user_name || row.org_name || row.display_name || row.name;
  return name ? String(name) : fallbackId;
}

function loginPolicyLabel(
  value: unknown,
  t: (key: string) => string,
): string {
  if (value === 'allow') return t(`${IA}.loginAllow`);
  if (value === 'deny') return t(`${IA}.loginDeny`);
  return value ? String(value) : '—';
}

function enabledLabel(enabled: unknown, t: (key: string) => string): string {
  return enabled === false ? t('common.disabled') : t('common.enabled');
}

function matchExprText(value: unknown): string {
  if (value == null) return '—';
  if (typeof value === 'string') return value || '—';
  try {
    return JSON.stringify(value);
  } catch {
    return '—';
  }
}

/** 历史版本：集群准入（组织 + 用户），布局对齐正式准入页。 */
export function ClusterAdmissionHistoryView({
  snapshot,
}: {
  snapshot: ClusterVersionSnapshot;
}) {
  const { t } = useTranslation();
  const users = snapshot.admission.users.map(asRecord);
  const orgs = snapshot.admission.orgs.map(asRecord);

  const renderGrantTable = (
    rows: Record<string, unknown>[],
    nameLabel: string,
    emptyText: string,
  ) => (
    <div className="cluster-admission-section__table">
      <div className="overflow-x-auto">
        <table className="table w-max min-w-full">
          <thead>
            <tr>
              <th style={{ width: 32 }} aria-hidden="true" />
              <th>{nameLabel}</th>
              <th>{t(`${IA}.grantedBy`)}</th>
              <th>{t(`${IA}.loginPolicy`)}</th>
              <th>{t(`${IA}.expiresAt`)}</th>
              <th>{t('common.enabled')}</th>
              <th>{t('common.updatedAt')}</th>
              <th className="whitespace-nowrap min-w-[6rem]">{t('common.actions')}</th>
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td colSpan={8}><Empty text={emptyText} /></td>
              </tr>
            ) : (
              rows.map((row, index) => {
                const id = subjectId(row);
                return (
                  <tr key={`${id}-${index}`}>
                    <td>
                      <input type="checkbox" disabled aria-hidden="true" />
                    </td>
                    <td>
                      <div>{displayName(row, id)}</div>
                      <div className="text-xs text-muted mono">{id}</div>
                    </td>
                    <td>{String(row.granted_by || '—')}</td>
                    <td>{loginPolicyLabel(row.login_policy, t)}</td>
                    <td>
                      {row.expires_at
                        ? formatTime(String(row.expires_at))
                        : t(`${IA}.neverExpires`)}
                    </td>
                    <td>
                      <span className="tag">{enabledLabel(row.enabled, t)}</span>
                    </td>
                    <td>
                      {row.updated_at ? formatTime(String(row.updated_at)) : '—'}
                    </td>
                    <td className="text-muted text-sm">{t('clusterOtherSettingsHistory.readOnly')}</td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
    </div>
  );

  return (
    <div className="cluster-admission">
      <section className="cluster-admission-section" aria-labelledby="cluster-admission-orgs-title">
        <div className="flex min-w-0 flex-col">
          <div className="page-header cluster-admission-section__header w-full min-w-0 flex-wrap items-start gap-y-3">
            <div className="cluster-admission-section__heading">
              <h3 id="cluster-admission-orgs-title" className="cluster-admission-section__title">
                {t(`${IA}.orgs`)}
                <span className="tag ml-2">{orgs.length}</span>
              </h3>
              <p className="cluster-admission-section__description">{t(`${IA}.orgsHint`)}</p>
            </div>
            <div className="cluster-admission-section__actions flex min-w-0 flex-wrap items-center justify-end gap-2">
              <span className="tag">{t('clusterOtherSettingsHistory.historyReadOnly')}</span>
            </div>
          </div>
          {renderGrantTable(orgs, t(`${IA}.orgName`), t(`${IA}.noOrgs`))}
        </div>
      </section>

      <section className="cluster-admission-section" aria-labelledby="cluster-admission-users-title">
        <div className="flex min-w-0 flex-col">
          <div className="page-header cluster-admission-section__header w-full min-w-0 flex-wrap items-start gap-y-3">
            <div className="cluster-admission-section__heading">
              <h3 id="cluster-admission-users-title" className="cluster-admission-section__title">
                {t(`${IA}.users`)}
                <span className="tag ml-2">{users.length}</span>
              </h3>
              <p className="cluster-admission-section__description">{t(`${IA}.usersHint`)}</p>
            </div>
            <div className="cluster-admission-section__actions flex min-w-0 flex-wrap items-center justify-end gap-2">
              <span className="tag">{t('clusterOtherSettingsHistory.historyReadOnly')}</span>
            </div>
          </div>
          {renderGrantTable(users, t(`${IA}.userName`), t(`${IA}.noUsers`))}
        </div>
      </section>
    </div>
  );
}

/** 历史版本：Agent 资源，布局对齐正式 Agent 资源页。 */
export function ClusterAgentHistoryView({
  snapshot,
}: {
  snapshot: ClusterVersionSnapshot;
}) {
  const { t } = useTranslation();
  const rows = snapshot.agents;
  const ar = 'instanceDetail.resourcePanel.agent';
  const allMatchLabel = t(`${ar}.scopeAll`);

  return (
    <div className="cluster-resource-list flex min-w-0 flex-col gap-4">
      <div className="page-header cluster-resource-list__header w-full min-w-0 flex-wrap items-start gap-y-3">
        <ClusterContentHeading section="agentResources" />
        <div className="cluster-resource-list__actions">
          <span className="tag">{t('clusterOtherSettingsHistory.historyReadOnly')}</span>
        </div>
      </div>
      <div className="card !p-0">
        <div className="overflow-x-auto">
          <table className="table w-max min-w-full">
            <thead>
              <tr>
                <th style={{ width: 32 }} aria-hidden="true" />
                <th>{t(`${ar}.resourceName`)}</th>
                <th>{t(`${ar}.resourceDesc`)}</th>
                <th>{t(`${ar}.agentTemplate`)}</th>
                <th>{t(`${ar}.scopeLabel`)}</th>
                <th>{t(`${ar}.grantedBy`)}</th>
                <th>{t(`${ar}.expiresAt`)}</th>
                <th>{t('common.enabled')}</th>
                <th>{t('common.updatedAt')}</th>
                <th className="whitespace-nowrap min-w-[6rem]">{t('common.actions')}</th>
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <tr><td colSpan={10}><Empty text={t('common.empty')} /></td></tr>
              ) : (
                rows.map((row) => {
                  const rec = asRecord(row);
                  const scope = matchExprText(rec.match_expr);
                  return (
                    <tr key={row.resource_id}>
                      <td>
                        <input type="checkbox" disabled aria-hidden="true" />
                      </td>
                      <td>
                        <div>{row.resource_name || '—'}</div>
                        <div className="text-xs text-muted mono">{row.resource_id}</div>
                      </td>
                      <td>{String(rec.resource_desc || '—')}</td>
                      <td>
                        <code>{row.ref_template_id}</code>
                        {rec.ref_version ? <span className="tag ml-2">{String(rec.ref_version)}</span> : null}
                      </td>
                      <td className="text-sm">{scope === '—' ? allMatchLabel : scope}</td>
                      <td>{String(rec.granted_by || '—')}</td>
                      <td>
                        {row.expires_at
                          ? formatTime(String(row.expires_at))
                          : t(`${ar}.neverExpires`)}
                      </td>
                      <td>
                        <span className="tag">{enabledLabel(row.enabled, t)}</span>
                      </td>
                      <td>
                        {rec.updated_at ? formatTime(String(rec.updated_at)) : '—'}
                      </td>
                      <td className="text-muted text-sm">{t('clusterOtherSettingsHistory.readOnly')}</td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

/** 历史版本：运行资源，布局对齐正式运行资源页。 */
export function ClusterRuntimeHistoryView({
  snapshot,
}: {
  snapshot: ClusterVersionSnapshot;
}) {
  const { t } = useTranslation();
  const rows = snapshot.runtimes;
  const sr = 'instanceDetail.resourcePanel.serviceResource';
  const allMatchLabel = t(`${sr}.scopeAll`);

  return (
    <div className="cluster-resource-list flex min-w-0 flex-col gap-4">
      <div className="page-header cluster-resource-list__header w-full min-w-0 flex-wrap items-start gap-y-3">
        <ClusterContentHeading section="serviceResources" />
        <div className="cluster-resource-list__actions">
          <span className="tag">{t('clusterOtherSettingsHistory.historyReadOnly')}</span>
        </div>
      </div>
      <div className="card !p-0">
        <div className="overflow-x-auto">
          <table className="table w-max min-w-full">
            <thead>
              <tr>
                <th style={{ width: 32 }} aria-hidden="true" />
                <th>{t(`${sr}.resourceName`)}</th>
                <th>{t(`${sr}.resourceDesc`)}</th>
                <th>{t(`${sr}.template`)}</th>
                <th>{t(`${sr}.scopeLabel`)}</th>
                <th>{t(`${sr}.priority`)}</th>
                <th>{t(`${sr}.grantedBy`)}</th>
                <th>{t(`${sr}.expiresAt`)}</th>
                <th>{t('common.enabled')}</th>
                <th>{t('common.updatedAt')}</th>
                <th className="whitespace-nowrap min-w-[6rem]">{t('common.actions')}</th>
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <tr><td colSpan={11}><Empty text={t('common.empty')} /></td></tr>
              ) : (
                rows.map((row) => {
                  const rec = asRecord(row);
                  const scope = matchExprText(rec.match_expr);
                  return (
                    <tr key={row.resource_id}>
                      <td>
                        <input type="checkbox" disabled aria-hidden="true" />
                      </td>
                      <td>
                        <div>{row.resource_name || '—'}</div>
                        <div className="text-xs text-muted mono">{row.resource_id}</div>
                      </td>
                      <td>{String(rec.resource_desc || '—')}</td>
                      <td>
                        <code>{row.ref_template_id}</code>
                        {rec.ref_version ? <span className="tag ml-2">{String(rec.ref_version)}</span> : null}
                      </td>
                      <td className="text-sm">{scope === '—' ? allMatchLabel : scope}</td>
                      <td>{typeof row.priority === 'number' ? row.priority : '—'}</td>
                      <td>{String(rec.granted_by || '—')}</td>
                      <td>
                        {row.expires_at
                          ? formatTime(String(row.expires_at))
                          : t(`${sr}.neverExpires`)}
                      </td>
                      <td>
                        <span className="tag">{enabledLabel(row.enabled, t)}</span>
                      </td>
                      <td>
                        {rec.updated_at ? formatTime(String(rec.updated_at)) : '—'}
                      </td>
                      <td className="text-muted text-sm">{t('clusterOtherSettingsHistory.readOnly')}</td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

/** 历史版本：连接状态基本信息（对齐连接信息卡片）。 */
export function ClusterStatusHistoryView({
  snapshot,
}: {
  snapshot: ClusterVersionSnapshot;
}) {
  const { t } = useTranslation();

  const endpoints = [
    { label: 'Gateway', value: snapshot.gateway_host || '' },
    { label: 'Runtime', value: snapshot.runtime_host || '' },
  ];

  return (
    <div className="flex flex-col gap-4">
      <div className="page-header cluster-resource-list__header w-full min-w-0 flex-wrap items-start gap-y-3">
        <ClusterContentHeading section="status" />
        <div className="cluster-resource-list__actions">
          <span className="tag">{t('clusterOtherSettingsHistory.historyReadOnly')}</span>
        </div>
      </div>

      <div className="card">
        <div className="card-header">
          <div className="card-title">{t('instanceDetail.connectivity')}</div>
        </div>
        <div className="connectivity-card__grid">
          {endpoints.map((item) => {
            const empty = !item.value.trim();
            return (
              <div key={item.label} className="connectivity-endpoint">
                <div className="connectivity-endpoint__top">
                  <span className="connectivity-endpoint__label">{item.label}</span>
                  <div className="connectivity-endpoint__actions">
                    <span className="tag">{t('clusterOtherSettingsHistory.readOnly')}</span>
                  </div>
                </div>
                <p
                  className={`connectivity-endpoint__value${empty ? ' is-empty' : ''}`}
                  title={item.value || undefined}
                >
                  {empty ? '—' : item.value}
                </p>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}

/** 工作台 / 其它设置：快照未覆盖时保留原页，仅提示。 */
export function ClusterHistoryUnsupportedNote() {
  const { t } = useTranslation();
  return (
    <p className="text-sm text-muted" role="status">
      {t('clusterVersionHistory.workbenchIsOutsideTheHistorySnapshot')}
    </p>
  );
}
