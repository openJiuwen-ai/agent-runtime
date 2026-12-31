import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Modal, ModalCancelButton } from './Modal';
import { ConfirmDialog } from './ConfirmDialog';
import { PublishVersionField } from './PublishVersionField';
import { toast } from '../stores/uiStore';
import { checkPublishVersion, nextConfigVersion } from '../utils/configVersion';
import { formatTime } from '../utils/format';
import { ApiError } from '../services/api';
import { ClusterConfigVersionApi, emptyClusterHead } from '../services/configVersionApi';
import type { ClusterVersionHead } from '../types/clusterVersion';
import './ClusterVersionControls.css';

type DeployMode = 'existing' | 'new';
type DeployConfirmKind = 'existing' | 'new';

function errorDetail(error: unknown): string {
  return error instanceof ApiError ? error.detail : (error as Error).message;
}

/** Reuse the cluster workspace deploy dialog so the setup wizard can push config on the last step. */
export function ClusterConfigDeployButton({
  instanceId,
  disabled = false,
  className = 'btn primary',
}: {
  instanceId: string;
  disabled?: boolean;
  className?: string;
}) {
  const { t } = useTranslation();
  const [head, setHead] = useState<ClusterVersionHead>(emptyClusterHead);
  const [deployOpen, setDeployOpen] = useState(false);
  const [deployMode, setDeployMode] = useState<DeployMode>('existing');
  const [deployTargetVersion, setDeployTargetVersion] = useState('');
  const [deployConfirmKind, setDeployConfirmKind] = useState<DeployConfirmKind>('existing');
  const [pendingDeployVersion, setPendingDeployVersion] = useState<string | null>(null);
  const [summary, setSummary] = useState('');
  const [publishVersion, setPublishVersion] = useState('');
  const [publishing, setPublishing] = useState(false);
  const [deploying, setDeploying] = useState(false);
  const [deployConfirmOpen, setDeployConfirmOpen] = useState(false);

  const reloadHead = useCallback(async () => {
    if (!instanceId) {
      setHead(emptyClusterHead());
      return emptyClusterHead();
    }
    try {
      const next = await ClusterConfigVersionApi.head(instanceId);
      setHead(next);
      return next;
    } catch (error) {
      toast('danger', errorDetail(error));
      return emptyClusterHead();
    }
  }, [instanceId]);

  useEffect(() => {
    void reloadHead();
  }, [reloadHead]);

  const publishVersionReady = checkPublishVersion(publishVersion, head.versions).ok;
  const deployReady = deployMode === 'existing'
    ? Boolean(deployTargetVersion)
    : publishVersionReady && head.draft_dirty;

  const openDeploy = async () => {
    const next = await reloadHead();
    const hasVersions = next.versions.length > 0;
    setSummary('');
    setPublishVersion(nextConfigVersion(next.versions));
    setDeployMode(hasVersions ? 'existing' : 'new');
    setDeployTargetVersion(
      hasVersions
        ? (next.effective_version || next.published_version || next.versions[0]?.version || '')
        : '',
    );
    setDeployOpen(true);
  };

  const doPublishAndDeploy = async () => {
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
      if (published) await ClusterConfigVersionApi.deploy(instanceId, published);
      await reloadHead();
      setDeployOpen(false);
      setDeployConfirmOpen(false);
      setSummary('');
      setPublishVersion('');
      toast('success', t('clusterVersion.publishedAndDeployed', { version: published }));
    } catch (error) {
      toast('danger', t('clusterVersion.publishFailed', { detail: errorDetail(error) }));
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

  const deployExisting = async () => {
    const version = pendingDeployVersion;
    if (!version || deploying) return;
    setDeploying(true);
    try {
      await ClusterConfigVersionApi.deploy(instanceId, version);
      await reloadHead();
      setDeployConfirmOpen(false);
      setDeployOpen(false);
      setPendingDeployVersion(null);
      toast('success', t('clusterVersion.deployedEffective', { version }));
    } catch (error) {
      toast('danger', t('clusterVersion.deployFailed', { detail: errorDetail(error) }));
    } finally {
      setDeploying(false);
    }
  };

  return (
    <>
      <button
        type="button"
        className={className}
        disabled={disabled || publishing || deploying}
        onClick={() => void openDeploy()}
      >
        {t('clusterVersion.deployConfig')}
      </button>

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
                {head.draft_dirty ? t('clusterVersion.unpublished') : t('common.none')}
              </strong>
            </div>
          </div>
          <div className="tabs-bar cluster-deploy-dialog__tabs" role="tablist" aria-label={t('clusterVersion.deployConfig')}>
            <button
              type="button"
              role="tab"
              id="wizard-deploy-tab-existing"
              aria-selected={deployMode === 'existing'}
              aria-controls="wizard-deploy-panel-existing"
              className={`tab ${deployMode === 'existing' ? 'active' : ''}`}
              disabled={publishing || deploying}
              onClick={() => setDeployMode('existing')}
            >
              {t('clusterVersion.deployExisting')}
            </button>
            <button
              type="button"
              role="tab"
              id="wizard-deploy-tab-new"
              aria-selected={deployMode === 'new'}
              aria-controls="wizard-deploy-panel-new"
              className={`tab ${deployMode === 'new' ? 'active' : ''}`}
              disabled={publishing || deploying}
              onClick={() => setDeployMode('new')}
            >
              {t('clusterVersion.createAndDeploy')}
            </button>
          </div>
          {deployMode === 'existing' ? (
            <div
              id="wizard-deploy-panel-existing"
              role="tabpanel"
              aria-labelledby="wizard-deploy-tab-existing"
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
              id="wizard-deploy-panel-new"
              role="tabpanel"
              aria-labelledby="wizard-deploy-tab-new"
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
                        onChange={(event) => setSummary(event.target.value)}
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
        message={t('clusterVersion.deployConfirmMessage')}
        confirmText={t('clusterVersion.confirmDeploy')}
        onClose={() => {
          if (!deploying && !publishing) setDeployConfirmOpen(false);
        }}
        onConfirm={() => {
          if (deployConfirmKind === 'new') {
            void doPublishAndDeploy();
            return;
          }
          void deployExisting();
        }}
      />
    </>
  );
}
