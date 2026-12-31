import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ConfirmDialog } from '../../components/ConfirmDialog';
import { Modal, ModalCancelButton } from '../../components/Modal';
import { useAsync } from '../../hooks/useAsync';
import { ApiError, memoryService, type MemoryChange, type MemoryPreview, type MemorySchema, type MemorySpec, type MemoryState } from '../../services/api';
import { toast } from '../../stores/uiStore';
import { useClusterVersionView } from '../../components/clusterVersionViewContext';
import type { ClusterVersionSnapshot } from '../../types/clusterVersion';
import { ClusterContentHeading } from './ClusterContentHeading';
import { MemoryEditor, profileFor } from './MemoryEditor';
import { nativeConfig, serialize, type Format } from './memoryNative';

type Pod = MemoryState['pods'][number];
type Preview = { change: MemoryChange; result: MemoryPreview };
const states: Record<string, [string, string]> = {
  applying: ['下发中', 'Applying'], partial_failed: ['部分失败', 'Partially failed'], succeeded: ['已生效', 'Applied'],
  superseded: ['已被取代', 'Superseded'], synced: ['已生效', 'Applied'], pending: ['待同步', 'Pending'],
  error: ['异常', 'Errors'], restart_required: ['待重启', 'Restart required'],
  unreachable: ['无法连接', 'Unreachable'], apply_failed: ['应用失败', 'Apply failed'],
  hot: ['热生效', 'Hot'], unchanged: ['保持不变', 'Unchanged'],
};
const revision = (value?: number) => value ? 'R' + value : '—';
const statusTone = { synced: 'ok', restart_required: 'warn', pending: 'info', error: 'danger' };

function podState(p: Pod, rev: number) {
  if (['apply_failed', 'unreachable'].includes(p.apply_state)) return 'error';
  if (rev && p.accepted_release_revision === rev) {
    if (p.apply_state === 'restart_required') return 'restart_required';
    if (p.apply_state === 'synced' && p.applied_release_revision === rev) return 'synced';
  }
  return 'pending';
}

function PreviewContent({ preview, zh, fields }: { preview: Preview; zh: boolean; fields: MemorySchema['properties'] }) {
  const { result, change } = preview;
  const { counts } = result;
  const { t: translate } = useTranslation();
  const modeLabel = (mode: string) => mode === 'restart_unknown'
    ? translate('memoryService.restartUnknown') : states[mode][zh ? 0 : 1];
  const t = (cn: string, en: string) => zh ? cn : en;
  const actions = {
    added: t('新增', 'Added'), modified: t('修改', 'Changed'), deleted: t('删除', 'Removed'), reset: t('恢复默认', 'Reset to default'),
  };
  const value = (v: MemorySpec[string] | null) => v == null ? '—' : typeof v === 'string' ? v : JSON.stringify(v);
  const masked = result.pods.filter(p => p.apply === 'unchanged' && p.masked_fields.length).length;
  return <div className="flex flex-col gap-3 text-sm">
    <strong>{t('影响', 'Affected')} {result.pods.length - counts.unchanged} / {result.pods.length} Pod · {
      Object.entries(counts).map(([mode, count]) => modeLabel(mode) + ' ' + count).join(' · ')}</strong>
    {masked > 0 && <p>{t(`其中 ${masked} 个 Pod 因已有覆盖保持不变。`,
      `${masked} Pods keep their existing overrides and stay unchanged.`)}</p>}
    {change.method === 'POST' && <p role="alert">{t('将替换集群默认及全部 Pod 覆盖。引用的模板按当前内容解析，模板本身不会回退。',
      'This replaces all configuration layers using current template values. Templates will stay unchanged.')}</p>}
    {change.method === 'DELETE' && <p>{t('撤销全部覆盖，恢复继承集群默认值。', 'Remove all overrides and inherit cluster defaults.')}</p>}
    {result.pods.map(p => <div key={p.pod_name} className="flex flex-wrap gap-2">
      <span className="mono">{p.pod_name}</span><span className="tag">{modeLabel(p.apply)}</span>
      <span className="text-muted">{p.fields.join(', ')}</span>
      {!!p.restart_required_fields.length && <span>{t('待重启字段', 'Restart fields')} · {p.restart_required_fields.join(', ')}</span>}
      {!!p.masked_fields.length && <span className="text-muted">
        {t('沿用 Pod 覆盖', 'Pod override retained')} · {p.masked_fields.join(', ')}</span>}
    </div>)}
    <h4 className="font-semibold">{t('配置声明 · 变更前 / 变更后', 'Declarations · before / after')}</h4>
    {result.diff.map(row => <div key={row.target_type + row.target_key}>
      <div>{row.target_type === 'cluster' ? t('集群默认配置', 'Cluster defaults') : row.target_key}</div>
      {row.changes.map(c => <div key={c.field} className="break-words">
        {fields[c.field]?.label[zh ? 'zh' : 'en'] ?? c.field} · {value(c.before)} → {value(c.after)}
        {zh ? '（' + actions[c.action] + '）' : ' (' + actions[c.action] + ')'}
      </div>)}
    </div>)}
    {!result.diff.length && <p>{t('声明没有变化', 'No declaration changes')}</p>}
    {result.templates.length > 0 && <h4 className="font-semibold">{t('当前模板解析结果', 'Current template values')}</h4>}
    {result.templates.map(m => <p key={m.field + m.template_id} className="break-all">
      {m.template_name} ({m.template_id}) · {m.provider} / {m.model} {m.dimension} · {m.endpoint}
      {!m.enabled && t('（已禁用）', ' (disabled)')}</p>)}
  </div>;
}

function MemoryServiceHistoryView({ snapshot }: { snapshot: ClusterVersionSnapshot }) {
  const { i18n } = useTranslation();
  const zh = i18n.language.startsWith('zh');
  const t = (cn: string, en: string) => zh ? cn : en;
  const [format, setFormat] = useState<Format>('YAML');
  const profiles = snapshot.other_settings?.memory_service;
  const missing = !Array.isArray(profiles);
  const rows = (Array.isArray(profiles) ? profiles : []) as MemoryState['profiles'];
  return <div className="flex min-w-0 flex-col gap-4">
    <div className="page-header cluster-resource-list__header w-full min-w-0 flex-wrap gap-3">
      <ClusterContentHeading section="memory" />
    </div>
    <section className="card min-w-0 flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold">{t('该版本冻结的记忆配置声明', 'Memory declarations frozen in this version')}</h3>
        <select className="select !w-auto" value={format} onChange={e => setFormat(e.target.value as Format)}>
          <option>YAML</option><option>JSON</option>
        </select>
      </div>
      {missing && <p className="text-muted">{t('此版本未包含记忆配置。', 'This version does not include memory configuration.')}</p>}
      {!missing && !rows.length && <p className="text-muted">{t('此版本没有配置声明', 'No declarations in this version')}</p>}
      {rows.map(p => <div key={p.target_type + '/' + p.target_key}>
        <strong>{p.target_type === 'cluster' ? t('集群默认配置', 'Cluster defaults') : p.target_key}</strong>
        {p.ephemeral && <span className="text-muted"> · {p.pod_uid}</span>}
        <pre className="mono text-xs whitespace-pre-wrap break-all">{serialize(nativeConfig(p.spec || {}, {}), format)}</pre>
      </div>)}
    </section>
  </div>;
}

export function MemoryServicePanel({ id }: { id: string }) {
  const viewing = useClusterVersionView();
  if (viewing) return <MemoryServiceHistoryView snapshot={viewing.snapshot} />;
  return <MemoryServicePanelLive id={id} />;
}

function MemoryServicePanelLive({ id }: { id: string }) {
  const { i18n, t: translate } = useTranslation();
  const zh = i18n.language.startsWith('zh');
  const t = (cn: string, en: string) => zh ? cn : en;
  const label = (state: string) => states[state]?.[zh ? 0 : 1] ?? state;
  const history = useRef<HTMLDialogElement>(null);
  const [instances, setInstances] = useState(false);
  const historyOffset = useRef<number | undefined>(undefined);
  const [snapshot, setSnapshot] = useState<{ id: string; profiles: MemoryState['profiles'] }>();
  const [format, setFormat] = useState<Format>('YAML');
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState<{ pod: Pod; restored?: MemorySpec }>();
  const [preview, setPreview] = useState<Preview>();
  const [restartUid, setRestartUid] = useState<string>();
  const [confirmRollout, setConfirmRollout] = useState(false);
  const [generation, setGeneration] = useState(0);
  const api = memoryService(id);
  const { data: current, error, reload, loading } = useAsync(() => api.read(historyOffset.current), [id], { keepPreviousData: true });
  function loadHistory(offset: number) {
    historyOffset.current = offset;
    void reload();
  }
  const data = error && current ? { ...current, online: false, publish_allowed: false } : current;
  const showRollout = data?.online && (data.expected_replicas ?? 0) > 1;
  const rolling = data?.rollout_in_progress === true;
  const restart = data?.online && restartUid ? data.pods.find(p => p.pod_uid === restartUid)?.pod_name : undefined;
  useEffect(() => {
    if (restartUid && !restart) setRestartUid(undefined);
  }, [restartUid, restart]);
  useEffect(() => {
    if (!showRollout || rolling) setConfirmRollout(false);
  }, [showRollout, rolling]);
  useEffect(() => {
    const timer = window.setInterval(reload, 15000);
    return () => window.clearInterval(timer);
  }, [reload]);
  if (!data) return <div className="card" role="status">{error || t('正在加载…', 'Loading…')}
    {error && <button className="btn ml-3" onClick={reload}>{t('重试', 'Retry')}</button>}</div>;

  async function run(task: () => Promise<void>, submitted?: MemoryChange) {
    setBusy(true);
    try {
      await task();
    } catch (e) {
      const detail = e instanceof ApiError ? e.detail : (e as Error).message;
      const messages: Record<string, string> = {
        MEMORY_SCHEMA_UNAVAILABLE: t('当前无法校验所有副本的配置规范，请稍后重新预览。', 'Unable to verify all replica schemas. Preview again later.'),
        REVISION_CONFLICT: t('配置已变更，请重新预览。', 'Configuration changed. Preview again.'),
        POD_CHANGED: t('Pod 已更换，请重新选择。', 'Pod replaced. Select it again.'),
        POD_BUSY: t('仍有请求或任务在执行，请稍后重试。', 'Pod busy. Retry later.'),
        ROLLOUT_IN_PROGRESS: translate('memoryService.rolloutConflict'),
        UNSUPPORTED_EMBEDDER_TEMPLATE: translate('memoryService.unsupportedEmbedder'),
        UNSUPPORTED_LLM_TEMPLATE: translate('memoryService.unsupportedLlm'),
        MEMORY_BASELINE_UNKNOWN: t('无法确认存量索引，请先核对或迁移。', 'Verify or migrate the existing index before publishing.'),
        EMBEDDER_MODEL_CHANGE_REQUIRES_REINDEX: t('向量模型身份或维度变更需要重建索引。', 'Changing embedding identity requires reindexing.'),
        EMBEDDER_DIMENSION_REQUIRED: t('请先在向量模板中填写维度。', 'Set the vector dimensions in the template first.'),
        INVALID_ADVANCED_FIELD: t('高级字段重复或不受支持。', 'Duplicate or unsupported advanced field.'),
        INVALID_MEMORY_FIELD: t('请检查配置字段、类型和取值范围。', 'Check field names, types and ranges.'),
        TEMPLATE_DISABLED: t('引用的模板已禁用，请重新选择。', 'The referenced template is disabled. Select another template.'),
        TEMPLATE_NOT_FOUND: t('引用的模板已删除，请重新选择。', 'The referenced template was deleted. Select another template.'),
      };
      toast('danger', messages[e instanceof ApiError ? e.code ?? detail : detail] ?? detail);
      if (e instanceof ApiError && (e.status === 503 || e.status === 409)) {
        setPreview(undefined);
        if (detail === 'POD_CHANGED') setEditing(undefined);
        await reload();
        // Recheck the original profile revision. A refreshed diff still needs confirmation.
        if (submitted && detail === 'REVISION_CONFLICT') await inspect(submitted);
      }
    } finally { setBusy(false); }
  }
  const inspect = (change: MemoryChange) => run(async () => {
    history.current?.close();
    setPreview({ change, result: await api.preview(change) });
  });
  function publish({ change, result }: Preview) {
    return run(async () => {
      await api.publish(change, result);
      toast('success', t('已保存到草稿，发布并下发集群配置后生效', 'Saved to draft. Publish and deploy the cluster config to apply.'));
      setPreview(undefined);
      setEditing(undefined);
      if (change.method === 'POST' || !change.pod) setGeneration(n => n + 1);
      await reload();
    }, change);
  }
  const rev = data.release_revision;
  const rows = data.releases ?? [];
  const total = Math.max(data.expected_replicas ?? 0, data.pods.length);
  const counts = { synced: 0, restart_required: 0, pending: total - data.pods.length, error: 0 };
  for (const p of data.pods) counts[podState(p, rev)]++;
  const base = profileFor(data.profiles);
  const selected = editing && data.pods.find(p => p.pod_name === editing.pod.pod_name &&
    (!editing.pod.ephemeral || editing.pod.pod_uid === p.pod_uid));
  const [cluster, releases] = [t('集群默认配置', 'Cluster defaults'), t('发布历史', 'Release history')];
  const attention = counts.restart_required + counts.error;
  const reasons: Record<string, string> = {
    runtime_offline: t('Runtime 离线', 'Runtime offline'),
    mixed_versions: t('副本配置规范版本混跑', 'Mixed schema versions'),
    missing_replicas: t('部分副本缺失', 'Missing replicas'),
    schema_unavailable: t('副本配置规范不可用', 'Replica schema unavailable'),
  };
  const blocked = !data.publish_allowed;
  const fields = data.schema?.properties ?? {};
  return <div className="flex min-w-0 flex-col gap-4">
    <div className="page-header cluster-resource-list__header w-full min-w-0 flex-wrap gap-3" aria-live="polite">
      <ClusterContentHeading section="memory">
        {!blocked && total > 0 && counts.synced === total && <span className="text-sm text-[var(--ok)]">
          ● {t('全部已生效', 'All applied')} ({total}/{total})</span>}
      </ClusterContentHeading>
      <div className="flex items-center gap-2">
        <button className="btn sm" disabled={busy || loading} onClick={reload}>{t('刷新', 'Refresh')}</button>
        <button className="btn sm" disabled={busy} onClick={() => {
          loadHistory(0);
          history.current?.showModal();
        }}>{releases}</button>
      </div>
    </div>
    {(blocked || counts.synced < total) && <div role="alert" className="flex flex-wrap items-center gap-2 text-sm">
      {(['restart_required', 'pending', 'error'] as const).map(key => counts[key] > 0 &&
        <span key={key} className={'pill sm ' + statusTone[key]}>{label(key)} {counts[key]}</span>)}
      {blocked && <span>
        {error ? t('刷新失败，已保留草稿', 'Refresh failed. Draft preserved')
          : reasons[data.schema_reason ?? ''] ?? reasons.schema_unavailable}
        {t('，暂停保存。', '. Saving paused. ')}
        {!error && data.schema_source === 'cache' && t('使用最近缓存编辑草稿。', 'Using cached schema for drafts.')}
        {!data.schema && t('暂无缓存，可编辑 YAML / JSON 草稿。', 'No cached schema. YAML / JSON drafts are available.')}
      </span>}
    </div>}
    <div className="tabs-bar">
      <button type="button" className={instances ? 'tab' : 'tab active'} aria-pressed={!instances}
        onClick={() => setInstances(false)}>{t('配置管理', 'Configuration')}</button>
      <button type="button" className={instances ? 'tab active' : 'tab'} aria-pressed={instances}
        onClick={() => setInstances(true)}>{t('实例与灰度', 'Instances and rollout')}
        {attention > 0 && <span className="pill sm warn ml-2">{attention}</span>}</button>
    </div>
    <div hidden={instances}>
      <MemoryEditor key={generation} data={data} busy={busy} preview={inspect} parse={api.parse} />
    </div>
    {instances && <section className="card min-w-0 flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold">{t('Pod 配置与生效状态', 'Pod overrides and status')}</h3>
        {showRollout && <div className="flex items-center gap-2">
          {rolling && <span className="pill sm info" role="status">{translate('memoryService.rolling')}</span>}
          <button type="button" className={counts.restart_required ? 'btn sm primary' : 'btn sm'}
            disabled={busy || rolling} onClick={() => setConfirmRollout(true)}>
            {translate('memoryService.rolloutRestart')}
          </button>
        </div>}
      </div>
      <div className="overflow-x-auto">
        <table className="table whitespace-nowrap"><thead><tr>
          {['Pod', t('状态', 'State'), t('当前向量基线', 'Current embedding baseline'),
            t('覆盖项', 'Overrides'), t('在途 / 后台', 'Requests / Jobs'), t('操作', 'Actions')].map(h => <th key={h}>{h}</th>)}
        </tr></thead><tbody>{data.pods.map(p => {
          const state = podState(p, rev);
          const keys = Object.keys(profileFor(data.profiles, p)?.spec ?? {});
          return <tr key={p.pod_uid}>
            <td className="mono">{p.pod_name}{p.ephemeral && <span className="tag ml-2">{t('临时', 'Temporary')}</span>}</td>
            <td><span className={'pill sm ' + statusTone[state]}
              title={t('接受 / 生效', 'Accepted / Applied') + ' · ' + revision(p.accepted_release_revision) + ' / ' + revision(p.applied_release_revision)}>
              {label(state === 'error' ? p.apply_state : state)}</span>
              {!!p.restart_required_fields?.length && <div className="text-xs text-muted">{p.restart_required_fields.join(', ')}</div>}</td>
            <td>
              <div>{p.embedder?.model || t('模型未知', 'Unknown model')}
                {p.embedder?.dimension && (zh ? ` · ${p.embedder.dimension} 维` : ` · ${p.embedder.dimension} dimensions`)}</div>
              <div className="text-xs text-muted">
                {p.embedder?.provider && p.embedder.provider + ' · '}
                {p.has_existing_vector_index == null ? t('索引状态未知', 'Unknown index state')
                  : p.has_existing_vector_index ? t('已有索引', 'Indexed') : t('空索引', 'Empty index')}
              </div>
            </td>
            <td title={keys.join(', ')}>{keys.length} · {keys.length ? t('其余继承', 'Others inherited') : t('全继承', 'Inherited')}</td>
            <td>{p.in_flight_requests ?? '—'} / {p.active_background_tasks ?? '—'}</td>
            <td><button className="btn sm" disabled={busy || !base || !data.schema} onClick={() => setEditing({ pod: p })}>{t('编辑覆盖', 'Edit overrides')}</button>
              <button className="btn sm ghost" disabled={busy || !data.online || p.apply_state === 'unreachable' || (rolling && p.ready)}
                onClick={() => setRestartUid(p.pod_uid)}>{t('优雅重启', 'Graceful restart')}</button></td>
          </tr>;
        })}</tbody></table>
      </div>
      {!data.pods.length && <p className="text-muted">{t('暂无可用 Pod', 'No Pods available')}</p>}
    </section>}
    <Modal open={!!editing} title={t('编辑覆盖', 'Edit overrides') + ' · ' + editing?.pod.pod_name}
      onClose={() => { if (!busy && !preview) setEditing(undefined); }}>
      {selected ? <MemoryEditor data={data} pod={selected} restored={editing?.restored} busy={busy} preview={inspect} parse={api.parse} />
        : <p role="alert">{t('Pod 已离线，请重新选择。', 'Pod unavailable. Select it again.')}</p>}
    </Modal>
    <dialog ref={history} aria-label={releases} onClose={() => { historyOffset.current = undefined; }}
      className="fixed mr-0 my-0 ml-auto h-full max-h-full w-full sm:max-w-lg bg-[var(--card)] text-[var(--text)] p-5 backdrop:bg-black/30">
      <div className="flex items-center justify-between"><h3 className="font-semibold">{releases}</h3>
        <button className="btn sm ghost" onClick={() => history.current?.close()}>{t('关闭', 'Close')}</button></div>
      {!rows.length && <p className="my-4 text-muted">{loading ? t('正在加载…', 'Loading…') : error || t('暂无发布记录', 'No releases yet')}</p>}
      {rows.map(r => <div className="flex flex-col gap-2 border-b py-4 text-sm" key={r.release_id}>
        <div className="flex gap-2 items-center"><strong>{revision(r.release_revision)}</strong>
          {r.target_selector.target_type === 'cluster' ? cluster : r.target_selector.target_key}
          <span className="tag">{label(r.status)}</span></div>
        <span className="text-muted">{r.created_by} · {new Date(r.created_at).toLocaleString()} {r.rollback_from_id && t('· 历史恢复', '· Restored')}</span>
        <div className="flex flex-wrap gap-2">
          <button className="btn sm" disabled={busy} aria-expanded={snapshot?.id === r.release_id}
            onClick={() => {
              if (snapshot?.id === r.release_id) return setSnapshot(undefined);
              return run(async () => {
                const { history: profiles } = await api.history(r.release_id);
                setSnapshot({ id: r.release_id, profiles });
              });
            }}>{snapshot?.id === r.release_id ? t('收起快照', 'Hide snapshot') : t('查看快照', 'View snapshot')}</button>
          <select className="select !w-auto max-w-full" value="" aria-label={t('回填单 Pod 覆盖', 'Load Pod overrides')} disabled={busy || !data.schema}
            onChange={e => {
              const pod = data.pods.find(p => p.pod_uid === e.target.value);
              if (pod) void run(async () => {
                const { history: profiles } = await api.history(r.release_id);
                const profile = profileFor(profiles, pod);
                history.current?.close();
                if (profile) setEditing({ pod, restored: profile.spec });
                else toast('warn', t('该版本没有此 Pod 的有效覆盖', 'No matching overrides in this release.'));
              });
            }}>
            <option value="" disabled>{t('回填单 Pod 覆盖', 'Load Pod overrides')}</option>
            {data.pods.map(p => <option value={p.pod_uid} key={p.pod_uid}>{p.pod_name}</option>)}
          </select>
          <button className="btn sm" disabled={busy || blocked}
            onClick={() => inspect({ method: 'POST', release_id: r.release_id })}>{t('恢复历史配置声明', 'Restore historical declarations')}</button>
        </div>
        {snapshot?.id === r.release_id && <div className="card flex flex-col gap-2">
          <label>{t('只读快照', 'Read-only snapshot')} · {revision(r.release_revision)}
            <select className="select !w-auto ml-2" value={format} onChange={e => setFormat(e.target.value as Format)}>
              <option>YAML</option><option>JSON</option>
            </select>
          </label>
          {snapshot.profiles.map(p => <div key={p.target_type + '/' + p.target_key}>
            <strong>{p.target_type === 'cluster' ? cluster : p.target_key}</strong>
            {p.ephemeral && <span className="text-muted"> · {p.pod_uid}</span>}
            <pre className="mono text-xs whitespace-pre-wrap break-all">{serialize(nativeConfig(p.spec, fields), format)}</pre>
          </div>)}
          {!snapshot.profiles.length && t('此版本没有配置声明', 'No declarations in this release')}
        </div>}
      </div>)}
      <div className="flex gap-2 justify-end mt-3">
        <button className="btn sm" disabled={loading || !historyOffset.current} onClick={() => loadHistory((historyOffset.current ?? 0) - 10)}>{t('上一页', 'Previous')}</button>
        <button className="btn sm" disabled={loading || rows.length < 10} onClick={() => loadHistory((historyOffset.current ?? 0) + 10)}>{t('下一页', 'Next')}</button>
      </div>
    </dialog>
    <Modal open={!!preview} title={t('预览变更', 'Preview changes')}
      size="lg" onClose={() => { if (!busy) setPreview(undefined); }} footer={<>
        <ModalCancelButton />
        <button className="btn primary" disabled={busy || blocked}
          onClick={() => preview && publish(preview)}>{t('保存', 'Save')}</button>
      </>}>
      {preview && <PreviewContent preview={preview} zh={zh} fields={fields} />}
    </Modal>
    <ConfirmDialog open={confirmRollout} danger title={translate('memoryService.rolloutTitle')}
      message={translate('memoryService.rolloutMessage')} detail={translate('memoryService.rolloutGrace')}
      confirmText={translate('memoryService.rolloutConfirm')} onClose={() => setConfirmRollout(false)}
      onConfirm={() => run(async () => {
        await api.rolloutRestart();
        toast('success', translate('memoryService.rolloutStarted'));
        await reload();
      })} />
    <ConfirmDialog open={!!restart} danger message={t('优雅重启此 Pod？', 'Restart this Pod gracefully?') + ' ' + restart}
      onClose={() => setRestartUid(undefined)} onConfirm={() => run(async () => {
        if (restart) await api.restart(restart);
        await reload();
      })} />
  </div>;
}
