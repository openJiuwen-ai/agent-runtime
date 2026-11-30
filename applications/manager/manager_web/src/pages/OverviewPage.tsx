import { collectPages, allComponentsConnected } from '../utils/overview';
import { useTranslation } from 'react-i18next';
import { InstanceApi, SystemApi } from '../services/api';
import { useAsync } from '../hooks/useAsync';
import { useRouter } from '../router';
import { StatusBadge } from '../components/StatusBadge';
import { WorkspaceNote } from '../components/WorkspaceNote';
import './OverviewPage.css';

export const loadOverviewInstances = () => collectPages((page, page_size) => InstanceApi.list({ page, page_size }));

export function OverviewPage() {
  const { t, i18n } = useTranslation();
  const zh = i18n.language.startsWith('zh');
  const tr = (cn: string, en: string) => zh ? cn : en;
  const { navigate } = useRouter();
  const instances = useAsync(loadOverviewInstances, []);
  const health = useAsync(() => SystemApi.health(), []);
  const rows = instances.data || [];
  const healthy = rows.filter(allComponentsConnected);
  const attention = rows.filter(r => !healthy.includes(r));

  return <div className="workspace-overview">
    <div className="page-header"><div><h1 className="page-title">{tr('管理总览', 'Management overview')}</h1><p className="page-subtitle">{tr('从服务连接到 Agent 使用，掌握配置与运行环境。', 'Manage service connectivity, Agent configuration and environments.')}</p></div>
      <button className="btn" disabled={instances.loading || health.loading} onClick={() => { void instances.reload(); void health.reload(); }}>{tr('刷新状态', 'Refresh')}</button></div>
    <div className="overview-metrics">
      <div className="card"><span className="text-muted">{tr('管理 API', 'Management API')}</span><strong>{health.loading ? '…' : health.error ? tr('连接失败', 'Unavailable') : health.data?.status === 'ok' ? tr('连接正常', 'Connected') : tr('状态未知', 'Unknown')}</strong><small>{health.error || tr('表示管理服务是否可访问', 'Indicates whether the management service is accessible')}</small></div>
      <div className="card"><span className="text-muted">{tr('服务实例', 'Service instances')}</span><strong>{instances.data ? rows.length : '—'}</strong><small>{tr('已接入管理的服务环境', 'Registered service environments')}</small></div>
      <div className="card"><span className="text-muted">{tr('组件连接正常', 'Components connected')}</span><strong>{instances.data ? healthy.length : '—'}</strong><small>Gateway · Runtime</small></div>
      <div className="card"><span className="text-muted">{tr('待检查实例', 'Instances to inspect')}</span><strong>{instances.data ? attention.length : '—'}</strong><small>{tr('存在离线或未知组件', 'Offline or unknown components')}</small></div>
    </div>
    <section className="card overview-cluster-entry" aria-labelledby="overview-cluster-entry-title">
      <div>
        <h2 id="overview-cluster-entry-title">{tr('接入服务环境', 'Connect a service environment')}</h2>
        <p>{tr('通过向导将服务接入 Manager，配置集群准入、运行资源和 Agent。', 'Use the wizard to connect services to Manager and configure cluster access, runtime resources, and Agents.')}</p>
      </div>
      <button type="button" className="btn primary shrink-0" onClick={() => navigate('/configuration-wizard?from=cluster')}>
        + {t('redesign.createCluster')}
      </button>
    </section>
    {instances.error && <div className="card text-danger" role="alert">{tr('无法读取实例：', 'Unable to load instances: ')}{instances.error}</div>}
    <section className="card overview-environments"><div className="card-header"><h2>{tr('服务环境', 'Service environments')}</h2><button className="btn" onClick={() => navigate('/instances')}>{tr('管理集群实例', 'Manage cluster instances')} →</button></div>
      {instances.loading ? <p role="status" className="overview-empty">{tr('正在读取服务状态…', 'Loading service status…')}</p> : instances.data && !rows.length ? <p className="overview-empty text-muted">{tr('还没有接入服务实例', 'No service instances connected')}</p> : instances.data && <div className="table-wrap"><table className="table"><thead><tr><th>{tr('名称', 'Name')}</th><th>Gateway</th><th>Runtime</th><th>{tr('操作', 'Actions')}</th></tr></thead><tbody>{[...attention, ...healthy].slice(0, 8).map(r => <tr key={r.jiuwenclaw_id}><td><b>{r.jiuwenclaw_name}</b><div className="text-muted text-xs">{r.namespace || '—'}</div></td><td><StatusBadge status={r.gateway_status} /></td><td><StatusBadge status={r.runtime_status} /></td><td><button className="btn ghost sm" onClick={() => navigate(`/instances/${r.jiuwenclaw_id}/status`)}>{tr('检查', 'Inspect')} →</button></td></tr>)}</tbody></table></div>}
    </section>
    <WorkspaceNote title={tr('从资源准备到集群配置', 'From resource preparation to cluster setup')}>
      {tr('Agent 资源准备可复用定义，Agent 负责组合能力，集群管理负责将准入、运行资源和 Agent 绑定到实际环境。', 'Agent resources prepare reusable definitions, Agents compose capabilities, and cluster management binds admission, runtime and Agents to a real environment.')}
    </WorkspaceNote>
  </div>;
}
