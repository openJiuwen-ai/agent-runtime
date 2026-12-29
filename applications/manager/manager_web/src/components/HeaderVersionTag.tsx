import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ClusterConfigVersionApi } from '../services/configVersionApi';
import { resolveHeaderVersionTag } from '../utils/headerVersionTag';

export function HeaderVersionTag({
  draftDirty,
  version,
  versionTitle,
  className = 'tag shrink-0',
}: {
  draftDirty: boolean;
  version: string | null | undefined;
  versionTitle: string;
  className?: string;
}) {
  const { t } = useTranslation();
  const tag = resolveHeaderVersionTag(draftDirty, version);
  if (!tag) return null;
  if (tag.kind === 'draft') {
    return (
      <span className={className} title={t('clusterVersion.currentDraft')}>
        {t('clusterVersion.draft')}
      </span>
    );
  }
  return (
    <span className={className} title={versionTitle}>
      {tag.version}
    </span>
  );
}

/** 集群列表：有草稿展示草稿，否则展示当前生效版本。 */
export function ClusterHeaderVersionBadge({ clusterId }: { clusterId: string }) {
  const { t } = useTranslation();
  const [draftDirty, setDraftDirty] = useState(false);
  const [version, setVersion] = useState<string | null>(null);

  useEffect(() => {
    if (!clusterId) return;
    let cancelled = false;
    void ClusterConfigVersionApi.head(clusterId)
      .then((head) => {
        if (cancelled) return;
        setDraftDirty(Boolean(head.draft_dirty));
        setVersion(head.effective_version);
      })
      .catch(() => {
        if (cancelled) return;
        setDraftDirty(false);
        setVersion(null);
      });
    return () => {
      cancelled = true;
    };
  }, [clusterId]);

  return (
    <HeaderVersionTag
      draftDirty={draftDirty}
      version={version}
      versionTitle={t('clusterWorkspaceNav.effectiveVersionLastDeploy')}
      className="tag"
    />
  );
}
