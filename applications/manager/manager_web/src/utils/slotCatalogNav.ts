/**
 * 槽位 → 资源目录页路径 / 引导文案（与新建 Agent 的 TemplateRefEditor 保持一致）。
 */

/** 槽位 → 对应资源管理页路径（用于「前往 xxx 页面」跳转） */
export const SLOT_CONFIG_PATH: Record<string, string> = {
  default_model: '/model-templates',
  video_model: '/model-templates',
  audio_model: '/model-templates',
  vision_model: '/model-templates',
  image_gen_model: '/model-templates',
  embedding_model: '/embedding-templates',
  skill_prebuilt: '/skill-prebuilt-templates',
  expert_package: '/expert-package-templates',
  extension_config: '/extension-config-templates',
  mcp: '/mcp-templates',
  source_config: '/skill-prebuilt-templates?tab=sources',
  connector_source: '/mcp-templates?tab=sources',
  permissions: '/safety-guardrails',
  execution_guard: '/execution-guard-templates',
  advanced_config: '/advanced-config-templates',
  a2ui: '/a2ui-templates',
  recommendation: '/recommendation-templates',
  react: '/react-templates',
  // A2A 管理页暂隐藏：不展示「前往 A2A 管理」死链
};

/** 槽位 → 引导页面名称 i18n key（用于 guide.gotoPageLink） */
export const SLOT_HINT_PAGE_KEY: Record<string, string> = {
  default_model: 'modelTemplate.title',
  video_model: 'modelTemplate.title',
  audio_model: 'modelTemplate.title',
  vision_model: 'modelTemplate.title',
  image_gen_model: 'modelTemplate.title',
  embedding_model: 'embeddingTemplate.title',
  skill_prebuilt: 'skillWhitelistTemplate.title',
  expert_package: 'expertPackageTemplate.title',
  extension_config: 'extensionTemplate.title',
  mcp: 'mcpTemplate.title',
  source_config: 'skillsHub.tabSources',
  connector_source: 'mcpConnectors.tabSources',
  permissions: 'safetyGuardrails.title',
  execution_guard: 'executionGuardrails.title',
  advanced_config: 'advancedConfigTemplates.title',
  a2ui: 'a2uiTemplates.title',
  recommendation: 'recommendationTemplates.title',
  react: 'reactTemplates.title',
};

export function slotCatalogHref(slot: string): string | null {
  const path = SLOT_CONFIG_PATH[slot];
  return path ? `/manager${path}` : null;
}
