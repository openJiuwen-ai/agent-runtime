import { useTranslation } from 'react-i18next';
import { McpTemplatesPage } from './McpTemplatesPage';

/** 连接器页：只保留预置连接器。连接器源入口已隐藏，已有源配置仍由运行时应用。 */
export function McpConnectorsPage() {
  const { t } = useTranslation();

  const header = (
    <div className="min-w-[12rem] max-w-[32rem] shrink-0">
      <div className="page-title truncate" title={t('mcpConnectors.title')}>
        {t('mcpConnectors.title')}
      </div>
      <div className="page-subtitle truncate" title={t('mcpConnectors.subtitle')}>
        {t('mcpConnectors.subtitle')}
      </div>
    </div>
  );

  return <McpTemplatesPage embedded header={header} />;
}
