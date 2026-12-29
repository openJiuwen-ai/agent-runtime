import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { WorkspaceNote } from './WorkspaceNote';
import { resourceCatalog } from '../config/resources';
import { useRouter } from '../router';

/**
 * Resource pages share the same product rule: the catalog prepares reusable
 * definitions, while a specific Agent or cluster decides where they take effect.
 * Width uses the shared .manager-page soft cap (1780px).
 */
export function ResourceWorkspaceFrame({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const { path } = useRouter();
  const resource = resourceCatalog.find((entry) => entry.path === path);
  const experts = path === '/expert-package-templates';
  return (
    <div className="manager-page resource-workspace">
      {children}
      <WorkspaceNote title={resource ? t(`${resource.key}.title`) : t('nav.agentResources')}>
        {experts ? (t('common.composeExpertsAndExpertGroupsInto')) : <>
          {resource && <>{t(`${resource.key}.subtitle`)}{t('common.sentenceEnd')}</>}
          {t('common.referenceSavedResourcesFromAnAgent')}
        </>}
      </WorkspaceNote>
    </div>
  );
}
