import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { ConfirmDialog } from './ConfirmDialog';
import { Modal, ModalCancelButton } from './Modal';
import { AgentVersionCompositionView } from './AgentVersionCompositionView';
import { RuntimeVersionCompositionView } from './RuntimeVersionCompositionView';
import { toast } from '../stores/uiStore';
import { formatTime } from '../utils/format';
import { ApiError } from '../services/api';
import {
  emptyTemplateHead,
  TemplateVersionApi,
  templateVersionKind,
} from '../services/configVersionApi';
import type { TemplateVersion, TemplateVersionHead } from '../types/templateVersion';
import './ClusterVersionControls.css';

export const TEMPLATE_DRAFT_VERSION = '__draft__';

type Chrome = {
  actions: ReactNode;
  publishedVersion: string | null;
  draftDirty: boolean;
};

type Props = {
  resourceKind: string;
  resourceId: string;
  draftPayload?: Record<string, unknown>;
  refreshToken?: number;
  boundVersions?: string[];
  onPublish: () => void;
  onHeadChange?: (head: TemplateVersionHead) => void;
  onViewingChange?: (viewing: TemplateVersion | null) => void;
  header: (chrome: Chrome) => ReactNode;
  children: ReactNode;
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
          {t('templateVersion.sameTabLayoutContentIsA')}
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
  onExit,
}: {
  updatedAt: string | null;
  basedOn: string | null;
  onPublish: () => void;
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
        <button type="button" className="btn primary sm" onClick={onPublish}>
          {t('templateVersion.publish')}
        </button>
      </div>
    </div>
  );
}

/** 模板详情页：右上角版本管理 / 发布 + 右侧版本栏，对接后端版本 API。 */
export function TemplateVersionShell({
  resourceKind,
  resourceId,
  draftPayload,
  refreshToken = 0,
  boundVersions = [],
  onPublish,
  onHeadChange,
  onViewingChange,
  header,
  children,
}: Props) {
  const { t } = useTranslation();
  const apiKind = templateVersionKind(resourceKind);
  const [head, setHead] = useState<TemplateVersionHead>(emptyTemplateHead);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [selectedVersion, setSelectedVersion] = useState<string | null>(null);
  const [viewingVersion, setViewingVersion] = useState<string | null>(null);
  const [draftEditing, setDraftEditing] = useState(false);
  const [deleteConfirmOpen, setDeleteConfirmOpen] = useState(false);
  const [detail, setDetail] = useState<TemplateVersion | null>(null);
  const [viewingDetail, setViewingDetail] = useState<TemplateVersion | null>(null);

  const reloadHead = useCallback(async () => {
    if (!apiKind || !resourceId) {
      const empty = emptyTemplateHead();
      setHead(empty);
      onHeadChange?.(empty);
      return;
    }
    try {
      const next = await TemplateVersionApi.head(apiKind, resourceId);
      setHead(next);
      onHeadChange?.(next);
    } catch (e) {
      toast('danger', errorDetail(e));
    }
  }, [apiKind, resourceId, onHeadChange]);

  useEffect(() => {
    void reloadHead();
  }, [reloadHead, refreshToken]);

  const viewing = viewingDetail && viewingVersion === viewingDetail.version ? viewingDetail : null;

  useEffect(() => {
    onViewingChange?.(viewing);
  }, [viewing, onViewingChange]);

  const exitViewing = useCallback(() => {
    setViewingVersion(null);
    setViewingDetail(null);
    setSelectedVersion(null);
    if (head.draft_dirty) setDraftEditing(true);
  }, [head.draft_dirty]);

  const loadVersion = async (version: string) => {
    if (!apiKind) return;
    setSelectedVersion(version);
    setDraftEditing(false);
    try {
      const row = await TemplateVersionApi.getVersion(apiKind, resourceId, version);
      setViewingDetail(row);
      setViewingVersion(version);
      toast(
        'success',
        t('clusterVersion.loadedReadonly', { version }),
      );
    } catch (e) {
      toast('danger', t('templateVersion.failedToLoadVersion', { detail: errorDetail(e) }));
    }
  };

  const loadDraft = () => {
    setSelectedVersion(TEMPLATE_DRAFT_VERSION);
    setViewingVersion(null);
    setViewingDetail(null);
    setDraftEditing(true);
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
    if (!apiKind) return;
    try {
      await TemplateVersionApi.deleteDraft(apiKind, resourceId);
      await reloadHead();
      setDraftEditing(false);
      if (selectedVersion === TEMPLATE_DRAFT_VERSION) setSelectedVersion(null);
      toast('success', t('clusterVersion.draftCleared'));
    } catch (e) {
      toast('danger', t('templateVersion.failedToClearDraft', { detail: errorDetail(e) }));
    }
  };

  const selectedRow = head.versions.find((row) => row.version === selectedVersion) || null;
  const draftSelected = selectedVersion === TEMPLATE_DRAFT_VERSION;
  const boundSet = useMemo(() => new Set(boundVersions), [boundVersions]);
  const publishDisabled = Boolean(viewingVersion) || !head.draft_dirty;
  const publishDisabledHint = viewingVersion
    ? t('agentDetail.exitHistoryViewBeforePublishing')
    : !head.draft_dirty
      ? t('clusterVersion.saveDraftBeforePublish')
      : undefined;

  const openDetail = async (row: TemplateVersion) => {
    if (!apiKind) {
      setDetail(row);
      return;
    }
    try {
      const full = row.payload && Object.keys(row.payload).length
        ? row
        : await TemplateVersionApi.getVersion(apiKind, resourceId, row.version);
      setDetail(full);
    } catch (e) {
      toast('danger', t('templateVersion.failedToLoadVersionDetails', { detail: errorDetail(e) }));
    }
  };

  const deleteSelected = async () => {
    if (!apiKind || !selectedVersion || selectedVersion === TEMPLATE_DRAFT_VERSION) return;
    if (boundSet.has(selectedVersion)) {
      setDeleteConfirmOpen(false);
      toast('warn', t('templateVersion.aVersionBoundToACluster'));
      return;
    }
    const removed = selectedVersion;
    try {
      await TemplateVersionApi.deleteVersion(apiKind, resourceId, removed);
      await reloadHead();
      setSelectedVersion(null);
      if (viewingVersion === removed) {
        setViewingVersion(null);
        setViewingDetail(null);
      }
      if (detail?.version === removed) setDetail(null);
      setDeleteConfirmOpen(false);
      toast('success', t('templateVersion.deletedVersion', { removed }));
    } catch (e) {
      setDeleteConfirmOpen(false);
      toast('danger', t('errors.deleteFailed', { detail: errorDetail(e) }));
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
      <span className="inline-flex" title={publishDisabledHint}>
        <button
          type="button"
          className="btn primary"
          onClick={onPublish}
          disabled={publishDisabled}
        >
          {t('clusterVersion.publishVersion')}
        </button>
      </span>
    </>
  );

  return (
    <div className={`cluster-version-shell${historyOpen ? ' cluster-version-shell--history-open' : ''}`}>
      {header({
        actions,
        publishedVersion: head.published_version,
        draftDirty: head.draft_dirty,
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
            onPublish={onPublish}
            onExit={exitDraft}
          />
        ) : null}
        {children}
      </div>

      {historyOpen ? (
        <aside className="cluster-version-history" aria-label={t('clusterVersion.versionManagement')}>
          <div className="cluster-version-history__header">
            <div className="cluster-version-history__header-title">
              <h2>{t('clusterVersion.versionManagement')}</h2>
              <span className="cluster-version-history__count">
                {t('templateVersion.versions', { length: head.versions.length })}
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
                      {head.draft_updated_at ? formatTime(head.draft_updated_at) : '—'}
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
                  {t('templateVersion.noVersionsYetClickPublishTo')}
                </p>
              ) : null
            ) : (
              head.versions.map((row) => {
                const selected = selectedVersion === row.version;
                const isLatest = head.published_version === row.version;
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
                      {isLatest ? (
                        <span className="cluster-version-card__pill cluster-version-card__pill--effective">
                          {t('clusterVersion.latest')}
                        </span>
                      ) : null}
                      <span className="cluster-version-card__pill cluster-version-card__pill--time">
                        {formatTime(row.published_at)}
                      </span>
                    </div>
                    <div className="cluster-version-card__body">
                      <div className="cluster-version-card__row">
                        <span className="cluster-version-card__label">{t('clusterVersion.author')}</span>
                        <span className="cluster-version-card__value">{row.published_by || '—'}</span>
                      </div>
                      <div className="cluster-version-card__row">
                        <span className="cluster-version-card__label">{t('clusterVersion.notes')}</span>
                        <span className="cluster-version-card__value">
                          {row.change_summary || '—'}
                        </span>
                      </div>
                    </div>
                    {loaded ? (
                      <div className="cluster-version-card__loaded">
                        {t('templateVersion.loadedOntoThePageAsA')}
                      </div>
                    ) : null}
                  </button>
                );
              })
            )}
          </div>
          {draftSelected || (draftEditing && head.draft_dirty && !selectedRow) ? (
            <div className="cluster-version-history__footer">
              <div className="cluster-version-history__footer-actions">
                <button type="button" className="btn sm" onClick={() => void discardDraft()}>
                  {t('clusterVersion.clearDraft')}
                </button>
                <button
                  type="button"
                  className="btn primary sm"
                  onClick={() => {
                    setHistoryOpen(false);
                    onPublish();
                  }}
                >
                  {t('templateVersion.publish')}
                </button>
              </div>
            </div>
          ) : selectedRow ? (
            <div className="cluster-version-history__footer">
              <div className="cluster-version-history__footer-actions">
                <span
                  className="inline-flex"
                  title={
                    boundSet.has(selectedRow.version)
                      ? t('templateVersion.aVersionBoundToACluster')
                      : undefined
                  }
                >
                  <button
                    type="button"
                    className="btn danger sm"
                    disabled={boundSet.has(selectedRow.version)}
                    onClick={() => setDeleteConfirmOpen(true)}
                  >
                    {t('clusterVersion.deleteVersion')}
                  </button>
                </span>
                <button
                  type="button"
                  className="btn sm"
                  onClick={() => void openDetail(selectedRow)}
                >
                  {t('clusterWizard.common.details')}
                </button>
              </div>
            </div>
          ) : null}
        </aside>
      ) : null}

      {detail ? (
        <Modal
          open
          size="lg"
          title={`${t('templateVersion.versionDetails')} ${detail.version}`}
          onClose={() => setDetail(null)}
          footer={<ModalCancelButton>{t('common.close')}</ModalCancelButton>}
        >
          {resourceKind === 'agent_template' ? (
            <AgentVersionCompositionView
              variant="detail"
              resolvedPayload={detail.resolved_payload}
              fallbackPayload={detail.payload}
            />
          ) : resourceKind === 'service_config_template' ? (
            <RuntimeVersionCompositionView
              resolvedPayload={detail.resolved_payload}
              fallbackPayload={
                detail.payload?.main_container_id || detail.payload?.template_name
                  ? detail.payload
                  : { ...(draftPayload || {}), ...(detail.payload || {}) }
              }
            />
          ) : (
            <>
              <p className="text-sm text-muted mb-2">
                {t('templateVersion.fullContentSnapshotRootsIncludeSnapshot')}
              </p>
              <pre
                className="mono text-xs"
                style={{
                  maxHeight: 420,
                  overflow: 'auto',
                  padding: '0.85rem 1rem',
                  borderRadius: 10,
                  background: 'color-mix(in srgb, currentColor 6%, transparent)',
                }}
              >
                {JSON.stringify(
                  { payload: detail.payload, resolved_payload: detail.resolved_payload ?? null },
                  null,
                  2,
                )}
              </pre>
            </>
          )}
        </Modal>
      ) : null}

      <ConfirmDialog
        open={deleteConfirmOpen}
        title={t('clusterVersion.deleteVersion')}
        message={t('templateVersion.deleteVersionThisCannotBeUndone', { value: selectedVersion || '' })}
        confirmText={t('common.delete')}
        danger
        onClose={() => setDeleteConfirmOpen(false)}
        onConfirm={() => void deleteSelected()}
      />
    </div>
  );
}
