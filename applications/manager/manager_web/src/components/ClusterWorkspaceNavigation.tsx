import { useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { useRouter } from '../router';
import { useClusterGuideStatus } from '../hooks/useGuideStatus';
import { clusterNavigationGroup, clusterPagePath, type ClusterWorkspaceSection } from '../utils/clusterNavigation';
import { templateReturnPath } from '../utils/agentFlowContext';
import { ClusterManagementActions } from './ClusterManagementActions';
import { useGuideMissingLabel } from './GuideLink';
import { WarnBadge, type WarnBadgeLink } from './WarnBadge';
import { HeaderVersionTag } from './HeaderVersionTag';
import { useClusterVersionView } from '../mocks/clusterVersionViewContext';
import { Modal, ModalCancelButton } from './Modal';
import { LimitedTextInput } from './LimitedTextInput';
import { InstanceApi, ApiError } from '../services/api';
import { toast } from '../stores/uiStore';
import { bumpGuideRevision } from '../stores/guideStore';

export type { ClusterWorkspaceSection } from '../utils/clusterNavigation';

const META_FIELD_MAX = {
  cluster_name: 128,
  description: 4096,
} as const;

/** One navigation model for every page belonging to a cluster, including setup flows. */
export function ClusterWorkspaceNavigation({
  instanceId,
  name,
  description,
  section,
  onRefresh,
  onMetaSaved,
  effectiveVersion,
  draftDirty,
  extraActions,
}: {
  instanceId: string;
  name: string;
  description?: string | null;
  section: ClusterWorkspaceSection;
  onRefresh?: () => void;
  /** 保存名称/描述后由父页刷新本地数据 */
  onMetaSaved?: () => void;
  /** 当前生效版本号（最后一次下发），无草稿时展示在集群名称右侧 */
  effectiveVersion?: string | null;
  /** 当前用户有草稿时，名称右侧优先展示草稿 */
  draftDirty?: boolean;
  /** 插在右上角操作区（如版本管理 / 发布） */
  extraActions?: ReactNode;
}) {
  const { t } = useTranslation();
  const { navigate, params } = useRouter();
  const missingLabel = useGuideMissingLabel();
  const viewing = useClusterVersionView();
  const displayName = viewing?.snapshot.cluster_name?.trim() || name;
  const displayId = viewing?.snapshot.cluster_id || instanceId;
  const displayDescription = (
    viewing?.snapshot.cluster_description
    ?? description
    ?? ''
  ).trim();
  const { hasAccessUser, hasAccessOrg, hasAgentResource, hasPoolResource } =
    useClusterGuideStatus(instanceId);

  const [metaOpen, setMetaOpen] = useState(false);
  const [metaName, setMetaName] = useState(name);
  const [metaDescription, setMetaDescription] = useState(description || '');
  const [savingMeta, setSavingMeta] = useState(false);

  const openMetaEdit = () => {
    setMetaName(name.slice(0, META_FIELD_MAX.cluster_name));
    setMetaDescription((description || '').slice(0, META_FIELD_MAX.description));
    setMetaOpen(true);
  };

  const saveMeta = async () => {
    const nextName = metaName.trim();
    if (!nextName) {
      toast('warn', t('clusterWorkspaceNav.clusterNameIsRequired'));
      return;
    }
    if (savingMeta) return;
    setSavingMeta(true);
    try {
      await InstanceApi.update(instanceId, {
        cluster_name: nextName.slice(0, META_FIELD_MAX.cluster_name),
        description: metaDescription.trim() || undefined,
      });
      setMetaOpen(false);
      bumpGuideRevision();
      onMetaSaved?.();
      toast('success', t('clusterWorkspaceNav.clusterNameAndDescriptionUpdated'));
    } catch (e) {
      toast(
        'danger',
        e instanceof ApiError
          ? e.message
          : t('clusterWorkspaceNav.saveFailed', { message: (e as Error).message }),
      );
    } finally {
      setSavingMeta(false);
    }
  };

  const to = (target: ClusterWorkspaceSection) => {
    navigate(clusterPagePath(instanceId, target, params));
  };
  const pathFor = (target: ClusterWorkspaceSection) => clusterPagePath(instanceId, target, params);

  const accessWarnLinks: WarnBadgeLink[] | undefined =
    hasAccessUser === false && hasAccessOrg === false
      ? [
          {
            label: missingLabel(t('instanceDetail.accessPanel.instance.users')),
            to: pathFor('access'),
            openTarget: 'accessUsers',
          },
          {
            label: missingLabel(t('instanceDetail.accessPanel.instance.orgs')),
            to: pathFor('access'),
            openTarget: 'accessOrgs',
          },
        ]
      : undefined;
  const agentWarnLinks: WarnBadgeLink[] | undefined =
    hasAgentResource === false
      ? [{
          label: missingLabel(t('instanceDetail.resourcePanel.tabs.agent')),
          to: pathFor('agent-resources'),
          openTarget: 'agentResourceAdd',
        }]
      : undefined;
  const runtimeWarnLinks: WarnBadgeLink[] | undefined =
    hasPoolResource === false
      ? [{
          label: missingLabel(t('instanceDetail.resourcePanel.tabs.serviceResource')),
          to: pathFor('service-resources'),
          openTarget: 'serviceResourceAdd',
        }]
      : undefined;
  const workbenchWarnLinks: WarnBadgeLink[] = [
    ...(agentWarnLinks ?? []),
    ...(runtimeWarnLinks ?? []),
  ];

  const warnFor = (key: ClusterWorkspaceSection): WarnBadgeLink[] | undefined => {
    if (key === 'cluster-config' && workbenchWarnLinks.length > 0) return workbenchWarnLinks;
    if (key === 'access') return accessWarnLinks;
    if (key === 'agent-resources') return agentWarnLinks;
    if (key === 'service-resources') return runtimeWarnLinks;
    return undefined;
  };

  const main: { key: ClusterWorkspaceSection; label: string }[] = [
    { key: 'cluster-config', label: t('redesign.navWorkbench') },
    { key: 'access', label: t('redesign.navAccess') },
    { key: 'agent-resources', label: t('redesign.navAgents') },
    { key: 'service-resources', label: t('redesign.navRuntime') },
    { key: 'memory-service', label: t('redesign.navMemory') },
    { key: 'other-settings', label: t('redesign.navOther') },
    { key: 'status', label: t('redesign.navStatus') },
  ];
  const isSelected = (key: ClusterWorkspaceSection) => clusterNavigationGroup(section) === key;
  const isWorkbench = section === 'cluster-config';

  return <>
    <header className="cluster-workspace-header">
      <div className="cluster-workspace-header__identity">
        <button
          type="button"
          className="btn ghost sm shrink-0"
          onClick={() => navigate('/instances')}
          aria-label={t('redesign.returnToClusters')}
          title={t('redesign.returnToClusters')}
        >
          ←
        </button>
        <div className="cluster-workspace-header__title-group">
          <h1 className="page-title min-w-0 truncate" title={displayName}>{displayName}</h1>
          <HeaderVersionTag
            draftDirty={Boolean(draftDirty)}
            version={effectiveVersion}
            versionTitle={t('clusterWorkspaceNav.effectiveVersionLastDeploy')}
          />
          {!viewing ? (
            <button
              type="button"
              className="btn ghost sm agent-detail-title-edit"
              onClick={openMetaEdit}
              aria-label={t('clusterWorkspaceNav.editNameAndDescription')}
              title={t('clusterWorkspaceNav.editNameAndDescription')}
            >
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden>
                <path strokeLinecap="round" strokeLinejoin="round" d="M16.862 3.487a2.1 2.1 0 013 3L8.25 18.1 3 19.5l1.4-5.25L16.862 3.487z" />
              </svg>
            </button>
          ) : null}
        </div>
      </div>
      <div className="cluster-workspace-header__actions">
        {params.has('returnTo') && (
          <button
            type="button"
            className="btn"
            onClick={() => navigate(templateReturnPath(params.get('returnTo')))}
          >
            {t('redesign.backToAgentTemplates')}
          </button>
        )}
        {isWorkbench && onRefresh && (
          <button type="button" className="btn" onClick={onRefresh}>{t('redesign.refreshConfig')}</button>
        )}
        {isWorkbench && <ClusterManagementActions instanceId={instanceId} name={displayName} onDeleted={() => navigate('/instances')} />}
        {extraActions}
      </div>
      <div className="cluster-workspace-header__meta">
        <p className="cluster-workspace-header__id text-xs text-muted mono break-all">{displayId}</p>
        {displayDescription ? (
          <p className="cluster-workspace-header__desc text-sm" title={displayDescription}>
            {displayDescription}
          </p>
        ) : null}
      </div>
    </header>
    <nav className="cluster-workspace-nav" aria-label={t('redesign.clusterPages')}>
      {main.map((item) => {
        const warnLinks = warnFor(item.key);
        return (
          <button
            key={item.key}
            type="button"
            className={`cluster-workspace-nav__item ${isSelected(item.key) ? 'active' : ''}`}
            aria-current={isSelected(item.key) ? 'page' : undefined}
            onClick={() => to(item.key)}
          >
            <span>{item.label}</span>
            {warnLinks && warnLinks.length > 0 ? <WarnBadge className="ml-1.5" links={warnLinks} /> : null}
          </button>
        );
      })}
    </nav>

    <Modal
      open={metaOpen}
      title={t('clusterWorkspaceNav.editNameAndDescription')}
      onClose={() => {
        if (!savingMeta) setMetaOpen(false);
      }}
      footer={
        <>
          <ModalCancelButton />
          <button
            type="button"
            className="btn primary"
            disabled={savingMeta}
            onClick={() => void saveMeta()}
          >
            {savingMeta ? t('common.loading') : t('common.save')}
          </button>
        </>
      }
    >
      <div className="grid gap-3">
        <label className="block">
          <span className="label">
            {t('instanceForm.name')}
            <span className="text-danger ml-0.5" aria-hidden="true">*</span>
          </span>
          <LimitedTextInput
            className="input mt-1 w-full"
            value={metaName}
            maxLength={META_FIELD_MAX.cluster_name}
            disabled={savingMeta}
            onChange={setMetaName}
          />
        </label>
        <label className="block">
          <span className="label">{t('instanceForm.description')}</span>
          <LimitedTextInput
            className="input mt-1 w-full"
            value={metaDescription}
            maxLength={META_FIELD_MAX.description}
            disabled={savingMeta}
            onChange={setMetaDescription}
          />
        </label>
      </div>
    </Modal>
  </>;
}
