import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { Modal, ModalCancelButton } from './Modal';
import { ConfirmDialog } from './ConfirmDialog';
import { toast } from '../stores/uiStore';
import { useGuideStore } from '../stores/guideStore';
import { checkPublishVersion, nextConfigVersion } from '../utils/configVersion';
import { PublishVersionField } from './PublishVersionField';
import { formatTime } from '../utils/format';
import { ApiError, setClusterDraftScope } from '../services/api';
import {
  ClusterConfigVersionApi,
  emptyClusterHead,
} from '../services/configVersionApi';
import {
  CLUSTER_DRAFT_VERSION,
  type ClusterVersion,
  type ClusterVersionHead,
} from '../types/clusterVersion';
import {
  ClusterVersionViewProvider,
  type ClusterVersionViewState,
} from './clusterVersionViewContext';
import {
  readClusterVersionShellSession,
  writeClusterVersionShellSession,
} from '../utils/clusterVersionShellSession';
import './ClusterVersionControls.css';

type Props = {
  instanceId: string;
  clusterName: string;
  children: ReactNode;
  /** 工作台导航等顶部区域（版本按钮 / 草稿或生效版本号） */
  header: (chrome: {
    actions: ReactNode;
    effectiveVersion: string | null;
    draftDirty: boolean;
  }) => ReactNode;
};

function errorDetail(error: unknown): string {
  return error instanceof ApiError ? error.detail : (error as Error).message;
}

function ViewingBanner({
  version,
  publishedAt,
  changeSummary,
  onExit,
}: {
  version: string;
  publishedAt: string;
  changeSummary: string;
  onExit: () => void;
}) {
  const { t } = useTranslation();
  return (
    <div className="cluster-version-banner">
      <div>
        <p className="cluster-version-banner__title">
          {t('clusterVersion.historicalLoaded')}
          <span className="tag ml-2">{version}</span>
        </p>
        <p className="cluster-version-banner__meta">
          {t('clusterVersion.publishedAt')}: {formatTime(publishedAt)}
          {changeSummary ? ` · ${changeSummary}` : ''}
          {' · '}
          {t('clusterVersion.historicalReadonlyHint')}
        </p>
      </div>
      <button type="button" className="btn" onClick={onExit}>
        {t('clusterVersion.exitHistory')}
      </button>
    </div>
  );
}

function DraftEditingBanner({
  updatedAt,
  basedOn,
  onPublish,
  onDeploy,
  onExit,
}: {
  updatedAt: string | null;
  basedOn: string | null;
  onPublish: () => void;
  onDeploy: () => void;
  onExit: () => void;
}) {
  const { t } = useTranslation();
  return (
    <div className="cluster-version-draft-banner">
      <div>
        <p className="cluster-version-draft-banner__title">
          {t('clusterVersion.draftLoadedKeepEditing')}
          <span className="tag ml-2">{t('clusterVersion.unpublished')}</span>
        </p>
        <p className="cluster-version-draft-banner__meta">
          {updatedAt ? `${t('clusterVersion.updatedAt')} ${formatTime(updatedAt)}` : null}
          {basedOn ? ` · ${t('clusterVersion.basedOn')} ${basedOn}` : null}
          {' · '}
          {t('clusterVersion.rememberPublish')}
        </p>
      </div>
      <div className="cluster-version-draft-banner__actions">
        <button type="button" className="btn sm" onClick={onExit}>
          {t('clusterVersion.exitDraft')}
        </button>
        <button type="button" className="btn sm" onClick={onPublish}>
          {t('clusterVersion.publishVersion')}
        </button>
        <button type="button" className="btn primary sm" onClick={onDeploy}>
          {t('clusterVersion.deployConfig')}
        </button>
      </div>
    </div>
  );
}

type DeployMode = 'existing' | 'new';
type DeployConfirmKind = 'existing' | 'new';

/** 集群页：右上角发布版本 / 下发配置 / 版本管理 + 右侧历史栏；对接后端版本 API。 */
export function ClusterVersionShell({ instanceId, clusterName, header, children }: Props) {
  void clusterName;
  const { t } = useTranslation();
  const savedSession = readClusterVersionShellSession(instanceId);
  const [head, setHead] = useState<ClusterVersionHead>(emptyClusterHead);
  const [historyOpen, setHistoryOpen] = useState(() => savedSession?.historyOpen ?? false);
  const [publishOpen, setPublishOpen] = useState(false);
  const [deployOpen, setDeployOpen] = useState(false);
  const [deployMode, setDeployMode] = useState<DeployMode>('existing');
  const [deployTargetVersion, setDeployTargetVersion] = useState('');
  const [deployConfirmKind, setDeployConfirmKind] = useState<DeployConfirmKind>('existing');
  const [pendingDeployVersion, setPendingDeployVersion] = useState<string | null>(null);
  const [summary, setSummary] = useState('');
  const [publishVersion, setPublishVersion] = useState('');
  const [publishing, setPublishing] = useState(false);
  const [selectedVersion, setSelectedVersion] = useState<string | null>(
    () => savedSession?.selectedVersion ?? null,
  );
  const [draftEditing, setDraftEditing] = useState(() => savedSession?.draftEditing ?? false);
  const [liveEpoch, setLiveEpoch] = useState(0);
  const [deploying, setDeploying] = useState(false);
  const [deployConfirmOpen, setDeployConfirmOpen] = useState(false);
  const [deleteConfirmOpen, setDeleteConfirmOpen] = useState(false);
  const [viewingVersion, setViewingVersion] = useState<string | null>(
    () => savedSession?.viewingVersion ?? null,
  );
  const [viewing, setViewing] = useState<ClusterVersion | null>(
    () => savedSession?.viewing ?? null,
  );

  const deployConfirmMessage = t('clusterVersion.deployConfirmMessage');

  const guideRevision = useGuideStore((s) => s.revision);
  const guideBaseline = useRef(guideRevision);
  if (instanceId) setClusterDraftScope(instanceId);

  const reloadHead = useCallback(async () => {
    if (!instanceId) {
      setHead(emptyClusterHead());
      return emptyClusterHead();
    }
    try {
      const next = await ClusterConfigVersionApi.head(instanceId);
      setHead(next);
      return next;
    } catch (e) {
      toast('danger', errorDetail(e));
      return emptyClusterHead();
    }
  }, [instanceId]);

  useEffect(() => {
    setClusterDraftScope(instanceId);
    return () => setClusterDraftScope(null);
  }, [instanceId]);

  useEffect(() => {
    void reloadHead();
  }, [reloadHead]);

  useEffect(() => {
    writeClusterVersionShellSession(instanceId, {
      historyOpen,
      selectedVersion,
      draftEditing,
      viewingVersion,
      viewing,
    });
  }, [instanceId, historyOpen, selectedVersion, draftEditing, viewingVersion, viewing]);

  /** 配置保存已直接写入草稿；guide revision 只刷新版本头 */
  useEffect(() => {
    if (guideRevision === guideBaseline.current) return;
    guideBaseline.current = guideRevision;
    setDraftEditing(true);
    void reloadHead();
  }, [guideRevision, reloadHead]);

  const exitViewing = useCallback(() => {
    setViewingVersion(null);
    setViewing(null);
    setSelectedVersion(null);
    setLiveEpoch((value) => value + 1);
    if (head.draft_dirty) setDraftEditing(true);
  }, [head.draft_dirty]);

  const viewState = useMemo<ClusterVersionViewState | null>(() => {
    if (!viewing) return null;
    return {
      version: viewing,
      snapshot: viewing.snapshot,
      exitViewing,
    };
  }, [viewing, exitViewing]);

  const openPublish = () => {
    if (!head.draft_dirty) {
      toast('warn', t('clusterVersion.saveDraftBeforePublish'));
      return;
    }
    setSummary('');
    setPublishVersion(nextConfigVersion(head.versions));
    setPublishOpen(true);
  };

  const defaultDeployTarget = () => {
    if (selectedVersion && selectedVersion !== CLUSTER_DRAFT_VERSION) return selectedVersion;
    if (viewingVersion) return viewingVersion;
    if (head.effective_version) return head.effective_version;
    return head.published_version || head.versions[0]?.version || '';
  };

  const openDeploy = () => {
    const hasVersions = head.versions.length > 0;
    setSummary('');
    setPublishVersion(nextConfigVersion(head.versions));
    setDeployMode(hasVersions ? 'existing' : 'new');
    setDeployTargetVersion(hasVersions ? defaultDeployTarget() : '');
    setDeployOpen(true);
  };

  const publishVersionReady = checkPublishVersion(publishVersion, head.versions).ok;
  const deployReady = deployMode === 'existing'
    ? Boolean(deployTargetVersion)
    : publishVersionReady && head.draft_dirty;

  const doPublish = async (andDeploy = false) => {
    if (publishing || !publishVersionReady) return;
    if (!head.draft_dirty) {
      toast('warn', t('clusterVersion.saveDraftBeforePublish'));
      return;
    }
    setPublishing(true);
    try {
      const created = await ClusterConfigVersionApi.publish(instanceId, {
        version: publishVersion,
        description: summary,
      });
      const published = created.version;
      if (andDeploy && published) {
        await ClusterConfigVersionApi.deploy(instanceId, published);
        setSelectedVersion(published);
      }
      await reloadHead();
      setDraftEditing(false);
      setPublishOpen(false);
      setDeployOpen(false);
      setDeployConfirmOpen(false);
      setSummary('');
      setPublishVersion('');
      toast(
        'success',
        andDeploy
          ? t('clusterVersion.publishedAndDeployed', { version: published })
          : t('clusterVersion.publishedCluster', { version: published }),
      );
    } catch (e) {
      toast(
        'danger',
        t('clusterVersion.publishFailed', { detail: errorDetail(e) }),
      );
    } finally {
      setPublishing(false);
    }
  };

  const requestExistingDeploy = (version: string) => {
    if (!version || deploying) return;
    setPendingDeployVersion(version);
    setDeployConfirmKind('existing');
    setDeployConfirmOpen(true);
  };

  const requestDeployFromModal = () => {
    if (!deployReady || publishing || deploying) return;
    if (deployMode === 'existing') {
      requestExistingDeploy(deployTargetVersion);
      return;
    }
    setDeployConfirmKind('new');
    setDeployConfirmOpen(true);
  };

  const selectedRow = useMemo(
    () => head.versions.find((row) => row.version === selectedVersion) || null,
    [head.versions, selectedVersion],
  );
  const draftSelected = selectedVersion === CLUSTER_DRAFT_VERSION;

  const loadVersion = async (version: string) => {
    setSelectedVersion(version);
    setDraftEditing(false);
    try {
      const row = await ClusterConfigVersionApi.getVersion(instanceId, version);
      setViewing(row);
      setViewingVersion(version);
      toast(
        'success',
        t('clusterVersion.loadedReadonly', { version }),
      );
    } catch (e) {
      toast('danger', errorDetail(e));
    }
  };

  const loadDraft = () => {
    setSelectedVersion(CLUSTER_DRAFT_VERSION);
    setViewing(null);
    setViewingVersion(null);
    setDraftEditing(true);
    setLiveEpoch((value) => value + 1);
    toast(
      'success',
      t('clusterVersion.draftLoadedPage'),
    );
  };

  const exitDraft = () => {
    setDraftEditing(false);
    setSelectedVersion(null);
  };

  const discardDraft = async () => {
    try {
      await ClusterConfigVersionApi.deleteDraft(instanceId);
      await reloadHead();
      setDraftEditing(false);
      if (draftSelected) setSelectedVersion(null);
      toast('success', t('clusterVersion.draftCleared'));
    } catch (e) {
      toast('danger', errorDetail(e));
    }
  };

  const deployExisting = async () => {
    const version = pendingDeployVersion;
    if (!version || deploying) return;
    setDeploying(true);
    try {
      await ClusterConfigVersionApi.deploy(instanceId, version);
      await reloadHead();
      setSelectedVersion(version);
      setDeployConfirmOpen(false);
      setDeployOpen(false);
      setPendingDeployVersion(null);
      toast(
        'success',
        t('clusterVersion.deployedEffective', { version }),
      );
    } catch (e) {
      toast('danger', t('clusterVersion.deployFailed', { detail: errorDetail(e) }));
    } finally {
      setDeploying(false);
    }
  };

  const deleteSelected = async () => {
    if (!selectedVersion) return;
    const removed = selectedVersion;
    if (head.effective_version === removed) {
      setDeleteConfirmOpen(false);
      toast('warn', t('clusterVersion.effectiveCannotDelete'));
      return;
    }
    try {
      await ClusterConfigVersionApi.deleteVersion(instanceId, removed);
      await reloadHead();
      setSelectedVersion(null);
      if (viewingVersion === removed) {
        setViewing(null);
        setViewingVersion(null);
      }
      setDeleteConfirmOpen(false);
      toast('success', t('clusterVersion.deletedVersion', { version: removed }));
    } catch (e) {
      setDeleteConfirmOpen(false);
      toast('danger', errorDetail(e));
    }
  };

  const actions = (
    <>
      <button
        type="button"
        className={`btn cluster-version-manage-btn${historyOpen ? ' primary' : ''}`}
        onClick={() => setHistoryOpen((v) => !v)}
        aria-pressed={historyOpen}
        title={t('clusterVersion.versionManagement')}
      >
        <span>{t('clusterVersion.versionManagement')}</span>
        {head.draft_dirty ? (
          <span
            className="cluster-version-manage-btn__draft-warn"
            title={t('clusterVersion.uncommittedChanges')}
            aria-label={t('clusterVersion.uncommittedChanges')}
          >
            !
          </span>
        ) : null}
      </button>
      <span
        className="inline-flex"
        title={!head.draft_dirty ? t('clusterVersion.saveDraftBeforePublish') : undefined}
      >
        <button
          type="button"
          className="btn"
          onClick={openPublish}
          disabled={!head.draft_dirty}
        >
          {t('clusterVersion.publishVersion')}
        </button>
      </span>
      <button type="button" className="btn primary" onClick={openDeploy}>
        {t('clusterVersion.deployConfig')}
      </button>
    </>
  );

  return (
    <ClusterVersionViewProvider value={viewState}>
    <div className={`cluster-version-shell${historyOpen ? ' cluster-version-shell--history-open' : ''}`}>
      {header({
        actions,
        effectiveVersion: head.effective_version,
        draftDirty: Boolean(head.draft_dirty),
      })}
      <div className="cluster-version-shell__main flex min-w-0 flex-col gap-4">
        {viewing ? (
          <ViewingBanner
            version={viewing.version}
            publishedAt={viewing.published_at}
            changeSummary={viewing.change_summary}
            onExit={exitViewing}
          />
        ) : draftEditing && head.draft_dirty ? (
          <DraftEditingBanner
            updatedAt={head.draft_updated_at}
            basedOn={head.published_version}
            onPublish={openPublish}
            onDeploy={openDeploy}
            onExit={exitDraft}
          />
        ) : null}
        <div
          className="cluster-version-shell__body"
          key={viewing ? `view-${viewing.version}` : `live-${liveEpoch}`}
        >
          {children}
        </div>
      </div>

      {historyOpen ? (
        <aside className="cluster-version-history" aria-label={t('clusterVersion.versionManagement')}>
          <div className="cluster-version-history__header">
            <div className="cluster-version-history__header-title">
              <h2>{t('clusterVersion.versionManagement')}</h2>
              <span className="cluster-version-history__count">
                {t('clusterVersion.versionCount', { count: head.versions.length })}
              </span>
            </div>
            <button
              type="button"
              className="btn ghost sm cluster-version-history__close"
              onClick={() => setHistoryOpen(false)}
              aria-label={t('common.close')}
              title={t('common.close')}
            >
              <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24" strokeWidth={2} aria-hidden="true">
                <path strokeLinecap="round" strokeLinejoin="round" d="M6 18L18 6M6 6l12 12" />
              </svg>
            </button>
          </div>
          <div className="cluster-version-history__list">
            {head.draft_dirty ? (
              <button
                type="button"
                className={`cluster-version-card cluster-version-card--draft${draftSelected || draftEditing ? ' is-loaded' : ''}`}
                onClick={loadDraft}
                aria-pressed={draftSelected || draftEditing}
              >
                <div className="cluster-version-card__head">
                  <span className="cluster-version-card__icon cluster-version-card__icon--draft" aria-hidden="true">
                    {t('clusterVersion.draftIcon')}
                  </span>
                  <strong className="cluster-version-card__name">
                    {t('clusterVersion.currentDraft')}
                  </strong>
                  <div className="cluster-version-card__head-meta">
                    <span className="cluster-version-card__pill">
                      {t('clusterVersion.draft')}
                    </span>
                    <span className="cluster-version-card__pill cluster-version-card__pill--time">
                      {head.draft_updated_at ? formatTime(head.draft_updated_at) : t('common.none')}
                    </span>
                  </div>
                </div>
                {(draftSelected || draftEditing) && !viewingVersion ? (
                  <div className="cluster-version-card__loaded">
                    {t('clusterVersion.draftLoadedEditor')}
                  </div>
                ) : null}
              </button>
            ) : null}
            {head.versions.length === 0 ? (
              !head.draft_dirty ? (
                <p className="cluster-version-history__empty">
                  {t('clusterVersion.noVersionsYet')}
                </p>
              ) : null
            ) : (
              head.versions.map((row) => {
                const selected = selectedVersion === row.version;
                const isEffective = head.effective_version === row.version;
                const loaded = viewingVersion === row.version;
                return (
                  <button
                    key={row.version}
                    type="button"
                    className={`cluster-version-card${loaded || selected ? ' is-loaded' : ''}`}
                    onClick={() => void loadVersion(row.version)}
                    aria-pressed={loaded || selected}
                  >
                    <div className="cluster-version-card__head">
                      <span className="cluster-version-card__icon cluster-version-card__icon--version" aria-hidden="true">
                        V
                      </span>
                      <strong className="cluster-version-card__name mono">{row.version}</strong>
                      {isEffective ? (
                        <span className="cluster-version-card__pill cluster-version-card__pill--effective">
                          {t('clusterVersion.effective')}
                        </span>
                      ) : null}
                      <span className="cluster-version-card__pill cluster-version-card__pill--time">
                        {formatTime(row.published_at)}
                      </span>
                    </div>
                    <div className="cluster-version-card__body">
                      <div className="cluster-version-card__row">
                        <span className="cluster-version-card__label">{t('clusterVersion.author')}</span>
                        <span className="cluster-version-card__value">{row.published_by || t('common.none')}</span>
                      </div>
                      <div className="cluster-version-card__row">
                        <span className="cluster-version-card__label">{t('clusterVersion.notes')}</span>
                        <span className="cluster-version-card__value">
                          {row.change_summary || t('common.none')}
                        </span>
                      </div>
                    </div>
                    {loaded ? (
                      <div className="cluster-version-card__loaded">
                        {t('clusterVersion.historyLoadedOverwrite')}
                      </div>
                    ) : null}
                  </button>
                );
              })
            )}
          </div>
          {draftSelected || (draftEditing && head.draft_dirty && !selectedRow) ? (
            <div className="cluster-version-history__footer">
              <div className="cluster-version-history__footer-actions cluster-version-history__footer-actions--draft">
                <button
                  type="button"
                  className="btn sm"
                  onClick={() => void discardDraft()}
                >
                  {t('clusterVersion.clearDraft')}
                </button>
                <button
                  type="button"
                  className="btn sm"
                  onClick={() => {
                    setHistoryOpen(false);
                    openPublish();
                  }}
                >
                  {t('clusterVersion.publishVersion')}
                </button>
                <button
                  type="button"
                  className="btn primary sm"
                  onClick={() => {
                    setHistoryOpen(false);
                    openDeploy();
                  }}
                >
                  {t('clusterVersion.deployConfig')}
                </button>
              </div>
            </div>
          ) : selectedRow ? (
            <div className="cluster-version-history__footer">
              <div className="cluster-version-history__footer-actions">
                <span
                  className="inline-flex"
                  title={
                    head.effective_version === selectedRow.version
                      ? t('clusterVersion.effectiveCannotDelete')
                      : undefined
                  }
                >
                  <button
                    type="button"
                    className="btn danger sm"
                    disabled={deploying || head.effective_version === selectedRow.version}
                    onClick={() => setDeleteConfirmOpen(true)}
                  >
                    {t('clusterVersion.deleteVersion')}
                  </button>
                </span>
                <button
                  type="button"
                  className="btn primary sm"
                  disabled={deploying}
                  onClick={() => requestExistingDeploy(selectedRow.version)}
                >
                  {t('clusterVersion.deployConfig')}
                </button>
              </div>
            </div>
          ) : null}
        </aside>
      ) : null}

      <Modal
        open={publishOpen}
        title={t('clusterVersion.publishClusterVersion')}
        onClose={() => {
          if (!publishing) setPublishOpen(false);
        }}
        footer={
          <>
            <ModalCancelButton />
            <button
              type="button"
              className="btn primary"
              disabled={publishing || !publishVersionReady}
              onClick={() => void doPublish(false)}
            >
              {publishing ? t('clusterVersion.publishing') : t('clusterVersion.publishVersion')}
            </button>
          </>
        }
      >
        <p className="text-sm text-muted mb-3">
          {t('clusterVersion.publishHint')}
        </p>
        <div className="grid gap-3">
          <PublishVersionField
            value={publishVersion}
            onChange={setPublishVersion}
            versions={head.versions}
            disabled={publishing}
          />
          <label className="block">
            <span className="text-sm font-medium">{t('clusterVersion.publishNote')}</span>
            <input
              className="input mt-1 w-full"
              value={summary}
              maxLength={200}
              disabled={publishing}
              onChange={(e) => setSummary(e.target.value)}
              placeholder={t('clusterVersion.publishPlaceholder')}
            />
          </label>
        </div>
        {head.effective_version ? (
          <p className="text-[11px] text-muted mt-2">
            {t('clusterVersion.effective')}: {head.effective_version}
          </p>
        ) : null}
      </Modal>

      <Modal
        open={deployOpen}
        title={t('clusterVersion.deployConfig')}
        onClose={() => {
          if (!publishing && !deploying) setDeployOpen(false);
        }}
        footer={
          <>
            <ModalCancelButton />
            <button
              type="button"
              className="btn primary"
              disabled={publishing || deploying || !deployReady}
              onClick={requestDeployFromModal}
            >
              {t('clusterVersion.deployConfig')}
            </button>
          </>
        }
      >
        <div className="cluster-deploy-dialog">
          <p className="cluster-deploy-dialog__hint">
            {t('clusterVersion.deployHint')}
          </p>
          <div className="cluster-deploy-dialog__status">
            <div className="cluster-deploy-dialog__status-item">
              <span className="cluster-deploy-dialog__status-label">{t('clusterVersion.effective')}</span>
              <strong className="mono">{head.effective_version || t('common.none')}</strong>
            </div>
            <div className="cluster-deploy-dialog__status-item">
              <span className="cluster-deploy-dialog__status-label">{t('clusterVersion.latest')}</span>
              <strong className="mono">{head.published_version || t('common.none')}</strong>
            </div>
            <div className="cluster-deploy-dialog__status-item">
              <span className="cluster-deploy-dialog__status-label">{t('clusterVersion.draft')}</span>
              <strong>
                {head.draft_dirty
                  ? t('clusterVersion.unpublished')
                  : t('common.none')}
              </strong>
            </div>
          </div>
          <div className="tabs-bar cluster-deploy-dialog__tabs" role="tablist" aria-label={t('clusterVersion.deployConfig')}>
            <button
              type="button"
              role="tab"
              id="cluster-deploy-tab-existing"
              aria-selected={deployMode === 'existing'}
              aria-controls="cluster-deploy-panel-existing"
              className={`tab ${deployMode === 'existing' ? 'active' : ''}`}
              disabled={publishing || deploying}
              onClick={() => setDeployMode('existing')}
            >
              {t('clusterVersion.deployExisting')}
            </button>
            <button
              type="button"
              role="tab"
              id="cluster-deploy-tab-new"
              aria-selected={deployMode === 'new'}
              aria-controls="cluster-deploy-panel-new"
              className={`tab ${deployMode === 'new' ? 'active' : ''}`}
              disabled={publishing || deploying}
              onClick={() => setDeployMode('new')}
            >
              {t('clusterVersion.createAndDeploy')}
            </button>
          </div>
          {deployMode === 'existing' ? (
            <div
              id="cluster-deploy-panel-existing"
              role="tabpanel"
              aria-labelledby="cluster-deploy-tab-existing"
              className="cluster-deploy-dialog__panel"
            >
              {head.versions.length ? (
                <>
                  <p className="cluster-deploy-dialog__panel-hint">
                    {t('clusterVersion.deployExistingHint')}
                  </p>
                  <div className="cluster-deploy-dialog__versions" role="listbox" aria-label={t('clusterVersion.versionNumber')}>
                  {head.versions.map((row) => {
                    const selected = deployTargetVersion === row.version;
                    const isEffective = head.effective_version === row.version;
                    const isLatest = head.published_version === row.version;
                    return (
                      <button
                        key={row.version}
                        type="button"
                        role="option"
                        aria-selected={selected}
                        className={`cluster-deploy-version${selected ? ' is-selected' : ''}`}
                        disabled={publishing || deploying}
                        onClick={() => setDeployTargetVersion(row.version)}
                      >
                        <div className="cluster-deploy-version__head">
                          <strong className="mono">{row.version}</strong>
                          {isEffective ? (
                            <span className="cluster-version-card__pill cluster-version-card__pill--effective">
                              {t('clusterVersion.effective')}
                            </span>
                          ) : null}
                          {isLatest ? (
                            <span className="cluster-version-card__pill">
                              {t('clusterVersion.latest')}
                            </span>
                          ) : null}
                          <span className="cluster-version-card__pill cluster-version-card__pill--time">
                            {formatTime(row.published_at)}
                          </span>
                        </div>
                        <p className="cluster-deploy-version__meta">
                          {row.change_summary || t('common.none')}
                        </p>
                      </button>
                    );
                  })}
                  </div>
                </>
              ) : (
                <div className="cluster-deploy-dialog__empty">
                  {t('clusterVersion.noPublishedYet')}
                </div>
              )}
            </div>
          ) : (
            <div
              id="cluster-deploy-panel-new"
              role="tabpanel"
              aria-labelledby="cluster-deploy-tab-new"
              className="cluster-deploy-dialog__panel"
            >
              {head.draft_dirty ? (
                <>
                  <p className="cluster-deploy-dialog__panel-hint">
                    {t('clusterVersion.deployNewHint')}
                  </p>
                  <div className="cluster-deploy-dialog__form">
                  <PublishVersionField
                    value={publishVersion}
                    onChange={setPublishVersion}
                    versions={head.versions}
                    disabled={publishing || deploying}
                  />
                  <label className="block">
                    <span className="text-sm font-medium">{t('clusterVersion.publishNote')}</span>
                    <input
                      className="input mt-1 w-full"
                      value={summary}
                      maxLength={200}
                      disabled={publishing || deploying}
                      onChange={(e) => setSummary(e.target.value)}
                      placeholder={t('clusterVersion.deployPlaceholder')}
                    />
                  </label>
                  </div>
                </>
              ) : (
                <div className="cluster-deploy-dialog__empty">
                  {t('clusterVersion.deployNeedDraft')}
                </div>
              )}
            </div>
          )}
        </div>
      </Modal>

      <ConfirmDialog
        open={deployConfirmOpen}
        title={t('clusterVersion.deployConfig')}
        message={deployConfirmMessage}
        confirmText={t('clusterVersion.confirmDeploy')}
        onClose={() => {
          if (!deploying && !publishing) setDeployConfirmOpen(false);
        }}
        onConfirm={() => {
          if (deployConfirmKind === 'new') {
            void doPublish(true);
            return;
          }
          void deployExisting();
        }}
      />

      <ConfirmDialog
        open={deleteConfirmOpen}
        title={t('clusterVersion.deleteVersion')}
        message={t('clusterVersion.deleteVersionConfirm', { version: selectedVersion || '' })}
        confirmText={t('common.delete')}
        danger
        onClose={() => setDeleteConfirmOpen(false)}
        onConfirm={() => void deleteSelected()}
      />
    </div>
    </ClusterVersionViewProvider>
  );
}
