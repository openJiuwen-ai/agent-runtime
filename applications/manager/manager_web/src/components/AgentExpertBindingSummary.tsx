import { useTranslation } from 'react-i18next';
import { useAsync } from '../hooks/useAsync';
import { loadAgentExpertPackages } from '../services/agentWorkspace';

/** Expert capabilities come from the persisted Agent template reference. */
export function AgentExpertBindingSummary({ templateId }: { templateId: string }) {
  const { t } = useTranslation();
  const packages = useAsync(() => loadAgentExpertPackages(templateId), [templateId]);

  if (packages.loading) return <p className="text-xs text-muted" role="status">{t('agentExpertBinding.loadingExpertPackageConfiguration')}</p>;
  if (packages.error) return <div className="flex items-center gap-2 text-sm mt-3" role="alert">
    <span className="text-danger">{t('errors.loadFailed', { detail: packages.error })}</span>
    <button type="button" className="btn sm" onClick={() => void packages.reload()}>{t('common.refresh')}</button>
  </div>;
  if (!packages.data?.length) return null;

  return <section className="card !p-4 mt-3">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <strong className="text-sm">{t('agentExpertBinding.expertPackagesPublishedWithThisAgent')}</strong>
      <a className="btn sm" href="/manager/expert-package-templates" target="_blank" rel="noopener noreferrer">{t('agentExpertBinding.viewExpertPackageTemplates')} ↗</a>
    </div>
    <div className="flex flex-wrap gap-2 mt-2">
      {packages.data.map((item, index) => <div key={`${item.id}-${index}`}>
        <span className="tag">{item.name} · {item.dynamic ? t('agentExpertBinding.resolvedAtRuntime') : item.error ? t('agentExpertBinding.inspect') : item.enabled ? t('common.enabled') : t('common.disabled')}</span>
        {item.error && <p className="text-xs text-danger mt-1" role="alert">{t('errors.loadFailed', { detail: item.error })}</p>}
      </div>)}
    </div>
    <p className="text-xs text-muted mt-2">{t('agentExpertBinding.expertCapabilitiesAreReferencedByThe')}</p>
  </section>;
}
