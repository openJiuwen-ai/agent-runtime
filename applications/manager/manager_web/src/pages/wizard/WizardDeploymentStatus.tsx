import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useHref } from 'react-router-dom';
import { StatusBadge } from '../../components/StatusBadge';
import { ApiError, DeploymentApi, InstanceApi } from '../../services/api';
import { completeClusterEntry } from '../../services/clusterEntry';
import type { DeploymentTaskDetail, InstanceDetail } from '../../types';
import { allComponentsConnected } from '../../utils/overview';
import { DeploymentStatusBadge } from '../deployment/deploymentStatus';
import { WizardStepHeading } from './WizardStepHeading';
import './WizardDeploymentStatus.css';

interface Props {
  deploymentId: string;
  onContinue: (instanceId: string) => void;
  onLeave: () => void;
}

const POLL_INTERVAL_MS = 3000;
const REGISTRATION_WAIT_MS = 60_000;
const HEALTH_WAIT_MS = 120_000;
const PHASE_ORDER = ['validate', 'render', 'preflight', 'apply'] as const;
const TERMINAL_STATUSES = new Set(['success', 'failed', 'cancelled', 'interrupted']);

function messageOf(cause: unknown) {
  if (cause instanceof ApiError) return cause.detail || cause.message;
  return cause instanceof Error ? cause.message : String(cause);
}

function isDeploymentComplete(detail: DeploymentTaskDetail | null) {
  return detail?.status.toLowerCase() === 'success' && (detail.action || detail.params?.action || 'up') !== 'down';
}

interface ProgressState {
  detail: DeploymentTaskDetail | null;
  instance: InstanceDetail | null;
  checking: boolean;
  taskError: string;
  healthError: string;
  waitingTooLong: 'registration' | 'health' | null;
}

const INITIAL_PROGRESS: ProgressState = {
  detail: null, instance: null, checking: true, taskError: '', healthError: '', waitingTooLong: null,
};

/** The task can finish before registration does. Advance only after reading both service statuses. */
export function WizardDeploymentStatus({ deploymentId, onContinue, onLeave }: Props) {
  const { t, i18n } = useTranslation();
  const tr = (cn: string, en: string) => i18n.language.startsWith('zh') ? cn : en;
  const taskHref = useHref(`/manager/deployments/${encodeURIComponent(deploymentId)}`);
  const [state, setState] = useState(INITIAL_PROGRESS);
  const [revision, setRevision] = useState(0);
  const [probing, setProbing] = useState(false);
  const [probeError, setProbeError] = useState('');
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState('');
  const saveInFlight = useRef(false);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let registrationStarted: number | null = null;
    let healthStarted: number | null = null;
    setState(previous => previous.detail?.deployment_id === deploymentId
      ? { ...previous, checking: true, taskError: '', healthError: '', waitingTooLong: null }
      : INITIAL_PROGRESS);

    async function tick() {
      let detail: DeploymentTaskDetail;
      try {
        detail = await DeploymentApi.get(deploymentId);
      } catch (cause) {
        if (!cancelled) {
          setState(previous => ({ ...previous, checking: false, taskError: messageOf(cause), instance: null, healthError: '' }));
          if (!(cause instanceof ApiError && [401, 403, 404].includes(cause.status))) {
            timer = setTimeout(() => void tick(), POLL_INTERVAL_MS);
          }
        }
        return;
      }
      if (cancelled) return;
      const status = detail.status.toLowerCase();
      const deployed = isDeploymentComplete(detail);
      let instance: InstanceDetail | null = null;
      let healthError = '';
      let waitingTooLong: ProgressState['waitingTooLong'] = null;
      let poll = !TERMINAL_STATUSES.has(status);

      if (deployed && !detail.instance_jid && !detail.progress?.auto_register) {
        registrationStarted ??= Date.now();
        waitingTooLong = Date.now() - registrationStarted >= REGISTRATION_WAIT_MS ? 'registration' : null;
        poll = !waitingTooLong;
      }
      if (deployed && detail.instance_jid) {
        try {
          instance = await InstanceApi.get(detail.instance_jid);
        } catch (cause) {
          healthError = messageOf(cause);
        }
        if (cancelled) return;
        const connected = instance && allComponentsConnected(instance);
        if (connected) healthStarted = null;
        else healthStarted ??= Date.now();
        waitingTooLong = healthStarted !== null && Date.now() - healthStarted >= HEALTH_WAIT_MS ? 'health' : null;
        poll = !waitingTooLong;
      }
      setState({ detail, instance, checking: false, taskError: '', healthError, waitingTooLong });
      if (poll) timer = setTimeout(() => void tick(), POLL_INTERVAL_MS);
    }
    void tick();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [deploymentId, revision]);

  async function probe() {
    if (probing) return;
    setProbing(true);
    setProbeError('');
    try {
      await InstanceApi.probeHealth();
      if (mounted.current) refresh();
    } catch (cause) {
      if (mounted.current) setProbeError(messageOf(cause));
    } finally {
      if (mounted.current) setProbing(false);
    }
  }

  function refresh() {
    setProbeError('');
    setState(previous => ({ ...previous, checking: true }));
    setRevision(value => value + 1);
  }

  const { detail, instance, taskError, healthError, waitingTooLong } = state;
  const status = detail?.status.toLowerCase() || 'pending';
  const deployed = isDeploymentComplete(detail);
  const ready = Boolean(deployed && detail?.instance_jid && instance?.jiuwenclaw_id === detail.instance_jid
    && allComponentsConnected(instance) && !taskError && !healthError && !probeError && !probing && !state.checking);
  const components = Object.entries(detail?.progress?.components || {}).sort((a, b) => a[1].index - b[1].index);
  const failed = ['failed', 'cancelled', 'interrupted'].includes(status);

  async function continueToAdmission() {
    const instanceId = detail?.instance_jid;
    if (!ready || !instanceId || saveInFlight.current) return;
    saveInFlight.current = true;
    setSaving(true);
    setSaveError('');
    try {
      await completeClusterEntry(instanceId, 'deploy');
    } catch (cause) {
      if (mounted.current) {
        setSaveError(messageOf(cause));
        refresh();
      }
      return;
    } finally {
      saveInFlight.current = false;
      if (mounted.current) setSaving(false);
    }
    if (mounted.current) onContinue(instanceId);
  }

  let summary = tr('部署任务已提交，正在等待执行。', 'The deployment task was submitted and is waiting to run.');
  if (status === 'running') summary = tr('正在部署服务，进度会在当前页面自动更新。', 'Services are being deployed. Progress updates automatically on this page.');
  if (failed) summary = tr('部署未完成，请查看错误与任务日志。离开页面后可从部署管理重新打开此任务。', 'Deployment did not finish. Review the error and task logs. You can reopen this task from Deployment management.');
  if (status === 'success' && !deployed) summary = tr('该任务已完成卸载，请创建部署任务后继续集群配置。', 'This task finished removing services. Create a deployment task to continue cluster setup.');
  if (deployed) {
    summary = ready
      ? tr('部署已完成，Gateway 和 Runtime 均已连通，可以继续配置集群准入。', 'Deployment finished and Gateway and Runtime are connected. Continue with cluster admission.')
      : detail?.instance_jid
        ? tr('集群已登记，正在等待 Gateway 和 Runtime 连通。', 'The cluster is registered. Waiting for Gateway and Runtime connectivity.')
        : tr('部署已完成，正在等待集群自动登记。', 'Deployment finished. Waiting for automatic cluster registration.');
    if (detail?.progress?.auto_register && !detail.instance_jid) summary = tr('部署已完成，但集群未能自动登记。请查看任务提示。', 'Deployment finished, but the cluster could not be registered automatically. Review the task message.');
  }

  return <>
    <WizardStepHeading
      step={tr('第 1 步 · 部署新集群', 'Step 1 · Deploy new cluster')}
      title={t('deployments.progress.title')}
      actions={<a className="btn sm" href={taskHref} target="_blank" rel="noopener noreferrer">{tr('查看任务与日志', 'View task and logs')} ↗</a>}
    />
    <section className="card wizard-card wizard-deployment-status">
      <div className="wizard-deployment-status__summary">
        <div>
          <h3>{detail?.jiuwenclaw_name || tr('新集群部署任务', 'New cluster deployment')}</h3>
          <p className="mono">{detail?.namespace ? `${detail.namespace} · ` : ''}{deploymentId}</p>
        </div>
        {detail && <DeploymentStatusBadge status={status} spinning={status === 'running'} />}
      </div>
      {!taskError && <p className="wizard-deployment-status__message" role="status">{state.checking ? tr('正在读取部署状态…', 'Loading deployment status…') : summary}</p>}
      {taskError && <p className="text-sm text-danger" role="alert">{tr('读取部署状态失败：', 'Could not load deployment status: ')}{taskError}</p>}
      {detail && <ol className="wizard-deployment-status__phases" aria-label={t('deployments.progress.title')}>
        {PHASE_ORDER.map(phase => {
          const phaseState = detail.progress?.phases?.[phase] || '';
          return <li key={phase} className={`wizard-deployment-status__phase ${phaseState ? `is-${phaseState}` : ''}`}>
            <span aria-hidden>{phaseState === 'ok' ? '✓' : phaseState === 'fail' ? '!' : phaseState === 'start' ? '…' : '○'}</span>
            <strong>{t(`deployments.phase.${phase}`)}</strong>
            <small>{phaseState === 'ok' ? tr('已完成', 'Done') : phaseState === 'fail' ? tr('失败', 'Failed') : phaseState === 'start' ? tr('进行中', 'In progress') : tr('等待中', 'Waiting')}</small>
          </li>;
        })}
      </ol>}
      {components.length > 0 && <div className="wizard-deployment-status__components">
        <h4>{t('deployments.progress.components')}</h4>
        {components.map(([name, item]) => <div key={name}>
          <span className={item.state === 'ok' ? 'text-ok' : item.state === 'fail' ? 'text-danger' : 'text-muted'} aria-hidden>
            {item.state === 'ok' ? '✓' : item.state === 'fail' ? '!' : '…'}
          </span>
          <strong>{name}</strong>
          {item.total > 0 && <span className="mono text-muted">{item.index}/{item.total}</span>}
          {item.message && <p className={item.state === 'fail' ? 'text-danger' : 'text-muted'}>{item.message}</p>}
        </div>)}
      </div>}
      {detail?.error_summary && <p role="alert" className="text-sm text-danger whitespace-pre-wrap break-words mt-4">{detail.error_summary}</p>}
      {detail?.progress?.auto_register && <p className="text-sm text-muted mt-4 break-words">{detail.progress.auto_register}</p>}
      {deployed && detail?.instance_jid && <div className="wizard-deployment-status__health">
        <div className="wizard-deployment-status__health-title">
          <h4>{tr('组件连接检查', 'Component connectivity')}</h4>
          <button type="button" className="btn sm" disabled={probing || state.checking || saving} onClick={() => void probe()}>
            {probing ? tr('检查中…', 'Checking…') : tr('重新检查连接', 'Check connections again')}
          </button>
        </div>
        <div className="wizard-deployment-status__health-items">
          <span>Gateway<StatusBadge status={instance?.gateway_status || 'pending'} /></span>
          <span>Runtime<StatusBadge status={instance?.runtime_status || 'pending'} /></span>
        </div>
        {healthError && <p role="alert" className="text-danger">{tr('读取组件状态失败：', 'Could not load component status: ')}{healthError}</p>}
        {probeError && <p role="alert" className="text-danger">{tr('连接检查失败：', 'Connectivity check failed: ')}{probeError}</p>}
      </div>}
      {waitingTooLong && <p role="status" className="wizard-deployment-status__notice">
        {waitingTooLong === 'registration'
          ? tr('尚未确认集群登记，请刷新状态或查看任务日志。', 'Cluster registration is not confirmed yet. Refresh the status or review the task logs.')
          : tr('组件尚未全部连通，请查看任务日志并检查连接。', 'The components are not all connected yet. Review the task logs and check connectivity.')}
      </p>}
      {saveError && <p className="mt-4 text-sm text-danger break-words" role="alert">{tr('保存连接确认失败：', 'Could not confirm the connection: ')}{saveError}</p>}
      <div className="wizard-actions">
        <div className="flex flex-wrap gap-2">
          <button type="button" className="btn" disabled={saving} onClick={onLeave}>{tr('暂时离开', 'Leave for now')}</button>
          <button type="button" className="btn" disabled={state.checking || probing || saving} onClick={refresh}>{t('common.refresh')}</button>
        </div>
        <button type="button" className="btn primary" disabled={!ready || saving} onClick={() => void continueToAdmission()}>
          {saving ? tr('正在保存连接确认…', 'Saving connection confirmation…') : `${tr('继续配置集群准入', 'Continue with cluster admission')} →`}
        </button>
      </div>
    </section>
  </>;
}
