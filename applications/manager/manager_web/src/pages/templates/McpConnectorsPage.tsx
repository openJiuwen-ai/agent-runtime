import { useTranslation } from 'react-i18next';
import { useRouter } from '../../router';
import { McpTemplatesPage } from './McpTemplatesPage';
import { SourceConfigTemplatesPage } from './SourceConfigTemplatesPage';

type McpTab = 'services' | 'sources';

/** 连接器合页：预置连接器 + 连接器源（自定义连接器权限在 Agent 模板）。 */
export function McpConnectorsPage() {
  const { t } = useTranslation();
  const { params, navigate } = useRouter();
  const rawTab = params.get('tab');
  // 兼容旧书签 ?tab=custom → 回落到预置连接器
  const tab: McpTab = rawTab === 'sources' ? 'sources' : 'services';
  const setTab = (next: McpTab) => {
    if (next === 'sources') navigate('/mcp-templates?tab=sources');
    else navigate('/mcp-templates');
  };

  const pageTitle = tab === 'services' ? t('mcpTemplate.title') : t('mcpConnectors.title');
  const pageSubtitle = tab === 'services' ? t('mcpTemplate.subtitle') : t('mcpConnectors.subtitle');
  const header = (
    <div className="min-w-[12rem] max-w-[32rem] shrink-0">
      <div className="page-title truncate" title={pageTitle}>
        {pageTitle}
      </div>
      <div className="page-subtitle truncate" title={pageSubtitle}>
        {pageSubtitle}
      </div>
    </div>
  );
  const tabs = (
    <div className="tabs-bar max-w-full overflow-x-auto" role="tablist" aria-label={t('mcpConnectors.title')}>
      <button
        type="button"
        role="tab"
        aria-selected={tab === 'services'}
        className={`tab ${tab === 'services' ? 'active' : ''}`}
        onClick={() => setTab('services')}
      >
        {t('mcpConnectors.tabServices')}
      </button>
      <button
        type="button"
        role="tab"
        aria-selected={tab === 'sources'}
        className={`tab ${tab === 'sources' ? 'active' : ''}`}
        onClick={() => setTab('sources')}
      >
        {t('mcpConnectors.tabSources')}
      </button>
    </div>
  );

  if (tab === 'sources') {
    return (
      <SourceConfigTemplatesPage
        embedded
        header={header}
        tabs={tabs}
        fixedKind="connector"
      />
    );
  }
  return <McpTemplatesPage embedded header={header} tabs={tabs} />;
}
