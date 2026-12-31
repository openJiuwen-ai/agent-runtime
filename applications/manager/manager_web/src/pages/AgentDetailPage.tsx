import { useEffect, useMemo, useRef, useState } from 'react';
import { templateReturnPath } from '../utils/agentFlowContext';
import { clusterPagePath } from '../utils/clusterNavigation';
import { useTranslation } from 'react-i18next';
import { AgentTemplateApi, ApiError, type AgentTemplate } from '../services/api';
import { loadAgentBindings } from '../services/agentWorkspace';
import { useAsync } from '../hooks/useAsync';
import { useRouter } from '../router';
import { checkPublishVersion, nextConfigVersion } from '../utils/configVersion';
import { PublishVersionField } from '../components/PublishVersionField';
import {
  isReferencedTemplateMissing,
  referencedTemplateMessage,
} from '../utils/referencedTemplate';
import { AgentSlashCommandSelect } from '../components/AgentSlashCommandSelect';
import {
  applyAgentSlashCommands,
  readAgentSlashCommands,
  type AgentSlashCommandSelection,
} from '../utils/agentSlashCommands';
import { jsonContentForValidation } from '../utils/jsonExample';
import { WorkspaceNote } from '../components/WorkspaceNote';
import { LinkedClustersTable } from '../components/LinkedClustersTable';
import { TemplateVersionShell } from '../components/TemplateVersionShell';
import { HeaderVersionTag } from '../components/HeaderVersionTag';
import { TemplateRefEditor } from '../components/TemplateRefEditor';
import { JsonField } from '../components/JsonField';
import { LimitedTextInput } from '../components/LimitedTextInput';
import { Switch } from '../components/Switch';
import { Modal, ModalCancelButton } from '../components/Modal';
import { TemplateVersionApi } from '../services/configVersionApi';
import type { TemplateVersion, TemplateVersionHead } from '../types/templateVersion';
import {
  findSingleValueTemplateRefViolation,
  normalizeTemplateRefFromApi,
  type TemplateRefMap,
} from '../utils/templateRef';
import { toast } from '../stores/uiStore';
import { bumpGuideRevision } from '../stores/guideStore';
import '../components/AgentCapabilityCards.css';

type AgentDetailTab = 'refs' | 'bindings';

const META_FIELD_MAX = {
  template_name: 128,
  description: 512,
} as const;

type AgentFormDraft = {
  templateRef: TemplateRefMap;
  uploadLocalSkill: boolean;
  uploadLocalExpert: boolean;
  allowSkillPublish: boolean;
  allowCustomConnector: boolean;
  slashCommands: AgentSlashCommandSelection;
  customConfigJson: string;
};

function customConfigText(data: AgentTemplate['data']): string {
  const value = data?.custom_config;
  return value === undefined ? '' : JSON.stringify(value, null, 2);
}

function parseCustomConfig(text: string): {
  value: Record<string, unknown>[];
  error: 'json' | 'objectArray' | null;
} {
  const content = jsonContentForValidation(text);
  if (!content) return { value: [], error: null };
  try {
    const value: unknown = JSON.parse(content);
    if (!Array.isArray(value) || value.some((item) => (
      item === null || typeof item !== 'object' || Array.isArray(item)
    ))) {
      return { value: [], error: 'objectArray' };
    }
    return { value, error: null };
  } catch {
    return { value: [], error: 'json' };
  }
}

export function AgentDetailPage({ id }: { id: string }) {
  const { t } = useTranslation();
  const { navigate, params } = useRouter();
  const returnTo = templateReturnPath(params.get('returnTo'));
  const [tab, setTab] = useState<AgentDetailTab>('refs');
  const [metaOpen, setMetaOpen] = useState(false);
  const [metaName, setMetaName] = useState('');
  const [metaDescription, setMetaDescription] = useState('');
  const [savingMeta, setSavingMeta] = useState(false);
  const [revision, setRevision] = useState(0);
  const [versionHead, setVersionHead] = useState<TemplateVersionHead | null>(null);
  const [templateRef, setTemplateRef] = useState<TemplateRefMap>({});
  const [uploadLocalSkill, setUploadLocalSkill] = useState(false);
  const [uploadLocalExpert, setUploadLocalExpert] = useState(false);
  const [allowSkillPublish, setAllowSkillPublish] = useState(false);
  const [allowCustomConnector, setAllowCustomConnector] = useState(false);
  const [slashCommands, setSlashCommands] = useState<AgentSlashCommandSelection>({});
  const [customConfigJson, setCustomConfigJson] = useState('');
  const [savingRefs, setSavingRefs] = useState(false);
  const [refsReloadToken, setRefsReloadToken] = useState(0);
  const [publishOpen, setPublishOpen] = useState(false);
  const [publishSummary, setPublishSummary] = useState('');
  const [publishVersion, setPublishVersion] = useState('');
  const [publishing, setPublishing] = useState(false);
  const [versionEpoch, setVersionEpoch] = useState(0);
  const [viewingVersion, setViewingVersion] = useState<TemplateVersion | null>(null);
  const [liveDraftBackup, setLiveDraftBackup] = useState<AgentFormDraft | null>(null);
  const liveDraftBackupRef = useRef<AgentFormDraft | null>(null);
  const viewingLocked = Boolean(viewingVersion);
  const agent = useAsync(() => AgentTemplateApi.get(id), [id, revision]);
  const bindings = useAsync(() => loadAgentBindings(id), [id, revision]);
  const refresh = () => setRevision((r) => r + 1);
  const customConfig = parseCustomConfig(customConfigJson);

  const tabs: { key: AgentDetailTab; label: string }[] = [
    { key: 'refs', label: t('agentDetail.templateDetails') },
    { key: 'bindings', label: t('agentDetail.linkedClusters') },
  ];

  useEffect(() => {
    if (viewingVersion) {
      if (!liveDraftBackupRef.current) {
        const backup: AgentFormDraft = {
          templateRef,
          uploadLocalSkill,
          uploadLocalExpert,
          allowSkillPublish,
          allowCustomConnector,
          slashCommands,
          customConfigJson,
        };
        liveDraftBackupRef.current = backup;
        setLiveDraftBackup(backup);
      }
      const payload = viewingVersion.payload || {};
      setTemplateRef(normalizeTemplateRefFromApi(payload.template_ref as AgentTemplate['template_ref']));
      const data = (payload.data && typeof payload.data === 'object' ? payload.data : {}) as AgentTemplate['data'];
      setUploadLocalSkill(data?.upload_local_skill === true);
      setUploadLocalExpert(data?.upload_local_expert === true);
      setAllowSkillPublish(data?.allow_skill_publish === true);
      setAllowCustomConnector(data?.allow_custom_connector === true);
      setSlashCommands(readAgentSlashCommands(data));
      const custom = payload.custom_config ?? data?.custom_config;
      setCustomConfigJson(custom === undefined ? '' : JSON.stringify(custom, null, 2));
      return;
    }
    if (liveDraftBackupRef.current) {
      const live = liveDraftBackupRef.current;
      liveDraftBackupRef.current = null;
      setLiveDraftBackup(null);
      setTemplateRef(live.templateRef);
      setUploadLocalSkill(live.uploadLocalSkill);
      setUploadLocalExpert(live.uploadLocalExpert);
      setAllowSkillPublish(live.allowSkillPublish);
      setAllowCustomConnector(live.allowCustomConnector);
      setSlashCommands(live.slashCommands);
      setCustomConfigJson(live.customConfigJson);
      return;
    }
    if (!agent.data) return;
    setTemplateRef(normalizeTemplateRefFromApi(agent.data.template_ref));
    setUploadLocalSkill(agent.data.data?.upload_local_skill === true);
    setUploadLocalExpert(agent.data.data?.upload_local_expert === true);
    setAllowSkillPublish(agent.data.data?.allow_skill_publish === true);
    setAllowCustomConnector(agent.data.data?.allow_custom_connector === true);
    setSlashCommands(readAgentSlashCommands(agent.data.data));
    setCustomConfigJson(customConfigText(agent.data.data));
  }, [agent.data, viewingVersion]);

  const draftPayload = useMemo(() => {
    if (!agent.data) return undefined;
    const source = viewingLocked && liveDraftBackup
      ? liveDraftBackup
      : {
          templateRef,
          uploadLocalSkill,
          uploadLocalExpert,
          allowSkillPublish,
          allowCustomConnector,
          slashCommands,
          customConfigJson,
        };
    const parsed = parseCustomConfig(source.customConfigJson);
    return {
      template_id: agent.data.template_id,
      template_name: agent.data.template_name,
      description: agent.data.description,
      template_ref: source.templateRef,
      enabled: agent.data.enabled,
      custom_config: parsed.error ? agent.data.data?.custom_config ?? null : parsed.value,
      data: applyAgentSlashCommands({
        ...(agent.data.data ?? {}),
        upload_local_skill: source.uploadLocalSkill,
        upload_local_expert: source.uploadLocalExpert,
        allow_skill_publish: source.allowSkillPublish,
        allow_custom_connector: source.allowCustomConnector,
        ...(parsed.error ? {} : { custom_config: parsed.value }),
      }, source.slashCommands),
    };
  }, [
    agent.data,
    liveDraftBackup,
    viewingLocked,
    templateRef,
    customConfigJson,
    uploadLocalSkill,
    uploadLocalExpert,
    allowSkillPublish,
    allowCustomConnector,
    slashCommands,
  ]);

  const publishVersions = versionHead?.versions || [];
  const nextPublishVersion = useMemo(
    () => nextConfigVersion(publishVersions),
    [publishVersions],
  );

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

  const publishVersionReady = checkPublishVersion(publishVersion, publishVersions).ok;

  const confirmPublish = async () => {
    if (!agent.data || !draftPayload || publishing || !publishVersionReady) return;
    setPublishing(true);
    try {
      const created = await TemplateVersionApi.publish('agent-templates', id, {
        version: publishVersion,
        description: publishSummary,
      });
      const next = await TemplateVersionApi.head('agent-templates', id);
      setVersionHead(next);
      setVersionEpoch((n) => n + 1);
      setPublishOpen(false);
      setPublishSummary('');
      setPublishVersion('');
      toast(
        'success',
        t('agentDetail.published', { version: created.version }),
      );
      refresh();
    } catch (e) {
      toast('danger', t('agentDetail.publishFailed', { message: (e as Error).message }));
    } finally {
      setPublishing(false);
    }
  };

  const saveTemplateRefs = async () => {
    if (!agent.data || savingRefs || viewingLocked) return;
    if (customConfig.error) {
      toast('warn', t('agentTemplate.customConfigInvalid'));
      return;
    }
    const defaultModelRefs = templateRef.default_model;
    if (!defaultModelRefs?.length || defaultModelRefs.every((ref) => !ref.trim())) {
      toast('warn', t('agentTemplate.fieldRequired', {
        field: t('policies.templateRef.slots.default_model', { defaultValue: 'default_model' }),
      }));
      return;
    }
    const singleValueViolation = findSingleValueTemplateRefViolation(templateRef);
    if (singleValueViolation) {
      toast('warn', t('policies.templateRef.singleValueOnly', {
        slot: t(`policies.templateRef.slots.${singleValueViolation}`, {
          defaultValue: singleValueViolation,
        }),
      }));
      return;
    }

    const nextData: Record<string, unknown> = {
      ...(agent.data.data ?? {}),
      upload_local_skill: uploadLocalSkill,
      upload_local_expert: uploadLocalExpert,
      allow_skill_publish: allowSkillPublish,
      allow_custom_connector: allowCustomConnector,
    };
    if (customConfigJson !== customConfigText(agent.data.data)) {
      nextData.custom_config = customConfig.value;
    }

    setSavingRefs(true);
    try {
      await AgentTemplateApi.update(agent.data.template_id, {
        template_name: agent.data.template_name,
        description: agent.data.description,
        template_ref: templateRef,
        data: applyAgentSlashCommands(nextData, slashCommands),
      });
      bumpGuideRevision();
      toast('success', t('success.saved'));
      refresh();
    } catch (e) {
      if (isReferencedTemplateMissing(e)) setRefsReloadToken((n) => n + 1);
      toast('danger', referencedTemplateMessage(e, t)
        ?? t('errors.saveFailed', {
          detail: e instanceof ApiError ? e.detail : (e as Error).message,
        }));
    } finally {
      setSavingRefs(false);
    }
  };

  const openMetaEdit = () => {
    if (!agent.data || viewingLocked) return;
    setMetaName(agent.data.template_name.slice(0, META_FIELD_MAX.template_name));
    setMetaDescription((agent.data.description ?? '').slice(0, META_FIELD_MAX.description));
    setMetaOpen(true);
  };

  const saveMeta = async () => {
    if (!agent.data || savingMeta) return;
    const name = metaName.trim();
    if (!name) {
      toast('warn', t('agentTemplate.fieldRequired', { field: t('agentTemplate.templateName') }));
      return;
    }
    setSavingMeta(true);
    try {
      await AgentTemplateApi.update(agent.data.template_id, {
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

  if (agent.loading) return <div role="status">{t('agentDetail.loadingAgent')}</div>;
  if (agent.error || !agent.data) {
    return (
      <div className="card" role="alert">
        <p>{agent.error}</p>
        <button className="btn" onClick={() => navigate(returnTo)}>{t('clusterWizard.create.returnToTemplates')}</button>
        <button className="btn" onClick={refresh}>{t('clusterWizard.common.retry')}</button>
      </div>
    );
  }

  const definition = agent.data;
  const bound = bindings.data?.filter((row) => row.resources.length || row.error) || [];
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
  const bindingPath = (instanceId: string) => clusterPagePath(instanceId, 'agent-resources');

  return (
    <TemplateVersionShell
      resourceKind="agent_template"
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
              onClick={() => navigate(returnTo)}
              aria-label={t('agentTemplate.title')}
              title={t('agentTemplate.title')}
            >
              ←
            </button>
            <div className="cluster-workspace-header__title-group">
              <h1 className="page-title min-w-0 truncate" title={definition.template_name}>
                {definition.template_name}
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
            <button type="button" className="btn" onClick={refresh}>{t('redesign.refreshConfig')}</button>
            {actions}
          </div>
          <div className="cluster-workspace-header__meta">
            <p className="cluster-workspace-header__id text-xs text-muted mono break-all">
              {definition.template_id}
            </p>
            {definition.description?.trim() ? (
              <p className="cluster-workspace-header__desc text-sm" title={definition.description}>
                {definition.description}
              </p>
            ) : null}
          </div>
        </header>
      )}
    >
      <div className="agent-detail-page flex min-w-0 flex-col gap-4">

      <nav className="cluster-workspace-nav" aria-label={t('agentDetail.agentDetailSections')}>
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

      <div className="agent-detail-body w-full min-w-0">
        {tab === 'refs' && (
          <div className="cluster-resource-list flex min-w-0 flex-col gap-4" aria-labelledby="agent-template-refs-title">
            <div className="page-header cluster-resource-list__header w-full min-w-0 flex-wrap items-start gap-y-3">
              <div className="min-w-0">
                <h2 id="agent-template-refs-title" className="text-base font-semibold">
                  {t('agentDetail.templateDetails')}
                </h2>
                <p className="text-sm text-muted">{t('agentTemplate.templateRefHint')}</p>
              </div>
              <div className="cluster-resource-list__actions">
                <button
                  type="button"
                  className="btn sm"
                  disabled={savingRefs}
                  onClick={() => setRefsReloadToken((n) => n + 1)}
                >
                  {t('common.refresh')}
                </button>
                <button
                  type="button"
                  className="btn primary sm"
                  disabled={viewingLocked || savingRefs || customConfig.error !== null}
                  onClick={() => void saveTemplateRefs()}
                >
                  {savingRefs ? t('common.loading') : t('common.save')}
                </button>
              </div>
            </div>
            <div className="card">
              <fieldset disabled={viewingLocked} className="m-0 min-w-0 border-0 p-0">
              <TemplateRefEditor
                key={`${definition.template_id}:${viewingVersion?.version ?? 'live'}`}
                hideHeading
                reloadToken={refsReloadToken}
                resourceLinksInNewTab
                collapseOptional
                expandOptional={customConfig.error !== null}
                requiredSlots={['default_model']}
                value={templateRef}
                onChange={setTemplateRef}
                optionalSelectedCount={
                  (uploadLocalSkill ? 1 : 0)
                  + (uploadLocalExpert ? 1 : 0)
                  + (allowSkillPublish ? 1 : 0)
                  + (allowCustomConnector ? 1 : 0)
                  + Object.keys(slashCommands).length
                }
                optionalContent={(
                  <>
                    <section className="agent-capability-card" data-testid="agent-template-upload-local-skill">
                      <div className="flex items-center justify-between gap-4">
                        <div className="agent-capability-card__heading">
                          <strong>{t('agentTemplate.uploadLocalSkill')}</strong>
                          <p>{t('agentTemplate.uploadLocalSkillHint')}</p>
                        </div>
                        <Switch
                          checked={uploadLocalSkill}
                          onChange={setUploadLocalSkill}
                          disabled={viewingLocked || savingRefs}
                          aria-label={t('agentTemplate.uploadLocalSkill')}
                        />
                      </div>
                    </section>
                    <section className="agent-capability-card" data-testid="agent-template-upload-local-expert">
                      <div className="flex items-center justify-between gap-4">
                        <div className="agent-capability-card__heading">
                          <strong>{t('agentTemplate.uploadLocalExpert')}</strong>
                          <p>{t('agentTemplate.uploadLocalExpertHint')}</p>
                        </div>
                        <Switch
                          checked={uploadLocalExpert}
                          onChange={setUploadLocalExpert}
                          disabled={viewingLocked || savingRefs}
                          aria-label={t('agentTemplate.uploadLocalExpert')}
                        />
                      </div>
                    </section>
                    <section className="agent-capability-card" data-testid="agent-template-allow-skill-publish">
                      <div className="flex items-center justify-between gap-4">
                        <div className="agent-capability-card__heading">
                          <strong>{t('agentTemplate.allowSkillPublish')}</strong>
                          <p>{t('agentTemplate.allowSkillPublishHint')}</p>
                        </div>
                        <Switch
                          checked={allowSkillPublish}
                          onChange={setAllowSkillPublish}
                          disabled={viewingLocked || savingRefs}
                          aria-label={t('agentTemplate.allowSkillPublish')}
                        />
                      </div>
                    </section>
                    <section className="agent-capability-card" data-testid="agent-template-allow-custom-connector">
                      <div className="flex items-center justify-between gap-4">
                        <div className="agent-capability-card__heading">
                          <strong>{t('agentTemplate.allowCustomConnector')}</strong>
                          <p>{t('agentTemplate.allowCustomConnectorHint')}</p>
                        </div>
                        <Switch
                          checked={allowCustomConnector}
                          onChange={setAllowCustomConnector}
                          disabled={viewingLocked || savingRefs}
                          aria-label={t('agentTemplate.allowCustomConnector')}
                        />
                      </div>
                    </section>
                    <section className="agent-capability-card" data-testid="agent-template-slash-commands">
                      <div className="agent-capability-card__heading">
                        <strong>{t('agentTemplate.slashCommands')}</strong>
                        <p>{t('agentTemplate.slashCommandsHint')}</p>
                      </div>
                      <AgentSlashCommandSelect
                        label={t('agentTemplate.slashCommands')}
                        value={slashCommands}
                        onChange={setSlashCommands}
                        disabled={viewingLocked || savingRefs}
                      />
                    </section>
                  </>
                )}
              />
              <div className="mt-4" data-testid="agent-template-custom-config">
                <JsonField
                  label={t('agentTemplate.customConfig')}
                  value={customConfigJson}
                  onChange={setCustomConfigJson}
                  placeholder={'[\n  {\n    "xxx": "yyy",\n    "xxxz": "asdasd"\n  }\n]'}
                  rows={7}
                  readOnly={viewingLocked || savingRefs}
                />
                <p className="text-[11px] text-muted mt-1">{t('agentTemplate.customConfigHint')}</p>
                {(customConfig.error === 'objectArray' || customConfig.error === 'json') && (
                  <div className="text-[11px] text-danger mt-1" role="alert">
                    {t('agentTemplate.customConfigInvalid')}
                  </div>
                )}
              </div>
              </fieldset>
            </div>
          </div>
        )}

        {tab === 'bindings' && (
          <div className="cluster-resource-list flex min-w-0 flex-col gap-4" aria-labelledby="agent-template-bindings-title">
            <div className="page-header cluster-resource-list__header w-full min-w-0 flex-wrap items-start gap-y-3">
              <div className="min-w-0">
                <h2 id="agent-template-bindings-title" className="text-base font-semibold">
                  {t('agentDetail.linkedClusters')}
                  {bound.length ? (
                    <span className="tag ml-2">
                      {t('agentDetail.clusters', { length: bound.length })}
                    </span>
                  ) : null}
                </h2>
                <p className="text-sm text-muted">
                  {t('agentDetail.showsWhichClustersThisAgentIs')}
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
              templateKind="agent_template"
              templateId={id}
              fallbackName={definition.template_name}
              onOpenCluster={(clusterId) => navigate(bindingPath(clusterId))}
            />
          </div>
        )}
      </div>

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
              {t('agentTemplate.templateName')}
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
            <span className="label">{t('agentTemplate.templateDescription')}</span>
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
        title={t('agentDetail.publishAgentVersion')}
        onClose={() => {
          if (!publishing) setPublishOpen(false);
        }}
        footer={
          <>
            <ModalCancelButton />
            <button
              type="button"
              className="btn primary"
              disabled={publishing || !draftPayload || !publishVersionReady || !versionHead?.draft_dirty}
              onClick={() => void confirmPublish()}
            >
              {publishing ? t('clusterVersion.publishing') : t('agentDetail.confirmPublish')}
            </button>
          </>
        }
      >
        <p className="text-sm text-muted mb-3">
          {t('agentDetail.freezeTheCurrentTemplateDetailsAnd')}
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
              placeholder={t('agentDetail.optionalEGAfterDefaultModel')}
            />
          </label>
        </div>
        {versionHead?.published_version ? (
          <p className="text-[11px] text-muted mt-2">
            {t('agentDetail.published2')}: {versionHead.published_version}
          </p>
        ) : null}
      </Modal>

      <WorkspaceNote
        title={t('agentDetail.agentConfigurationAndClusterBindingAre')}
      >
        {t('agentDetail.editTemplateDetailsOnThisPage')}
      </WorkspaceNote>
    </div>
    </TemplateVersionShell>
  );
}
