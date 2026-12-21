import assert from 'node:assert/strict';
import test from 'node:test';
import { createServer } from 'vite';

globalThis.window = { location: { protocol: 'http:' } };
globalThis.document = { cookie: '', documentElement: { lang: '' } };
globalThis.localStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
const server = await createServer({ configFile: false, server: { middlewareMode: true, hmr: false, ws: false }, appType: 'custom' });
try {
  const api = await server.ssrLoadModule('/src/services/api.ts');
  const { loadTemplateOptions } = await server.ssrLoadModule('/src/services/templateOptions.ts');
  const {
    mergeSourceConfigEditorIds,
    sourceConfigKindById,
    splitSourceConfigEditorIds,
  } = await server.ssrLoadModule('/src/utils/templateRef.ts');

  await test('template editor lists skill sources and connector sources in separate slots', async () => {
    for (const key of ['ModelTemplateApi', 'EmbeddingTemplateApi', 'ExtensionTemplateApi', 'McpTemplateApi', 'PermissionsTemplateApi', 'ExecutionGuardTemplateApi', 'AdvancedConfigTemplateApi', 'A2uiTemplateApi', 'RecommendationTemplateApi', 'ReactTemplateApi', 'SkillPrebuiltTemplateApi', 'A2AAccessPolicyTemplateApi', 'ExpertPackageTemplateApi']) {
      api[key].list = async () => ({ items: [], total: 0, page_size: 100 });
    }
    api.SourceConfigTemplateApi.list = async () => ({
      items: [
        { template_id: 'skill-1', template_name: '技能源1', kind: 'skill', enabled: true },
        { template_id: 'conn-1', template_name: '连接器源1', kind: 'connector', enabled: true },
        { template_id: 'conn-off', template_name: '停用连接器源', kind: 'connector', enabled: false },
        { template_id: 'plugin-1', template_name: '插件源1', kind: 'plugin', enabled: true },
      ],
      total: 4,
      page_size: 100,
    });
    const options = await loadTemplateOptions();
    assert.deepEqual(options.source_config.map(option => option.template_id), ['skill-1', 'plugin-1']);
    assert.equal(options.source_config.find(option => option.template_id === 'plugin-1')?.readOnly, true);
    assert.deepEqual(options.connector_source.map(option => option.template_id), ['conn-1']);
    assert.equal(options.sourceKindById['conn-off'], 'connector');
    assert.equal(options.connector_source.some(option => option.template_id === 'skill-1'), false);
  });

  await test('saving merges skill and connector selections back into source_config', () => {
    const kindById = sourceConfigKindById({
      sourceKindById: { 'skill-1': 'skill', 'conn-1': 'connector', 'plugin-1': 'plugin' },
    });
    const split = splitSourceConfigEditorIds(['skill-1', 'conn-1', 'plugin-1', 'conn-1'], kindById);
    assert.deepEqual(split.skillIds, ['skill-1', 'plugin-1']);
    assert.deepEqual(split.connectorIds, ['conn-1']);
    assert.deepEqual(mergeSourceConfigEditorIds(split.skillIds, split.connectorIds), ['skill-1', 'plugin-1', 'conn-1']);
  });
} finally {
  await server.close();
}
