import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { useAuth } from '../auth/AuthContext';
import { useAsync } from '../hooks/useAsync';
import { useNavigationGuard, useRouter } from '../router';
import { AgentTemplateApi, ApiError, InstanceApi, ServiceConfigTemplateApi } from '../services/api';
import { toast } from '../stores/uiStore';
import { bumpGuideRevision } from '../stores/guideStore';
import { templateReturnPath } from '../utils/agentFlowContext';
import { guidedClusterStage, guidedClusterWizardPath, legacyClusterWizardPath } from '../utils/clusterWizard';
import { GuidedClusterSetup } from './wizard/GuidedClusterSetup';
import { WizardStepHeading } from './wizard/WizardStepHeading';
import { DeploymentTaskForm } from './deployment/DeploymentTaskForm';
import { WizardDeploymentStatus } from './wizard/WizardDeploymentStatus';
import { clusterDeploymentWizardPath, type ClusterEntryMethod } from '../utils/clusterEntry';
import { completeClusterEntry } from '../services/clusterEntry';
import { allComponentsConnected } from '../utils/overview';
import {
  clearClusterCreationDraft, clusterCreationDraftKey, clusterCreationHosts,
  emptyClusterCreationDraft, readClusterCreationDraft, saveClusterCreationDraft,
  resolveClusterCreationHosts, updateClusterCreationNamespace, updateClusterCreationEndpoint,
  type ClusterCreationDraft,
} from '../utils/clusterCreationDraft';
import { isValidHttpUrl } from '../utils/url';
import { findUnsafeTextField } from '../utils/safeText';
import './ConfigurationWizardPage.css';

/** A saved instance ID in the URL makes the guided flow resumable without recreating it. */
export function ConfigurationWizardPage() {
  const { navigate, params } = useRouter();
  const { user } = useAuth();
  const { i18n } = useTranslation();
  const deploymentId = params.get('deployment');
  const legacyTarget = deploymentId ? null : legacyClusterWizardPath(params);
  const template = params.get('template') || params.get('templateId') || '';
  const returnTo = params.has('returnTo') ? templateReturnPath(params.get('returnTo')) : '';
  const draftKey = clusterCreationDraftKey(user?.user_id || '', template, returnTo);

  useEffect(() => {
    if (legacyTarget) navigate(legacyTarget, { replace: true });
  }, [legacyTarget, navigate]);

  if (legacyTarget) return <div className="card">{i18n.language.startsWith('zh') ? '正在恢复这个集群的配置…' : 'Restoring this cluster configuration…'}</div>;
  const instanceId = params.get('instance');
  const stage = guidedClusterStage(params.get('stage'));
  if (!deploymentId && instanceId && stage) return <GuidedClusterSetup key={instanceId} instanceId={instanceId} stage={stage} />;
  return <ClusterCreationForm key={draftKey} draftKey={draftKey} template={template} returnTo={returnTo} />;
}

function ClusterCreationForm({ draftKey, template, returnTo }: { draftKey: string; template: string; returnTo: string }) {
  const { t, i18n } = useTranslation();
  const { user } = useAuth();
  const { navigate, params } = useRouter();
  const zh = i18n.language.startsWith('zh');
  const tr = (cn: string, en: string) => zh ? cn : en;
  const [draft, setDraft] = useState<ClusterCreationDraft>(() => {
    try { return readClusterCreationDraft(sessionStorage, draftKey); }
    catch { return { ...emptyClusterCreationDraft }; }
  });
  const [saving, setSaving] = useState(false);
  const saveInProgress = useRef(false);
  const updateSaving = (busy: boolean) => { saveInProgress.current = busy; setSaving(busy); };
  const [method, setMethod] = useState<ClusterEntryMethod | null>(null);
  const deploymentId = params.get('deployment') || '';
  const [error, setError] = useState('');
  const requestInFlight = useRef(false);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useNavigationGuard(() => !saveInProgress.current);
  useEffect(() => {
    const preventLoss = (event: BeforeUnloadEvent) => {
      if (saveInProgress.current) event.preventDefault();
    };
    window.addEventListener('beforeunload', preventLoss);
    return () => window.removeEventListener('beforeunload', preventLoss);
  }, []);
  const templateState = useAsync(() => template ? AgentTemplateApi.get(template) : Promise.resolve(null), [template]);
  const deploymentDefaults = useAsync(() => ServiceConfigTemplateApi.deploymentDefaults(), []);
  const deployedNamespace = deploymentDefaults.data?.namespaces?.length === 1 ? deploymentDefaults.data.namespaces[0] : '';
  const hosts = useMemo(() => resolveClusterCreationHosts(draft), [draft]);
  const update = (patch: Partial<ClusterCreationDraft>) => { setError(''); setDraft(value => ({ ...value, ...patch })); };
  const updateEndpoint = (key: keyof typeof hosts, value: string) => {
    setError('');
    setDraft(draft => updateClusterCreationEndpoint(draft, key, value));
  };
  const updateNamespace = (namespace: string) => {
    setError('');
    setDraft(value => updateClusterCreationNamespace(value, namespace));
  };

  useEffect(() => {
    try { saveClusterCreationDraft(sessionStorage, draftKey, draft); } catch { /* Storage availability does not affect Manager CRUD. */ }
  }, [draft, draftKey]);

  const endpointFields = [
    { key: 'gateway' as const, label: tr('Gateway 管理地址', 'Gateway management URL'), required: true },
    { key: 'runtime' as const, label: tr('Runtime 管理地址', 'Runtime management URL'), required: true },
  ];
  const flow = [
    [tr('接入服务', 'Connect services'), tr('连接已有服务或部署新集群', 'Connect existing services or deploy a new cluster')],
    [tr('集群准入', 'Cluster admission'), tr('允许哪些用户或组织进入', 'Choose who can enter')],
    [tr('运行资源', 'Runtime resources'), tr('绑定运行时模板并设置适用范围', 'Bind a runtime template and set its scope')],
    [tr('Agent 绑定', 'Agent bindings'), tr('选择模板并设置使用范围', 'Select templates and their access scope')],
    [tr('检查并验证', 'Check and verify'), tr('检查组件连接和实际对话', 'Check connectivity and an actual conversation')],
  ];
  const templateUnavailable = !!template && (templateState.loading || !!templateState.error || !templateState.data?.enabled);

  const create = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (requestInFlight.current || templateUnavailable) return;
    if (!draft.name.trim()) { setError(tr('请填写集群名称。', 'Enter a cluster name.')); return; }
    const clusterId = draft.jiuwenclawId.trim();
    if (clusterId && !/^[A-Za-z0-9](?:[A-Za-z0-9_-]{0,62}[A-Za-z0-9])?$/.test(clusterId)) {
      setError(tr('集群 ID 须为 1–64 位字母、数字、下划线或连字符，且不能以符号开头或结尾。', 'Cluster ID must be 1–64 letters, digits, underscores or hyphens, and cannot start or end with a symbol.'));
      return;
    }
    const namespace = draft.namespace.trim();
    if (!namespace) { setError(tr('请填写已有服务实际部署的命名空间，可从部署命令的 -n 参数确认。', 'Enter the namespace used to deploy the existing services. Check the -n argument in the deployment command.')); return; }
    if (namespace.length > 63 || !/^[a-z0-9]([-a-z0-9]*[a-z0-9])?$/.test(namespace)) {
      setError(tr('命名空间只能包含小写字母、数字和连字符，长度不超过 63 个字符，不能以连字符开头或结尾。', 'Use up to 63 lowercase letters, digits and hyphens. The namespace cannot begin or end with a hyphen.'));
      return;
    }
    for (const field of endpointFields) {
      const value = hosts[field.key].trim();
      if (field.required && !value) { setError(t('instanceForm.fieldRequired', { field: field.label })); return; }
      if (value && !isValidHttpUrl(value)) { setError(t('instanceForm.hostInvalid', { field: field.label })); return; }
    }
    const unsafe = findUnsafeTextField([{ label: t('instanceForm.name'), value: draft.name }, { label: t('instanceForm.description'), value: draft.description }]);
    if (unsafe) { setError(t('instanceForm.unsafeText', { field: unsafe })); return; }
    requestInFlight.current = true;
    updateSaving(true);
    setError('');
    try {
      const created = await InstanceApi.create({
        ...(clusterId ? { jiuwenclaw_id: clusterId } : {}),
        jiuwenclaw_name: draft.name.trim(), description: draft.description.trim() || undefined,
        namespace, space_id: 'default', created_by: user?.user_id || 'manager',
        gateway_host: hosts.gateway.trim(), runtime_host: hosts.runtime.trim(),
        data: { manager_setup: { method: 'connect' } },
      });
      try { clearClusterCreationDraft(sessionStorage, draftKey); } catch { /* Creation has already succeeded. */ }
      bumpGuideRevision();
      toast('success', tr('集群已创建。', 'Cluster created.'));
      const context = new URLSearchParams();
      if (template) context.set('template', template);
      if (returnTo) context.set('returnTo', returnTo);
      let next: 1 | 2 = 1;
      if (allComponentsConnected(created)) {
        try { await completeClusterEntry(created.jiuwenclaw_id, 'connect'); next = 2; }
        catch { /* Resume the saved instance rather than repeating creation if marking fails. */ }
      }
      if (mounted.current) {
        updateSaving(false);
        navigate(guidedClusterWizardPath(created.jiuwenclaw_id, next, context), { replace: true });
      }
    } catch (cause) {
      setError(tr('新建集群失败：', 'Could not create cluster: ') + (cause instanceof ApiError ? cause.detail : (cause as Error).message));
    } finally {
      requestInFlight.current = false;
      updateSaving(false);
    }
  };

  const changeMethodAction = (
    <button type="button" className="btn sm" disabled={saving} onClick={() => setMethod(null)}>
      {tr('更换接入方式', 'Change connection method')}
    </button>
  );

  return <div className="wizard-workspace">
    <div className="page-header page-hero wizard-header">
      <div>
        <div className="cluster-workspace-header__identity">
          <button
            type="button"
            className="btn ghost sm shrink-0"
            disabled={saving}
            onClick={() => navigate('/instances')}
            aria-label={tr('返回集群管理', 'Return to clusters')}
            title={tr('返回集群管理', 'Return to clusters')}
          >
            ←
          </button>
          <h1 className="page-title min-w-0">{tr('新建集群', 'Create cluster')}</h1>
        </div>
        <p className="page-subtitle pl-3">{tr('连接已有服务或部署新集群，接入后继续配置准入与资源。', 'Connect existing services or deploy a new cluster, then configure admission and resources.')}</p>
      </div>
      <div className="cluster-create-header-actions">
        <span className="tag">{tr('第 1 步 · 接入服务', 'Step 1 · Connect services')}</span>
      </div>
    </div>
    {template && <section className="card mb-4 flex flex-wrap items-center justify-between gap-3">
      <div><strong>{tr('待绑定 Agent 模板', 'Agent template to bind')} · {templateState.data?.template_name || template}</strong><p className="mt-1 text-sm text-muted">{templateState.error || (templateState.loading ? tr('正在读取模板…', 'Loading template…') : !templateState.data?.enabled ? tr('模板已停用，请先在模板管理中启用。', 'Enable this template in Agent template management first.') : tr('此模板会保留到 Agent 绑定步骤，创建后仍按准入、运行资源、Agent 绑定的顺序继续。', 'The template will remain selected for the Agent binding step. Continue through admission and runtime resources first.'))}</p></div>
      <div className="flex gap-2"><button type="button" className="btn sm" disabled={saving} onClick={() => navigate(returnTo || '/agent-templates')}>{tr('返回模板管理', 'Return to templates')}</button>{templateState.error && <button type="button" className="btn sm" onClick={() => void templateState.reload()}>{tr('重试', 'Retry')}</button>}</div>
    </section>}
    <div className="wizard-layout">
      <aside className="card wizard-steps">
        <h2 className="text-sm font-semibold">{tr('集群配置流程', 'Cluster setup flow')}</h2>
        <ol className="mt-3 flex flex-col gap-1" aria-label={tr('集群配置流程', 'Cluster setup flow')}>
          {flow.map(([title, description], index) => <li key={title} className={'wizard-step ' + (index === 0 ? 'current' : '')} aria-current={index === 0 ? 'step' : undefined}><span className="wizard-step__num">{index + 1}</span><span><strong>{title}</strong><small>{description}</small></span></li>)}
        </ol>
        <p className="mt-4 text-xs leading-5 text-muted">{tr('创建成功后，每一步都在当前集群内完成。已保存的配置可随时从集群管理重新进入。', 'After creation, every step stays within the cluster. Saved settings can always be reopened from Clusters.')}</p>
      </aside>
      <main className="wizard-main">
        {!deploymentId && !method && <>
          <WizardStepHeading step={tr('第 1 步 · 接入服务', 'Step 1 · Connect services')} title={tr('选择接入方式', 'Choose a connection method')} />
          <section className="card cluster-entry-methods" aria-label={tr('接入方式', 'Connection methods')}>
            <button type="button" className="cluster-entry-method" onClick={() => setMethod('connect')}><span className="cluster-entry-method__icon" aria-hidden="true">↗</span><span><strong>{tr('连接已有服务', 'Connect existing services')}</strong><small>{tr('服务已启动，填写实际部署信息后接入管理。', 'Services are running. Connect them using their deployment details.')}</small></span><span aria-hidden="true">→</span></button>
            <button type="button" className="cluster-entry-method" onClick={() => setMethod('deploy')}><span className="cluster-entry-method__icon" aria-hidden="true">＋</span><span><strong>{tr('部署新集群', 'Deploy a new cluster')}</strong><small>{tr('还没有服务？发起部署，连接正常后继续配置。', 'Start a deployment and continue setup when services are connected.')}</small></span><span aria-hidden="true">→</span></button>
          </section>
        </>}
        {deploymentId ? <WizardDeploymentStatus key={deploymentId} deploymentId={deploymentId} onLeave={() => navigate('/instances')} onContinue={id => navigate(guidedClusterWizardPath(id, 2, params), { replace: true })} /> : <>
        {method === 'deploy' && <>
          <WizardStepHeading step={tr('第 1 步 · 接入服务', 'Step 1 · Connect services')} title={tr('部署新集群', 'Deploy a new cluster')} description={tr('发起部署后接入方式将锁定，任务进度会显示在当前页面。', 'Submitting a task locks this method. Track deployment progress on this page.')} actions={changeMethodAction} />
          <DeploymentTaskForm setup onBusyChange={updateSaving} onLeave={() => navigate('/instances')} onCreated={id => {
            navigate(clusterDeploymentWizardPath(id, params), { replace: true });
          }} />
        </>}
        <div hidden={method !== 'connect'}>
        <WizardStepHeading step={tr('第 1 步 · 接入服务', 'Step 1 · Connect services')} title={tr('连接已有服务', 'Connect existing services')} description={tr('填写已启动服务的部署信息，保存并连接成功后，接入方式将锁定。', 'Enter the deployment details. This method locks once saved and connected.')} actions={changeMethodAction} />
        <form className="card wizard-card" onSubmit={event => void create(event)}>
          <fieldset disabled={saving} className="m-0 min-w-0 border-0 p-0">
            <div className="wizard-form-grid">
              <label className="label" htmlFor="cluster-create-name">{tr('集群名称', 'Cluster name')} <span className="text-danger">*</span><input id="cluster-create-name" className="input" required maxLength={128} value={draft.name} onChange={event => update({ name: event.target.value })} placeholder={tr('例如：测试集群', 'e.g. Test cluster')} /><span className="wizard-field-help">{tr('用于在 Manager 中识别这套服务，可自行命名。', 'A display name to identify these services in Manager.')}</span></label>
              <label className="label" htmlFor="cluster-create-id">{tr('集群 ID', 'Cluster ID')} <span className="text-muted">{tr('（可选）', '(optional)')}</span><input id="cluster-create-id" className="input mono" maxLength={64} value={draft.jiuwenclawId} onChange={event => update({ jiuwenclawId: event.target.value })} placeholder={tr('留空则生成 UUID', 'Leave blank to generate a UUID')} autoCapitalize="none" autoCorrect="off" spellCheck={false} /><span className="wizard-field-help">{tr('填写后使用该 ID；留空则由管理面生成 UUID。创建后不能修改。', 'Use this ID when set. Leave it blank and Manager generates a UUID. It cannot be changed after creation.')}</span></label>
              <label className="label" htmlFor="cluster-create-description">{tr('集群描述', 'Description')} <span className="text-muted">{tr('（可选）', '(optional)')}</span><input id="cluster-create-description" className="input" maxLength={4096} value={draft.description} onChange={event => update({ description: event.target.value })} placeholder={tr('例如：团队测试环境', 'e.g. Team test environment')} /></label>
            </div>
            <div className="wizard-section-heading"><strong>{tr('连接配置', 'Connection settings')}</strong><span>{tr('与已有服务的部署信息保持一致', 'Match your existing deployment')}</span></div>
            <div className="wizard-namespace">
              <label className="label" htmlFor="cluster-create-namespace">{tr('服务部署命名空间', 'Deployment namespace')} <span className="text-danger">*</span>
                <input id="cluster-create-namespace" className="input mono" required maxLength={63} value={draft.namespace} onChange={event => updateNamespace(event.target.value)} placeholder={tr('填写部署时使用的 namespace', 'Namespace used when deploying')} aria-describedby="cluster-namespace-help" autoCapitalize="none" autoCorrect="off" spellCheck={false} />
              </label>
              <p id="cluster-namespace-help" className="wizard-field-help">{tr('填写服务启动时实际使用的命名空间，即部署命令中 -n 后的值。只有部署在 default 时才填写 default。', 'Use the actual namespace from the -n argument of your deployment command. Enter default only if your services run there.')}</p>
              {deployedNamespace && <div className="wizard-namespace-suggestion"><span>{tr('当前 Manager 的部署配置使用', 'This Manager deployment uses')} <code>{deployedNamespace}</code>{tr('，连接这套服务时可直接填入。', '. Use it when connecting these services.')}</span><button type="button" className="btn sm" onClick={() => updateNamespace(deployedNamespace)}>{tr('填入', 'Use')} {deployedNamespace}</button></div>}
              <details className="wizard-namespace-help"><summary>{tr('在哪里查看命名空间？', 'Where can I find the namespace?')}</summary><p>{tr('例如，使用以下命令启动服务时，这里应填写 team-a：', 'For example, services started with this command use team-a:')}</p><code>./deploy.sh up -n team-a</code><p>{tr('也可在服务器执行 kubectl get svc -A，查看 jiuwenswarm-gateway、jiuwenswarm-agent-runtime 等服务所在行的 NAMESPACE 列。', 'You can also run kubectl get svc -A on the server and check the NAMESPACE column for jiuwenswarm-gateway and jiuwenswarm-agent-runtime.')}</p></details>
            </div>
            <div className="wizard-endpoints-heading"><div><h3>{tr('服务地址', 'Service endpoints')}</h3><p className="wizard-field-help">{tr('按上方命名空间预填 Kubernetes 内部地址，可直接修改。跨集群或使用自定义服务名时，请填写 Manager 服务端可访问的地址。', 'Kubernetes URLs are filled from the namespace above and can be edited directly. For another cluster or custom service names, use URLs reachable from the Manager server.')}</p></div><button type="button" className="btn ghost sm" disabled={!draft.namespace.trim()} onClick={() => update({ ...clusterCreationHosts(draft.namespace), hostMode: 'manual' })}>{tr('重置为标准地址', 'Reset standard URLs')}</button></div>
            <div className="wizard-endpoint-fields">
              {endpointFields.map(field => <label className="label wizard-endpoint-field" key={field.key} htmlFor={'cluster-create-' + field.key}><span>{field.label} <span className="text-danger">*</span></span><input id={'cluster-create-' + field.key} className="input mono" required value={hosts[field.key]} maxLength={512} onChange={event => updateEndpoint(field.key, event.target.value)} placeholder="http://host:port" autoCapitalize="none" spellCheck={false} /></label>)}
            </div>
          </fieldset>
          {error && <p className="mt-4 text-sm text-danger break-words" role="alert">{error}</p>}
          <div className="wizard-actions"><button type="button" className="btn" disabled={saving} onClick={() => navigate('/instances')}>{tr('暂时离开', 'Leave for now')}</button><button type="submit" className="btn primary" disabled={saving || templateUnavailable}>{saving ? tr('保存并检查中…', 'Saving and checking…') : tr('保存并检查连接', 'Save and check connections')} →</button></div>
        </form>
        </div>
        </>}
      </main>
    </div>
  </div>;
}
