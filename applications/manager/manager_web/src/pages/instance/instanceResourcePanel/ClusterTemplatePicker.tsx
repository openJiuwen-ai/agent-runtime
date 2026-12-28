import { useId, useState } from 'react';
import { useTranslation } from 'react-i18next';
import '../instanceAccessPanel/instanceBinding.css';

interface Props {
  kind: 'runtime' | 'agent';
  candidates: { id: string; label: string; enabled?: boolean }[];
  value: string;
  onChange: (id: string) => void;
  loading: boolean;
  error: string | null;
  disabled?: boolean;
  onReload: () => void;
  onManage: () => void;
}

/** Match the admission picker, with a single template choice per resource binding. */
export function ClusterTemplatePicker({ kind, candidates, value, onChange, loading, error, disabled, onReload, onManage }: Props) {
  const { t } = useTranslation();
  const radioName = useId();
  const [query, setQuery] = useState('');
  const subject = kind === 'runtime' ? t('clusterTemplatePicker.runtimeTemplates') : t('clusterTemplatePicker.agentTemplates');
  const page = kind === 'runtime' ? t('serviceConfigTemplate.title') : t('agentTemplate.title');
  const returnLabel = kind === 'runtime' ? t('clusterTemplatePicker.returnToClusterRuntimeResources') : t('agentWorkspace.returnToCluster');
  const keyword = query.trim().toLowerCase();
  const filtered = candidates.filter(item => `${item.label} ${item.id}`.toLowerCase().includes(keyword));
  const selected = candidates.find(item => item.id === value && item.enabled !== false);
  const manageButton = (primary = false) => <button type="button" className={`btn${primary ? ' primary' : ''}`} onClick={onManage}>{t('instanceBinding.open', { page })} →</button>;

  if (loading) return <div className="admission-picker-empty" role="status">{t('clusterTemplatePicker.loadingAvailable', { subject })}</div>;
  if (error) return <div className="admission-picker-empty" role="alert"><strong>{t('clusterTemplatePicker.couldNotLoad', { subject })}</strong><p>{error}</p><button type="button" className="btn" onClick={onReload}>{t('clusterWizard.common.retry')}</button></div>;
  if (!candidates.some(item => item.enabled !== false)) return <div className="admission-picker-empty">
    <span className="admission-picker-empty__icon" aria-hidden="true">＋</span>
    <h3>{candidates.length === 0 ? t('instanceBinding.createToGetStarted', { subject }) : t('clusterTemplatePicker.enableATemplateToUse', { subject })}</h3>
    <p>{t('clusterTemplatePicker.createOrEnableThenUseTo', { subject, returnLabel })}</p>
    {manageButton(true)}
  </div>;

  return <div>
    <div className="admission-picker-toolbar"><div><strong>{t('clusterTemplatePicker.select', { subject })}<span className="text-danger ml-0.5" aria-hidden="true">*</span></strong><p>{t('clusterTemplatePicker.missingATemplateCreateOrEnable', { subject })}</p></div>{manageButton()}</div>
    <input className="input w-full mb-2" aria-label={t('instanceBinding.search', { subject })} placeholder={t('instanceBinding.searchByNameOrId', { subject })} value={query} onChange={event => setQuery(event.target.value)} />
    <div className="admission-picker-list" role="radiogroup" aria-label={t('clusterTemplatePicker.select2', { subject })}>
      {filtered.map(item => <label key={item.id}>
        <input type="radio" name={radioName} value={item.id} checked={value === item.id} disabled={disabled || item.enabled === false} onChange={() => onChange(item.id)} />
        <span className="min-w-0"><span className="block break-words">{item.label}{item.enabled === false && <span className="tag ml-2">{t('clusterWizard.common.disabled')}</span>}</span><span className="block text-xs text-muted mono break-all">{item.id}</span></span>
      </label>)}
      {filtered.length === 0 && <div className="admission-picker-empty"><p>{t('clusterTemplatePicker.noMatch', { query, subject })}</p><button type="button" className="btn sm" onClick={() => setQuery('')}>{t('instanceBinding.clearSearch')}</button></div>}
    </div>
    <p className="text-xs text-muted mt-2">{t('clusterTemplatePicker.selectedYourSelectionAndBindingSettings', { detail: selected ? 1 : 0 })}</p>
  </div>;
}
