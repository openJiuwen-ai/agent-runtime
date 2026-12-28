import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Modal } from '../../components/Modal';
import { useAsync } from '../../hooks/useAsync';
import { useRouter } from '../../router';
import { loadAgentTemplateCatalog } from '../../services/agentTemplateCatalog';
import type { ModelTemplate, EmbeddingTemplate } from '../../types/template';
import { AGENT_TEMPLATE_PATH, agentResourceReferencesPath } from '../../utils/agentTemplateNavigation';
import { clusterPagePath } from '../../utils/clusterNavigation';

type Props = { kind: 'model' | 'embedding'; row: ModelTemplate | EmbeddingTemplate };

function AgentReferences({ kind, row, count, zh }: Props & { count: number; zh: boolean }) {
  const { navigate } = useRouter();
  const { data, loading } = useAsync(() => loadAgentTemplateCatalog(
    { page_size: count }, kind, row.template_id,
  ), [kind, row.template_id, count]);
  if (loading) return <span role="status">{zh ? '正在加载引用…' : 'Loading references…'}</span>;
  if (!data) return <>
    <span role="alert">{zh ? '无法加载引用明细' : 'Unable to load references'}</span>
    <button className="btn ghost" type="button"
      onClick={() => navigate(agentResourceReferencesPath(kind, row.template_id, row.template_name))}>
      {zh ? '查看 Agent 模板列表' : 'View Agent templates'}
    </button>
  </>;
  const other = count - data.total;
  return <>
    {data.total > 0 && <strong>{zh ? `Agent 模板（${data.total}）` : `Agent templates (${data.total})`}</strong>}
    {data.items.map(agent => <button className="btn ghost text-left" type="button" key={agent.template_id}
      onClick={() => navigate(`${AGENT_TEMPLATE_PATH}/${encodeURIComponent(agent.template_id)}`)}>
      {agent.template_name}
    </button>)}
    {other > 0 && <span>{zh ? `其他模板引用（${other}）` : `Other template references (${other})`}</span>}
  </>;
}

export function ModelReferences({ kind, row }: Props) {
  const { i18n, t } = useTranslation();
  const { navigate } = useRouter();
  const [open, setOpen] = useState(false);
  const zh = i18n.language.startsWith('zh');
  const memory = row.memory_references ?? [];
  const other = row.reference_count - memory.length;
  const title = zh ? '引用明细' : 'Reference details';
  if (!row.reference_count) return <span className="text-[11px] text-muted">0</span>;
  return <>
    <button type="button" className="tag cursor-pointer" title={title} aria-haspopup="dialog"
      onClick={() => setOpen(true)}>{row.reference_count}</button>
    {open && <Modal open title={title} onClose={() => setOpen(false)}>
      <div className="flex flex-col items-start gap-2">
        {other > 0 && <AgentReferences kind={kind} row={row} count={other} zh={zh} />}
        {memory.length > 0 && <strong>{t('memoryService.clusterReferences', { count: memory.length })}</strong>}
        {memory.map(ref => <button type="button" key={ref.cluster_id + '/' + ref.target_key}
          className="btn ghost text-left" onClick={() => navigate(clusterPagePath(ref.cluster_id, 'memory-service'))}>
          {ref.cluster_name || (zh ? '未命名集群' : 'Unnamed cluster')} · {ref.target_type === 'pod'
            ? ref.target_key : zh ? '集群默认' : 'Cluster default'}
        </button>)}
      </div>
    </Modal>}
  </>;
}
