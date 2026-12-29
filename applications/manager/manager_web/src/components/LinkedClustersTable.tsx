import { useTranslation } from 'react-i18next';
import { Empty } from './Empty';
import { MockBindingVersionBadge } from './MockResourceVersionPanel';
import { bindingExpiry } from '../utils/agentDraft';
import { formatTime } from '../utils/format';
import { matchExprToEditorString } from '../utils/matchExpr';

type LinkedClusterResource = {
  resource_id: string;
  resource_name?: string | null;
  ref_version?: string | null;
  match_expr: string | string[] | null | undefined;
  expires_at: string | null;
  enabled: boolean;
  priority?: number;
};

export type LinkedClusterGroup = {
  instance: {
    cluster_id: string;
    cluster_name: string;
  };
  resources: LinkedClusterResource[];
  error: string | null;
  clusterVersion?: string | null;
};

type LinkedClusterRow =
  | { kind: 'error'; group: LinkedClusterGroup; resource: null }
  | { kind: 'resource'; group: LinkedClusterGroup; resource: LinkedClusterResource };

type LinkedClustersTableProps = {
  groups: LinkedClusterGroup[];
  loading: boolean;
  error?: string | null;
  templateKind: 'agent_template' | 'service_config_template';
  templateId: string;
  fallbackName: string;
  onOpenCluster: (clusterId: string) => void;
};

export function LinkedClustersTable({
  groups,
  loading,
  error,
  templateKind,
  templateId,
  fallbackName,
  onOpenCluster,
}: LinkedClustersTableProps) {
  const { t } = useTranslation();
  const runtime = templateKind === 'service_config_template';
  const resourceNs = runtime
    ? 'instanceDetail.resourcePanel.serviceResource'
    : 'instanceDetail.resourcePanel.agent';
  const emptyScopeLabel = t(`${resourceNs}.scopeAll`);
  const colSpan = runtime ? 8 : 7;

  const clusterNameCell = (group: LinkedClusterGroup) => {
    const { instance } = group;
    const clusterVersion = (group.clusterVersion || '').trim();
    return (
      <td className="align-top">
        <div className="flex flex-wrap items-center gap-2">
          <div className="text-text-strong font-medium break-words">
            {instance.cluster_name}
          </div>
          {clusterVersion ? (
            <span className="tag" title={t('clusterVersion.effective')}>
              {clusterVersion}
            </span>
          ) : null}
        </div>
        <div className="text-[11px] text-muted mono break-all" title={instance.cluster_id}>
          {instance.cluster_id}
        </div>
      </td>
    );
  };
  const rows: LinkedClusterRow[] = [];
  for (const group of groups) {
    if (group.error) {
      rows.push({ kind: 'error', group, resource: null });
      continue;
    }
    for (const resource of group.resources) {
      rows.push({ kind: 'resource', group, resource });
    }
  }

  return (
    <div className="card !p-0">
      {loading ? (
        <div className="p-4 text-sm text-muted" role="status">
          {t('agentDetail.checkingInstanceBindings')}
        </div>
      ) : error ? (
        <div className="p-4 text-sm text-danger" role="alert">
          {error}
        </div>
      ) : (
        <div className="overflow-x-auto">
          <table className="table w-max min-w-full">
            <thead>
              <tr>
                <th>{t('agentDetail.templateVersion')}</th>
                <th>{t('agentDetail.clusterName')}</th>
                <th>{t(`${resourceNs}.resourceName`)}</th>
                <th>{t(`${resourceNs}.scopeLabel`)}</th>
                {runtime ? <th>{t(`${resourceNs}.priority`)}</th> : null}
                <th>{t(`${resourceNs}.expiresAt`)}</th>
                <th>{t('common.enabled')}</th>
                <th className="whitespace-nowrap min-w-[6rem]">{t('common.actions')}</th>
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <tr>
                  <td colSpan={colSpan}>
                    <Empty text={t('agentDetail.notBoundToAnyClusterYet')} />
                  </td>
                </tr>
              ) : (
                rows.map(({ kind, group, resource }) => {
                  const { instance } = group;
                  if (kind === 'error' || !resource) {
                    return (
                      <tr key={`error:${instance.cluster_id}`}>
                        <td className="align-top whitespace-nowrap text-muted">—</td>
                        {clusterNameCell(group)}
                        <td colSpan={colSpan - 3} className="text-sm text-danger" role="alert">
                          {group.error}
                        </td>
                        <td className="whitespace-nowrap min-w-[6rem]">
                          <button
                            type="button"
                            className="btn sm ghost"
                            onClick={() => onOpenCluster(instance.cluster_id)}
                          >
                            {t('agentDetail.openCluster')}
                          </button>
                        </td>
                      </tr>
                    );
                  }
                  const expiryState = bindingExpiry(resource.expires_at);
                  const scopeText = matchExprToEditorString(resource.match_expr) || emptyScopeLabel;
                  const expiryText =
                    expiryState === 'expired'
                      ? t('clusterWizard.admission.expired')
                      : expiryState === 'unknown'
                        ? t('agentDetail.invalidExpiry')
                        : resource.expires_at
                          ? formatTime(resource.expires_at)
                          : t(`${resourceNs}.neverExpires`);
                  return (
                    <tr key={`${instance.cluster_id}:${resource.resource_id}`}>
                      <td className="align-top whitespace-nowrap">
                        <MockBindingVersionBadge
                          clusterId={instance.cluster_id}
                          resourceId={resource.resource_id}
                          templateKind={templateKind}
                          templateId={templateId}
                          refVersion={resource.ref_version}
                        />
                      </td>
                      {clusterNameCell(group)}
                      <td className="align-top">
                        <div className="text-text-strong font-medium break-words">
                          {resource.resource_name || fallbackName}
                        </div>
                        <div className="text-[11px] text-muted mono break-all" title={resource.resource_id}>
                          {resource.resource_id}
                        </div>
                      </td>
                      <td
                        className="mono text-[11px] text-muted max-w-[14rem]"
                        title={scopeText}
                      >
                        {scopeText}
                      </td>
                      {runtime ? (
                        <td className="whitespace-nowrap">
                          <span className="pill accent mono text-[11px] tabular-nums">
                            {resource.priority ?? 0}
                          </span>
                        </td>
                      ) : null}
                      <td className="text-[11px] text-muted whitespace-nowrap">
                        {expiryState === 'expired' || expiryState === 'unknown' ? (
                          <span className="tag">{expiryText}</span>
                        ) : (
                          expiryText
                        )}
                      </td>
                      <td className="whitespace-nowrap">
                        <span className="tag">
                          {resource.enabled ? t('common.enabled') : t('common.disabled')}
                        </span>
                      </td>
                      <td className="whitespace-nowrap min-w-[6rem]">
                        <button
                          type="button"
                          className="btn sm ghost"
                          onClick={() => onOpenCluster(instance.cluster_id)}
                        >
                          {t('agentDetail.openCluster')}
                        </button>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
