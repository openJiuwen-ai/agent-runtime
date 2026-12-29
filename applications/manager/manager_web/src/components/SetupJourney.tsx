import { useId, useState } from 'react';
import { create } from 'zustand';
import { useTranslation } from 'react-i18next';
import { useRouter } from '../router';
import { useAuth } from '../auth/AuthContext';
import { InstanceApi, isPlatformAdmin } from '../services/api';
import { useAsync } from '../hooks/useAsync';
import { useGuideStore } from '../stores/guideStore';
import { collectPages } from '../utils/overview';
import { runtimeCatalogPath } from '../utils/runtimeResourceNavigation';
import { agentPreparationCatalogPath } from '../utils/agentFlowContext';
import { emptySetupGuide, setupGuideClusterPath, setupGuideRouteCluster, type SetupGuideSelection } from '../utils/setupGuide';
import './SetupJourney.css';

export const useSetupJourney = create<SetupGuideSelection & {
  open: (stage: number) => void;
  selectCluster: (clusterId: string) => void;
  toggleOptional: () => void;
}>(set => ({
  ...emptySetupGuide,
  open: stage => set({ stage }),
  selectCluster: clusterId => set({ clusterId }),
  toggleOptional: () => set(state => ({ showOptional: !state.showOptional })),
}));

type GuideTask = { title: string; description: string; href: string };

/** Stage and cluster selection only update the guide; action buttons navigate. */
export function SetupJourney({ compact = false, onNavigate }: { compact?: boolean; onNavigate?: () => void }) {
  const { stage, open, clusterId, selectCluster, showOptional, toggleOptional } = useSetupJourney();
  const { user } = useAuth();
  const { navigate, path, params } = useRouter();
  const { t } = useTranslation();
  const revision = useGuideStore(state => state.revision);
  const selectId = useId();
  const admin = isPlatformAdmin(user);
  const clusters = useAsync(async () => admin ? collectPages((page, page_size) => InstanceApi.list({ page, page_size })) : [], [user?.user_id, admin, revision]);
  const routeCluster = setupGuideRouteCluster(path, params);
  const [clusterChoice, setClusterChoice] = useState<{ route: string; id: string } | null>(null);
  const requestedId = clusterChoice?.route === routeCluster ? clusterChoice.id : routeCluster || clusterId;
  const selected = clusters.data?.find(row => row.cluster_id === requestedId);
  const targetId = !clusters.loading && !clusters.error && selected ? selected.cluster_id : '';
  const to = (section: Parameters<typeof setupGuideClusterPath>[1]) => setupGuideClusterPath(targetId, section, path, params);
  const preparationContext = routeCluster === targetId ? params : new URLSearchParams();
  const go = (href: string | null) => { if (href) { onNavigate?.(); navigate(href); } };
  const current = Math.max(0, Math.min(stage, 3));
  const stages = [
    { title: t('setupJourney.prepareResources'), summary: t('setupJourney.connectAModelAndOptionallyAdd') },
    { title: t('setupJourney.prepareTemplates'), summary: t('setupJourney.defineAgentCapabilitiesAndRuntimeSettings') },
    { title: t('setupJourney.configureACluster'), summary: t('setupJourney.configureAdmissionAgentResourcesAndRuntime') },
    { title: t('setupJourney.verifyUsage'), summary: t('setupJourney.checkConnectivityAccountAccessAndA') },
  ];
  const tasks: GuideTask[][] = [
    [
      { title: t('modelTemplate.title'), description: t('setupJourney.addCallableModelsForAgentTemplates'), href: '/model-templates' },
    ],
    [
      { title: t('agentTemplate.title'), description: t('setupJourney.chooseADefaultModelAndOptional'), href: agentPreparationCatalogPath(targetId, preparationContext) },
      { title: t('serviceConfigTemplate.title'), description: t('setupJourney.manageReusableRuntimeTemplatesAndBind'), href: runtimeCatalogPath('service-config-templates', preparationContext, targetId) },
    ],
  ];
  const optional: GuideTask[] = [
    { title: t('skillsHub.title'), description: t('setupJourney.configurePresetSkillsAndSkillSources'), href: '/skill-prebuilt-templates' },
    { title: t('mcpConnectors.title'), description: t('setupJourney.configurePresetConnectorsAndConnectorSources'), href: '/mcp-templates' },
    { title: t('safetyGuardrails.title'), description: t('setupJourney.controlToolPermissionsAndBehavior'), href: '/safety-guardrails' },
    { title: t('policies.templateRef.slots.execution_guard'), description: t('setupJourney.configureRepeatRetriesAndTheTool'), href: '/execution-guard-templates' },
    { title: t('policies.templateRef.slots.advanced_config'), description: t('setupJourney.manageProgressiveToolsMemoryAndRelated'), href: '/advanced-config-templates' },
    { title: t('policies.templateRef.slots.a2ui'), description: t('setupJourney.manageInteractiveUiSwitchesForAgent'), href: '/a2ui-templates' },
    { title: t('policies.templateRef.slots.recommendation'), description: t('setupJourney.manageRecipesForTopicRecommendationsPrompts'), href: '/recommendation-templates' },
    { title: t('embeddingTemplate.title'), description: t('setupJourney.provideEmbeddingsForRetrieval'), href: '/embedding-templates' },
    // A2A 管理页签暂时隐藏
    // { title: tr('A2A管理', 'A2A management'), description: tr('管理外部 Agent 接入与访问策略。', 'Manage external Agents and access policies.'), href: '/a2a-management' },
    { title: t('setupJourney.expertPackages'), description: t('setupJourney.composeExpertCapabilitiesAndReferenceThem'), href: '/expert-package-templates' },
    { title: t('extensionTemplate.title'), description: t('setupJourney.addExtensionSettingsForYourWorkload'), href: '/extension-config-templates' },
  ];
  const renderTask = (task: GuideTask) => <button type="button" key={task.title} className={`setup-guide-task ${task.href.split('?')[0] === path ? 'is-current' : ''}`} onClick={() => go(task.href)}>
    <strong>{task.title}<span aria-hidden="true">→</span></strong><span>{task.description}</span>
  </button>;

  if (!admin) return null;
  return <section className={`setup-guide ${compact ? 'setup-guide--compact' : 'card'}`} aria-label={t('setupJourney.configurationGuide')}>
    <div className="setup-guide-heading"><div><h2>{t('setupJourney.configurationGuide')}</h2><p>{t('setupJourney.fromResourcePreparationToAReal')}</p></div><span className="tag">{current + 1} / 4</span></div>
    <nav className="setup-guide-stages" aria-label={t('setupJourney.setupStages')}>{stages.map((item, index) => <button type="button" key={item.title} className={current === index ? 'is-current' : ''} aria-current={current === index ? 'step' : undefined} onClick={() => open(index)}><span className="setup-guide-number">{String(index + 1).padStart(2, '0')}</span><strong>{item.title}</strong><small>{item.summary}</small></button>)}</nav>
    {current >= 2 && <div className="setup-guide-context">
      <label htmlFor={selectId}>{t('setupJourney.targetCluster')}</label>
      <select id={selectId} className="select" value={selected?.cluster_id || ''} disabled={clusters.loading || !!clusters.error} onChange={event => {
        const id = event.target.value;
        setClusterChoice({ route: routeCluster, id });
        selectCluster(id);
      }}>
        <option value="">{clusters.loading ? t('setupJourney.loadingClusters') : clusters.error ? t('setupJourney.couldNotLoadClusters') : t('setupJourney.chooseAnExistingCluster')}</option>
        {(clusters.data || []).map(row => <option key={row.cluster_id} value={row.cluster_id}>{row.cluster_name} · {row.cluster_id.slice(0, 8)}</option>)}
      </select>
      <button type="button" className="btn primary sm" disabled={!targetId} title={!targetId ? t('setupJourney.selectAClusterFirst') : undefined} onClick={() => go(to('cluster-config'))}>{t('setupJourney.openConfigurationWorkspace')} →</button>
      <button type="button" className="btn sm" onClick={() => { setClusterChoice(null); selectCluster(''); open(2); go('/configuration-wizard?from=cluster'); }}>{t('setupJourney.registerCluster')}</button>
    </div>}
    {current >= 2 && (clusters.error ? <p className="text-xs text-danger" role="alert">{clusters.error} <button type="button" className="btn ghost sm" onClick={() => void clusters.reload()}>{t('clusterWizard.common.retry')}</button></p> : requestedId && !clusters.loading && !selected && <p className="text-xs text-muted">{t('setupJourney.thePreviousClusterIsUnavailableChoose')}</p>)}
    {current < 2 && <>
      <div className="setup-guide-task-heading"><h3>{stages[current].title}</h3><span>{t('setupJourney.reuseExistingDefinitions')}</span></div>
      <div className={`setup-guide-tasks${current === 0 ? ' setup-guide-tasks--resources' : ''}`}>{tasks[current].map(renderTask)}</div>
    </>}
    {current === 2 && <div className="setup-guide-tasks">
      <button type="button" className="setup-guide-task" disabled={!targetId} onClick={() => go(to('access'))}><strong>{t('clusterWizard.create.flow.admission.title')}<span>→</span></strong><span>{t('setupJourney.chooseTheUsersAndOrganizationsAllowed')}</span></button>
      <button type="button" className="setup-guide-task" disabled={!targetId} onClick={() => go(to('agent-resources'))}><strong>{t('setupJourney.bindAnAgentTemplate')}<span>→</span></strong><span>{t('setupJourney.selectAnAgentTemplateAndGrant')}</span></button>
      <button type="button" className="setup-guide-task" disabled={!targetId} onClick={() => go(to('service-resources'))}><strong>{t('setupJourney.bindARuntimeTemplate')}<span>→</span></strong><span>{t('setupJourney.chooseARuntimeTemplateAndSet')}</span></button>
    </div>}
    {current === 3 && <div className="setup-guide-tasks"><button type="button" className="setup-guide-task" disabled={!targetId} onClick={() => go(to('status'))}><strong>{t('setupJourney.checkConnectionsAndVerifyAConversation')}<span>→</span></strong><span>{t('setupJourney.checkTheClusterConnectionsThenVerify')}</span></button></div>}
    {current === 0 && <div className="setup-guide-optional"><button type="button" className="btn sm setup-guide-optional__toggle" aria-expanded={showOptional} onClick={toggleOptional}>{showOptional ? '−' : '+'} {t('setupJourney.optionalCapabilityResources')}</button>{showOptional && <div className="setup-guide-tasks setup-guide-tasks--resources">{optional.map(renderTask)}</div>}</div>}
    <div className="setup-guide-footer"><span>{t('setupJourney.returnAfterSavingToContinueSwitching')}</span><div>{current > 0 && <button type="button" className="btn sm" onClick={() => open(current - 1)}>{t('setupJourney.previousStage')}</button>}{current < 3 && <button type="button" className="btn sm" onClick={() => open(current + 1)}>{t('setupJourney.nextStage')} →</button>}</div></div>
  </section>;
}
