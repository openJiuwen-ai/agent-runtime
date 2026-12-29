import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Modal, ModalCancelButton } from './Modal';
import { ConfirmDialog } from './ConfirmDialog';
import { formatTime } from '../utils/format';
import { toast } from '../stores/uiStore';
import {
  deleteMockVersion,
  getMockHead,
  type MockHead,
  type MockVersion,
} from '../mocks/versionUxStore';
import { TemplateVersionApi, templateVersionKind } from '../services/configVersionApi';
import { AgentVersionCompositionView } from './AgentVersionCompositionView';
import { RuntimeVersionCompositionView } from './RuntimeVersionCompositionView';
import { HeaderVersionTag } from './HeaderVersionTag';

type Props = {
  resourceKind: string;
  resourceId: string;
  /** 发布时写入版本 payload；不传则用最小占位 */
  draftPayload?: Record<string, unknown>;
  /** 兼容旧调用；发布已改由页面头部弹窗完成 */
  resolveDraft?: (payload: Record<string, unknown>) => Record<string, unknown> | null | undefined;
  title?: string;
  compact?: boolean;
  className?: string;
  onHeadChange?: (head: MockHead) => void;
};

/** 嵌在真实业务页里的版本管理 Mock 面板（localStorage，不写后端）。 */
export function MockResourceVersionPanel({
  resourceKind,
  resourceId,
  draftPayload,
  title,
  compact = false,
  className,
  onHeadChange,
}: Props) {
  const { t } = useTranslation();
  const [head, setHead] = useState<MockHead | null>(null);
  const [detail, setDetail] = useState<MockVersion | null>(null);
  const [pendingDelete, setPendingDelete] = useState<string | null>(null);

  const reload = useCallback(() => {
    if (!resourceId) {
      setHead(null);
      return;
    }
    const next = getMockHead(resourceKind, resourceId, draftPayload);
    setHead(next);
    onHeadChange?.(next);
  }, [resourceKind, resourceId, draftPayload, onHeadChange]);

  useEffect(() => {
    reload();
  }, [reload]);

  const confirmDelete = () => {
    if (!pendingDelete || !resourceId) return;
    const removed = pendingDelete;
    const next = deleteMockVersion(resourceKind, resourceId, removed);
    setHead(next);
    onHeadChange?.(next);
    if (detail?.version === removed) setDetail(null);
    setPendingDelete(null);
    toast(
      'success',
      t('mockResourceVersion.deletedVersionMock', { removed }),
    );
  };

  if (!resourceId || !head) return null;

  const heading = title || t('mockResourceVersion.versions');
  const description = (
    <>
      {t('mockResourceVersion.frontendOnlyDemoNoPersistenceOr')}
      {' · '}
      {t('mockResourceVersion.published')} <strong>{head.published_version || '—'}</strong>
      {head.draft_dirty
        ? ` · ${t('mockResourceVersion.draftHasUnpublishedChanges')}`
        : ` · ${t('mockResourceVersion.draftClean')}`}
    </>
  );

  const table = (
    <table className="table">
      <thead>
        <tr>
          <th>{t('clusterVersion.versionNumber')}</th>
          <th>{t('mockResourceVersion.description')}</th>
          <th>{t('mockResourceVersion.publishedAt')}</th>
          <th>{t('common.actions')}</th>
        </tr>
      </thead>
      <tbody>
        {head.versions.map((row) => (
          <tr key={row.version}>
            <td>
              <code>{row.version}</code>
              {head.published_version === row.version ? (
                <span className="tag ml-2">{t('mockResourceVersion.current')}</span>
              ) : null}
            </td>
            <td>{row.change_summary || '—'}</td>
            <td>{formatTime(row.published_at)}</td>
            <td>
              <div className="flex flex-wrap items-center gap-2">
                <button type="button" className="btn sm" onClick={() => setDetail(row)}>
                  {t('clusterWizard.common.details')}
                </button>
                <button
                  type="button"
                  className="btn danger sm"
                  onClick={() => setPendingDelete(row.version)}
                >
                  {t('common.delete')}
                </button>
              </div>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );

  return (
    <section
      className={className || (compact ? 'mt-4' : 'cluster-resource-list flex min-w-0 flex-col gap-4')}
      aria-label={title || t('mockResourceVersion.versionsMock')}
      style={
        compact
          ? {
              border: '1px dashed color-mix(in srgb, #b45309 50%, transparent)',
              borderRadius: 12,
              padding: '0.85rem 1rem',
              background: 'color-mix(in srgb, #b45309 6%, transparent)',
            }
          : undefined
      }
    >
      {compact ? (
        <div className="card-header" style={{ marginBottom: 8 }}>
          <div>
            <h2 style={{ fontSize: '1rem' }}>
              {heading}
              <span className="tag ml-2">{t('mockResourceVersion.mock')}</span>
            </h2>
            <p className="text-sm text-muted" style={{ margin: '0.25rem 0 0' }}>
              {description}
            </p>
          </div>
        </div>
      ) : (
        <div className="page-header cluster-resource-list__header w-full min-w-0 flex-wrap items-start gap-y-3">
          <div className="min-w-0">
            <h2 className="text-base font-semibold">
              {heading}
              <span className="tag ml-2">{t('mockResourceVersion.mock')}</span>
            </h2>
            <p className="text-sm text-muted">{description}</p>
          </div>
          <div className="cluster-resource-list__actions">
            <button type="button" className="btn sm" onClick={reload}>
              {t('redesign.refreshConfig')}
            </button>
          </div>
        </div>
      )}

      {compact ? table : <div className="card !p-0 overflow-x-auto">{table}</div>}

      {detail ? (
        <Modal
          open
          size="lg"
          title={`${t('mockResourceVersion.versionDetails')} ${detail.version}`}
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
              fallbackPayload={detail.payload}
            />
          ) : (
            <>
              <p className="text-sm text-muted mb-2">
                {t('mockResourceVersion.fullContentSnapshotMockRootsInclude')}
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
        open={Boolean(pendingDelete)}
        title={t('clusterVersion.deleteVersion')}
        message={t('mockResourceVersion.deleteVersionThisCannotBeUndone', { value: pendingDelete || '' })}
        confirmText={t('common.delete')}
        danger
        onClose={() => setPendingDelete(null)}
        onConfirm={confirmDelete}
      />
    </section>
  );
}

type PinProps = {
  clusterId: string;
  resourceId?: string;
  templateKind: string;
  templateId: string;
  value: string | null;
  onChange: (next: string | null) => void;
  disabled?: boolean;
  required?: boolean;
  showBoundHint?: boolean;
};

/** 集群绑定：选择某一已发布模板版本。 */
export function MockVersionPinField({
  clusterId,
  resourceId,
  templateKind,
  templateId,
  value,
  onChange,
  disabled,
  required = false,
  showBoundHint = true,
}: PinProps) {
  const { t } = useTranslation();
  const [head, setHead] = useState<MockHead | null>(null);
  const apiKind = templateVersionKind(templateKind);

  useEffect(() => {
    if (!templateId || !apiKind) {
      setHead(null);
      return;
    }
    let cancelled = false;
    void TemplateVersionApi.head(apiKind, templateId)
      .then((next) => {
        if (!cancelled) setHead(next);
      })
      .catch(() => {
        if (!cancelled) setHead({ published_version: null, draft_dirty: false, draft_updated_at: null, versions: [] });
      });
    return () => {
      cancelled = true;
    };
  }, [apiKind, templateId]);

  useEffect(() => {
    if (value || !head?.published_version) return;
    onChange(head.published_version);
  }, [head?.published_version, onChange, value]);

  const versions = head?.versions || [];
  const effective = value || '—';
  const fieldDisabled = disabled || !templateId || versions.length === 0;

  return (
    <label className="block mb-3">
      <span className="text-sm font-medium">
        {t('mockResourceVersion.templateVersion')}
        {required ? <span className="text-danger ml-0.5" aria-hidden="true">*</span> : null}
      </span>
      <select
        className="select mt-1 w-full"
        disabled={fieldDisabled}
        required={required}
        aria-required={required}
        value={value || ''}
        onChange={(e) => onChange(e.target.value || null)}
      >
        <option value="">
          {!templateId || versions.length
            ? t('mockResourceVersion.selectAPublishedVersion')
            : t('mockResourceVersion.thisTemplateHasNoPublishedVersion')}
        </option>
        {versions.map((row) => (
          <option key={row.version} value={row.version}>
            {row.version}
            {row.change_summary ? ` · ${row.change_summary}` : ''}
          </option>
        ))}
      </select>
      {showBoundHint ? (
        <div className="text-[11px] text-muted mt-1">
          {t('mockResourceVersion.boundVersion')}: <strong>{effective}</strong>
          {resourceId ? ` · ${clusterId}/${resourceId}` : ''}
          {' · '}
          {t('mockResourceVersion.publishingANewTemplateVersionDoes')}
        </div>
      ) : null}
    </label>
  );
}

/** 列表行版本徽标：API 模板有草稿时展示草稿，否则展示最新版本号。 */
export function MockPublishedVersionBadge({
  resourceKind,
  resourceId,
}: {
  resourceKind: string;
  resourceId: string;
}) {
  const { t } = useTranslation();
  const [version, setVersion] = useState<string | null>(null);
  const [draftDirty, setDraftDirty] = useState(false);
  const apiKind = templateVersionKind(resourceKind);

  useEffect(() => {
    if (!resourceId) return;
    if (!apiKind) {
      setDraftDirty(false);
      setVersion(getMockHead(resourceKind, resourceId).published_version);
      return;
    }
    let cancelled = false;
    void TemplateVersionApi.head(apiKind, resourceId)
      .then((head) => {
        if (cancelled) return;
        setDraftDirty(Boolean(head.draft_dirty));
        setVersion(head.published_version);
      })
      .catch(() => {
        if (cancelled) return;
        setDraftDirty(false);
        setVersion(null);
      });
    return () => {
      cancelled = true;
    };
  }, [apiKind, resourceKind, resourceId]);

  if (!resourceId) return null;
  return (
    <HeaderVersionTag
      draftDirty={Boolean(apiKind) && draftDirty}
      version={version}
      versionTitle={apiKind ? t('clusterVersion.latestVersion') : t('mockResourceVersion.publishedVersion')}
      className="tag"
    />
  );
}

/** 集群绑定列表：展示后端记下的绑定版本。 */
export function MockBindingVersionBadge({
  clusterId,
  resourceId,
  templateKind,
  templateId,
  refVersion,
}: {
  clusterId: string;
  resourceId: string;
  templateKind: string;
  templateId: string;
  refVersion?: string | null;
}) {
  const { t } = useTranslation();
  void clusterId;
  void resourceId;
  void templateKind;
  void templateId;
  const label = (refVersion || '').trim();

  if (!label) {
    return (
      <span className="tag" title={t('mockResourceVersion.boundVersionNotSet')}>
        {t('mockResourceVersion.unspecified')}
      </span>
    );
  }
  return (
    <span className="tag" title={t('mockResourceVersion.boundVersion2')}>
      {label}
    </span>
  );
}
