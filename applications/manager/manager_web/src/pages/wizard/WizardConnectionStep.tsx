import { useEffect, useRef, useState, type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { ApiError, InstanceApi } from '../../services/api';
import type { InstanceDetail } from '../../types';
import { isValidHttpUrl } from '../../utils/url';
import { findUnsafeTextField } from '../../utils/safeText';
import { WizardStepHeading } from './WizardStepHeading';
import { clusterEntryState } from '../../utils/clusterEntry';
import { completeClusterEntry } from '../../services/clusterEntry';
import { allComponentsConnected } from '../../utils/overview';

const fields = ['jiuwenclaw_name', 'description', 'namespace', 'gateway_host', 'runtime_host'] as const;
const values = (instance: InstanceDetail) => Object.fromEntries(fields.map(key => [key, instance[key] || ''])) as Record<typeof fields[number], string>;

export function WizardConnectionStep({ instance, onSaved, onBusyChange }: { instance: InstanceDetail; onSaved: () => void; onBusyChange: (value: boolean) => void }) {
  const { i18n } = useTranslation();
  const tr = (cn: string, en: string) => i18n.language.startsWith('zh') ? cn : en;
  const [baseline, setBaseline] = useState(() => values(instance));
  const [draft, setDraft] = useState(baseline);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [savedLock, setSavedLock] = useState(false);
  const requestPending = useRef(false);
  const entry = clusterEntryState(instance);
  const locked = savedLock || entry.locked;
  const dirty = !locked && fields.some(key => baseline[key] !== draft[key]);
  useEffect(() => { onBusyChange(dirty || saving); }, [dirty, saving, onBusyChange]);
  const labels = [tr('集群名称', 'Cluster name'), tr('集群描述', 'Description'), tr('服务部署命名空间', 'Deployment namespace'), tr('Gateway 管理地址', 'Gateway management URL'), tr('Runtime 管理地址', 'Runtime management URL')];
  let description = tr('核对已登记的连接信息。', 'Review the registered connection settings.');
  if (entry.needsVerification) {
    description = locked
      ? tr('接入方式已锁定。请重新检查连接后继续。', 'The connection method is locked. Check connectivity again to continue.')
      : tr('核对已保存的连接信息，检查通过后接入方式将锁定。', 'Review the saved connection settings. This method locks once connectivity checks pass.');
  } else if (locked) {
    description = tr('接入方式已锁定，可继续配置集群准入。', 'The connection method is locked. Continue with cluster admission.');
  }
  async function save(event: FormEvent) {
    event.preventDefault();
    if (requestPending.current) return;
    if (entry.verified || savedLock) { onSaved(); return; }
    setError('');
    if (!draft.jiuwenclaw_name.trim() || !/^[a-z0-9]([-a-z0-9]*[a-z0-9])?$/.test(draft.namespace) || draft.namespace.length > 63) { setError(tr('请填写集群名称和有效的部署命名空间。', 'Enter a cluster name and valid deployment namespace.')); return; }
    const unsafe = findUnsafeTextField([{ label: labels[0], value: draft.jiuwenclaw_name }, { label: labels[1], value: draft.description }]);
    if (unsafe) { setError(tr('请移除不安全的文本：', 'Remove unsafe text: ') + unsafe); return; }
    for (const key of fields.slice(3)) {
      if (!isValidHttpUrl(draft[key])) { setError(tr('请填写有效的服务地址：', 'Enter a valid service URL: ') + labels[fields.indexOf(key)]); return; }
    }
    requestPending.current = true;
    setSaving(true);
    try {
      if (dirty) { const saved = await InstanceApi.update(instance.jiuwenclaw_id, draft); setBaseline(values(saved)); setDraft(values(saved)); }
      if (entry.needsVerification) {
        if (!allComponentsConnected(instance) || dirty) await InstanceApi.probeHealth();
        await completeClusterEntry(instance.jiuwenclaw_id, entry.method);
        setSavedLock(true);
      }
      onSaved();
    } catch (cause) { setError(cause instanceof ApiError ? cause.detail : String(cause)); }
    finally { requestPending.current = false; setSaving(false); }
  }
  return <>
    <WizardStepHeading step={tr('第 1 步 · 接入服务', 'Step 1 · Connect services')} title={entry.method === 'deploy' ? tr('部署新集群', 'Deploy a new cluster') : tr('连接已有服务', 'Connect existing services')} description={description} />
    <form className="card wizard-card" onSubmit={event => void save(event)}>
    <fieldset disabled={saving || locked} className="m-0 min-w-0 border-0 p-0"><div className="wizard-form-grid">{fields.map((key, index) => <label className={'label ' + (index > 2 ? 'wizard-form-wide' : '')} key={key}>{labels[index]}{index !== 1 && ' *'}<input className={'input ' + (index > 1 ? 'mono' : '')} maxLength={index === 0 ? 128 : index === 1 ? 4096 : index === 2 ? 63 : 512} required={index !== 1} value={draft[key]} onChange={event => setDraft(value => ({ ...value, [key]: event.target.value }))} />{index === 2 && !locked && <span className="wizard-field-help">{tr('例如 ./deploy.sh up -n team-a 中的 team-a。修改命名空间不会改写你已经确认过的服务地址。', 'For example, team-a in ./deploy.sh up -n team-a. Changing this field keeps the endpoints you have confirmed.')}</span>}</label>)}</div></fieldset>
    {error && <p role="alert" className="text-danger mt-4">{error}</p>}
    <div className="wizard-actions"><span className="text-sm text-muted">{locked ? tr('连接信息仅供查看。', 'Connection settings are read-only.') : tr('更新现有实例，不会重复创建。', 'Updates this instance without creating another.')}</span><button className="btn primary" disabled={saving}>{saving ? tr('保存中…', 'Saving…') : locked ? tr('继续配置集群准入 →', 'Continue with cluster admission →') : entry.needsVerification ? tr('保存并检查连接 →', 'Save and check connections →') : tr('保存并继续 →', 'Save and continue →')}</button></div>
    </form>
  </>;
}
