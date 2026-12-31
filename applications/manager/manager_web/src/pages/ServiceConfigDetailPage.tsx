import { useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ServiceConfigTemplateApi, ApiError } from '../services/api';
import { loadServiceConfigBindings } from '../services/agentWorkspace';
import { TemplateVersionApi } from '../services/configVersionApi';
import { useAsync } from '../hooks/useAsync';
import { useRouter } from '../router';
import { checkPublishVersion, nextConfigVersion, publishVersionError } from '../utils/configVersion';
import { PublishVersionField } from '../components/PublishVersionField';
import { clusterPagePath } from '../utils/clusterNavigation';
import {
  runtimeCatalogPath,
  runtimeTemplateReturnPath,
} from '../utils/runtimeResourceNavigation';
import { WorkspaceNote } from '../components/WorkspaceNote';
import { LinkedClustersTable } from '../components/LinkedClustersTable';
import { TemplateVersionShell } from '../components/TemplateVersionShell';
import { HeaderVersionTag } from '../components/HeaderVersionTag';
import { LimitedTextInput } from '../components/LimitedTextInput';
import { Modal, ModalCancelButton } from '../components/Modal';
import {
  EditorPresentationProvider,
  InlineEditorProvider,
} from '../components/InlineEditorContext';
import { ServiceConfigTemplateModal } from './templates/ServiceConfigTemplateModal';
import type { TemplateVersion, TemplateVersionHead } from '../types/templateVersion';
import { toast } from '../stores/uiStore';
import { bumpGuideRevision } from '../stores/guideStore';
import type { ServiceConfigTemplate } from '../types';

type DetailTab = 'details' | 'bindings';

const META_FIELD_MAX = {
  template_name: 128,
  description: 512,
} as const;

function draftPayloadFromTemplate(row: ServiceConfigTemplate): Record<string, unknown> {
  return {
    template_id: row.template_id,
    template_name: row.template_name,
    description: row.description,
    enabled: row.enabled,
    namespace: row.namespace,
    node_name: row.node_name,
    fs_group: row.fs_group,
    pod_name: row.pod_name,
    sse_path: row.sse_path,
    main_container_id: row.main_container_id,
    sidecar_container_ids: row.sidecar_container_ids,
    init_sidecar_container_ids: row.init_sidecar_container_ids,
    main_image: row.main_image,
    bound_containers: row.bound_containers,
    min_idle_pods: row.min_idle_pods,
    pod_concurrency: row.pod_concurrency,
    scope_concurrency: row.scope_concurrency,
    pod_ttl: row.pod_ttl,
    session_ttl: row.session_ttl,
    message_timeout: row.message_timeout,
    ready_timeout: row.ready_timeout,
    ready_poll_interval: row.ready_poll_interval,
    periodic_refresh_enabled: row.periodic_refresh_enabled,
    periodic_refresh_times: row.periodic_refresh_times,
    periodic_refresh_timezone: row.periodic_refresh_timezone,
    volumes: row.volumes,
    pod_labels: row.pod_labels,
    data: row.data,
  };
}

function templateFromVersionPayload(
  row: ServiceConfigTemplate,
  payload: Record<string, unknown>,
): ServiceConfigTemplate {
  return {
    ...row,
    ...(payload as Partial<ServiceConfigTemplate>),
    template_id: row.template_id,
    template_name: row.template_name,
    description: row.description,
  };
}

export function ServiceConfigDetailPage({ id }: { id: string }) {
  const { t } = useTranslation();
  const { navigate, params } = useRouter();
  const returnTo = runtimeTemplateReturnPath(params.get('returnTo'));
  const listPath = runtimeCatalogPath('service-config-templates', params);

  const [tab, setTab] = useState<DetailTab>('details');
  const [revision, setRevision] = useState(0);
  const [versionHead, setVersionHead] = useState<TemplateVersionHead | null>(null);
  const [versionEpoch, setVersionEpoch] = useState(0);
  const [viewingVersion, setViewingVersion] = useState<TemplateVersion | null>(null);
  const viewingLocked = Boolean(viewingVersion);
  const [metaOpen, setMetaOpen] = useState(false);
  const [metaName, setMetaName] = useState('');
  const [metaDescription, setMetaDescription] = useState('');
  const [savingMeta, setSavingMeta] = useState(false);
  const [publishOpen, setPublishOpen] = useState(false);
  const [publishSummary, setPublishSummary] = useState('');
  const [publishVersion, setPublishVersion] = useState('');
  const [publishing, setPublishing] = useState(false);

  const template = useAsync(() => ServiceConfigTemplateApi.get(id), [id, revision]);
  const bindings = useAsync(() => loadServiceConfigBindings(id), [id, revision]);
  const refresh = () => setRevision((r) => r + 1);

  const draftPayload = useMemo(
    () => (template.data ? draftPayloadFromTemplate(template.data) : undefined),
    [template.data],
  );

  const publishVersions = versionHead?.versions || [];
  const nextPublishVersion = useMemo(
    () => nextConfigVersion(publishVersions),
    [publishVersions],
  );

  const tabs: { key: DetailTab; label: string }[] = [
    { key: 'details', label: t('agentDetail.templateDetails') },
    { key: 'bindings', label: t('agentDetail.linkedClusters') },
  ];

  useEffect(() => {
    if (!template.data) return;
    setMetaName(template.data.template_name.slice(0, META_FIELD_MAX.template_name));
    setMetaDescription((template.data.description ?? '').slice(0, META_FIELD_MAX.description));
  }, [template.data]);

  const openPublish = () => {
    if (viewingLocked) {
      toast('warn', t('agentDetail.exitHistoryViewBeforePublishing'));
      return;
    }
    if (!versionHead?.draft_dirty) {
      toast('warn', t('clusterVersion.saveDraftBeforePublish'));
      return;
    }
    setPublishSummary('');
    setPublishVersion(nextPublishVersion);
    setPublishOpen(true);
  };

  const publishVersionCheck = checkPublishVersion(publishVersion, publishVersions);
  const publishVersionReady = publishVersionCheck.ok;
  const confirmPublishDisabled = publishing || !draftPayload || !publishVersionReady || !versionHead?.draft_dirty;
  const confirmPublishDisabledHint = publishing
    ? t('clusterVersion.publishing')
    : viewingLocked
      ? t('agentDetail.exitHistoryViewBeforePublishing')
      : !versionHead?.draft_dirty
        ? t('clusterVersion.saveDraftBeforePublish')
        : !publishVersionReady
          ? (publishVersionError(publishVersionCheck) || undefined)
          : undefined;

  const confirmPublish = async () => {
    if (!template.data || !draftPayload || publishing || !publishVersionReady) return;
    setPublishing(true);
    try {
      const created = await TemplateVersionApi.publish('service-config-templates', id, {
        version: publishVersion,
        description: publishSummary,
      });
      const next = await TemplateVersionApi.head('service-config-templates', id);
      setVersionHead(next);
      setVersionEpoch((n) => n + 1);
      setPublishOpen(false);
      setPublishSummary('');
      setPublishVersion('');
      toast(
        'success',
        t('agentDetail.published', { version: created.version }),
      );
    } catch (e) {
      toast('danger', t('agentDetail.publishFailed', { message: (e as Error).message }));
    } finally {
      setPublishing(false);
    }
  };

  const openMetaEdit = () => {
    if (!template.data || viewingLocked) return;
    setMetaName(template.data.template_name.slice(0, META_FIELD_MAX.template_name));
    setMetaDescription((template.data.description ?? '').slice(0, META_FIELD_MAX.description));
    setMetaOpen(true);
  };

  const saveMeta = async () => {
    if (!template.data || savingMeta) return;
    const name = metaName.trim();
    if (!name) {
      toast('warn', t('serviceConfigTemplate.fieldRequired', {
        field: t('serviceConfigTemplate.templateName'),
      }));
      return;
    }
    setSavingMeta(true);
    try {
      await ServiceConfigTemplateApi.update(template.data.template_id, {
        template_name: name,
        description: metaDescription.trim() || null,
      });
      bumpGuideRevision();
      toast('success', t('success.saved'));
      setMetaOpen(false);
      refresh();
    } catch (e) {
      toast('danger', t('errors.saveFailed', {
        detail: e instanceof ApiError ? e.detail : (e as Error).message,
      }));
    } finally {
      setSavingMeta(false);
    }
  };

  if (template.loading) {
    return <div role="status">{t('serviceConfigDetail.loadingRuntimeTemplate')}</div>;
  }
  if (template.error || !template.data) {
    return (
      <div className="card" role="alert">
        <p>{template.error}</p>
        <button type="button" className="btn" onClick={() => navigate(returnTo)}>
          {t('serviceConfigDetail.backToTemplates')}
        </button>
        <button type="button" className="btn" onClick={refresh}>
          {t('clusterWizard.common.retry')}
        </button>
      </div>
    );
  }

  const row = template.data;
  const bound = bindings.data?.filter((item) => item.resources.length || item.error) || [];
  const boundVersions = (() => {
    const versions = new Set<string>();
    for (const item of bound) {
      for (const resource of item.resources) {
        const version = (resource.ref_version || '').trim();
        if (version) versions.add(version);
      }
    }
    return [...versions];
  })();
  const formTemplate = viewingVersion
    ? templateFromVersionPayload(row, viewingVersion.payload || {})
    : row;
  const bindingPath = (instanceId: string) => clusterPagePath(instanceId, 'service-resources');

  return (
    <TemplateVersionShell
      resourceKind="service_config_template"
      resourceId={id}
      draftPayload={draftPayload}
      refreshToken={revision + versionEpoch}
      boundVersions={boundVersions}
      onPublish={openPublish}
      onHeadChange={setVersionHead}
      onViewingChange={setViewingVersion}
      header={({ actions, publishedVersion, draftDirty }) => (
        <header className="cluster-workspace-header">
          <div className="cluster-workspace-header__identity">
            <button
              type="button"
              className="btn ghost sm shrink-0"
              onClick={() => navigate(listPath)}
              aria-label={t('nav.serviceConfigTemplates')}
              title={t('nav.serviceConfigTemplates')}
            >
              ←
            </button>
            <div className="cluster-workspace-header__title-group">
              <h1 className="page-title min-w-0 truncate" title={row.template_name}>
                {row.template_name}
              </h1>
              <HeaderVersionTag
                draftDirty={draftDirty}
                version={publishedVersion}
                versionTitle={t('clusterVersion.latestVersion')}
              />
              <button
                type="button"
                className="btn ghost sm agent-detail-title-edit"
                onClick={openMetaEdit}
                disabled={viewingLocked}
                aria-label={t('clusterWorkspaceNav.editNameAndDescription')}
                title={t('clusterWorkspaceNav.editNameAndDescription')}
              >
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M16.862 3.487a2.1 2.1 0 013 3L8.25 18.1 3 19.5l1.4-5.25L16.862 3.487z" />
                </svg>
              </button>
            </div>
          </div>
          <div className="cluster-workspace-header__actions">
            <button type="button" className="btn" onClick={refresh}>
              {t('redesign.refreshConfig')}
            </button>
            {actions}
          </div>
          <div className="cluster-workspace-header__meta">
            <p className="cluster-workspace-header__id text-xs text-muted mono break-all">
              {row.template_id}
            </p>
            {row.description?.trim() ? (
              <p className="cluster-workspace-header__desc text-sm" title={row.description}>
                {row.description}
              </p>
            ) : null}
          </div>
        </header>
      )}
    >
      <div className="service-config-detail-page flex min-w-0 flex-col gap-4">

      <nav className="cluster-workspace-nav" aria-label={t('serviceConfigDetail.runtimeTemplateSections')}>
        {tabs.map((item) => (
          <button
            key={item.key}
            type="button"
            className={`cluster-workspace-nav__item ${tab === item.key ? 'active' : ''}`}
            aria-current={tab === item.key ? 'page' : undefined}
            onClick={() => setTab(item.key)}
          >
            <span>{item.label}</span>
          </button>
        ))}
      </nav>

      <div className="service-config-detail-body w-full min-w-0">
        {tab === 'details' && (
          <div className="cluster-resource-list flex min-w-0 flex-col gap-4" aria-labelledby="runtime-template-details-title">
            <div className="page-header cluster-resource-list__header w-full min-w-0 flex-wrap items-start gap-y-3">
              <div className="min-w-0">
                <h2 id="runtime-template-details-title" className="text-base font-semibold">
                  {t('agentDetail.templateDetails')}
                </h2>
                <p className="text-sm text-muted">{t('serviceConfigDetail.templateDetailsHint')}</p>
              </div>
            </div>
            <InlineEditorProvider>
              <EditorPresentationProvider
                embedded
                readOnly={viewingLocked}
                footer={viewingLocked ? <span /> : undefined}
              >
                <ServiceConfigTemplateModal
                  key={`edit:${row.template_id}:${revision}:${viewingVersion?.version ?? 'live'}`}
                  open
                  template={formTemplate}
                  title={t('agentDetail.templateDetails')}
                  hideHeader
                  hideBasicInfo
                  onClose={() => {
                    if (!viewingLocked) refresh();
                  }}
                  onSaved={() => {
                    if (viewingLocked) return;
                    bumpGuideRevision();
                    refresh();
                  }}
                />
              </EditorPresentationProvider>
            </InlineEditorProvider>
          </div>
        )}

        {tab === 'bindings' && (
          <div className="cluster-resource-list flex min-w-0 flex-col gap-4">
            <div className="page-header cluster-resource-list__header w-full min-w-0 flex-wrap items-start gap-y-3">
              <div className="min-w-0">
                <h2 className="text-base font-semibold">
                  {t('agentDetail.linkedClusters')}
                  {bound.length ? (
                    <span className="tag ml-2">
                      {t('agentDetail.clusters', { length: bound.length })}
                    </span>
                  ) : null}
                </h2>
                <p className="text-sm text-muted">
                  {t('serviceConfigDetail.showsWhichClustersUseThisRuntime')}
                </p>
              </div>
              <div className="cluster-resource-list__actions">
                <button
                  type="button"
                  className="btn sm"
                  disabled={bindings.loading}
                  onClick={() => void bindings.reload()}
                >
                  {t('common.refresh')}
                </button>
              </div>
            </div>

            <LinkedClustersTable
              groups={bound}
              loading={bindings.loading}
              error={bindings.error}
              templateKind="service_config_template"
              templateId={id}
              fallbackName={row.template_name}
              onOpenCluster={(clusterId) => navigate(bindingPath(clusterId))}
            />
          </div>
        )}
      </div>

      <WorkspaceNote
        title={t('serviceConfigDetail.runtimeTemplatesAndClusterBindingsAre')}
        action={(
          <button
            type="button"
            className="btn sm"
            onClick={() => navigate(runtimeCatalogPath('container-templates', params))}
          >
            {t('serviceConfigTemplate.manageContainers')}
          </button>
        )}
      >
        {t('serviceConfigDetail.maintainTemplateDetailsAndVersionsHere')}
      </WorkspaceNote>

      <Modal
        open={metaOpen}
        title={t('clusterWorkspaceNav.editNameAndDescription')}
        onClose={() => {
          if (!savingMeta) setMetaOpen(false);
        }}
        footer={(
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
        )}
      >
        <div className="grid gap-3">
          <label className="block">
            <span className="label">
              {t('serviceConfigTemplate.templateName')}
              <span className="text-danger ml-0.5" aria-hidden="true">*</span>
            </span>
            <LimitedTextInput
              className="input mt-1 w-full"
              value={metaName}
              maxLength={META_FIELD_MAX.template_name}
              disabled={savingMeta}
              onChange={setMetaName}
            />
          </label>
          <label className="block">
            <span className="label">{t('serviceConfigTemplate.templateDescription')}</span>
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

      <Modal
        open={publishOpen}
        title={t('serviceConfigDetail.publishRuntimeVersion')}
        onClose={() => {
          if (!publishing) setPublishOpen(false);
        }}
        footer={(
          <>
            <ModalCancelButton />
            <span className="inline-flex" title={confirmPublishDisabledHint}>
              <button
                type="button"
                className="btn primary"
                disabled={confirmPublishDisabled}
                onClick={() => void confirmPublish()}
              >
                {publishing ? t('clusterVersion.publishing') : t('agentDetail.confirmPublish')}
              </button>
            </span>
          </>
        )}
      >
        <p className="text-sm text-muted mb-3">
          {t('serviceConfigDetail.freezeTheCurrentRuntimeTemplateConfig')}
        </p>
        <div className="grid gap-3">
          <PublishVersionField
            value={publishVersion}
            onChange={setPublishVersion}
            versions={publishVersions}
            disabled={publishing}
          />
          <label className="block">
            <span className="text-sm font-medium">{t('clusterVersion.publishNote')}</span>
            <input
              className="input mt-1 w-full"
              value={publishSummary}
              maxLength={200}
              disabled={publishing}
              onChange={(e) => setPublishSummary(e.target.value)}
              placeholder={t('serviceConfigDetail.optionalEGAfterConcurrencyChange')}
            />
          </label>
        </div>
        {versionHead?.published_version ? (
          <p className="text-[11px] text-muted mt-2">
            {t('agentDetail.published2')}: {versionHead.published_version}
          </p>
        ) : null}
      </Modal>
    </div>
    </TemplateVersionShell>
  );
}
