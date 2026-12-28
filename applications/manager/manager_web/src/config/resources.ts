/** Shared display order and terminology for the Agent resource catalog and setup guide. */
export const resourceCatalog = [
  { path: '/model-templates', key: 'modelTemplate', required: true },
  { path: '/skill-prebuilt-templates', key: 'skillsHub', required: false },
  { path: '/mcp-templates', key: 'mcpConnectors', required: false },
  { path: '/safety-guardrails', key: 'safetyGuardrails', required: false },
  { path: '/execution-guard-templates', key: 'executionGuardrails', required: false },
  { path: '/advanced-config-templates', key: 'advancedConfigTemplates', required: false },
  { path: '/a2ui-templates', key: 'a2uiTemplates', required: false },
  { path: '/recommendation-templates', key: 'recommendationTemplates', required: false },
  { path: '/react-templates', key: 'reactTemplates', required: false },
  { path: '/embedding-templates', key: 'embeddingTemplate', required: false },
  // A2A 管理页签暂时隐藏
  // { path: '/a2a-management', key: 'a2aManagement', required: false },
  { path: '/expert-package-templates', key: 'expertPackageTemplate', required: false },
  { path: '/extension-config-templates', key: 'extensionTemplate', required: false },
];
