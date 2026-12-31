import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { TemplateVersionApi, templateVersionKind } from '../services/configVersionApi';
import type { TemplateVersionHead } from '../types/templateVersion';
import { HeaderVersionTag } from './HeaderVersionTag';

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
export function VersionPinField({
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
  const [head, setHead] = useState<TemplateVersionHead | null>(null);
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
        {t('templateVersion.pinLabel')}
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
            ? t('templateVersion.selectAPublishedVersion')
            : t('templateVersion.thisTemplateHasNoPublishedVersion')}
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
          {t('templateVersion.boundVersion')}: <strong>{effective}</strong>
          {resourceId ? ` · ${clusterId}/${resourceId}` : ''}
          {' · '}
          {t('templateVersion.publishingANewTemplateVersionDoes')}
        </div>
      ) : null}
    </label>
  );
}

/** 列表行版本徽标：有草稿时展示草稿，否则展示最新版本号。 */
export function PublishedVersionBadge({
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
    if (!resourceId || !apiKind) {
      setDraftDirty(false);
      setVersion(null);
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
  }, [apiKind, resourceId]);

  if (!resourceId || !apiKind) return null;
  return (
    <HeaderVersionTag
      draftDirty={draftDirty}
      version={version}
      versionTitle={t('clusterVersion.latestVersion')}
      className="tag"
    />
  );
}

/** 集群绑定列表：展示后端记下的绑定版本。 */
export function BindingVersionBadge({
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
      <span className="tag" title={t('templateVersion.boundVersionNotSet')}>
        {t('templateVersion.unspecified')}
      </span>
    );
  }
  return (
    <span className="tag" title={t('templateVersion.boundVersionLabel')}>
      {label}
    </span>
  );
}
