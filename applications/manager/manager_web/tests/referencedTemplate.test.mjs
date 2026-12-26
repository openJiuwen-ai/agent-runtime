import assert from 'node:assert/strict';
import test from 'node:test';
import { createServer } from 'vite';

globalThis.localStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
globalThis.document = {
  documentElement: { lang: '' },
  body: {},
  addEventListener() {},
  removeEventListener() {},
};
globalThis.window = globalThis;

const server = await createServer({
  configFile: false,
  server: { middlewareMode: true, hmr: false, ws: false },
  appType: 'custom',
});
try {
  const { ApiError } = await server.ssrLoadModule('/src/services/api.ts');
  const { referencedTemplateMessage, isReferencedTemplateMissing } = await server.ssrLoadModule(
    '/src/utils/referencedTemplate.ts',
  );
  const i18n = (await server.ssrLoadModule('/src/i18n/index.ts')).default;

  test('deleted template ref save error is localized and names the slot', async () => {
    const error = new ApiError(400, '引用的模板不存在或已被删除：embed-b。请重新选择后再保存。', {
      detail: {
        code: 'referenced_template_not_found',
        slot: 'embedding_model',
        template_id: 'embed-b',
        message: '引用的模板不存在或已被删除：embed-b。请重新选择后再保存。',
      },
    });
    assert.equal(isReferencedTemplateMissing(error), true);
    await i18n.changeLanguage('zh');
    assert.equal(
      referencedTemplateMessage(error, i18n.t.bind(i18n)),
      '向量模型不存在或已被删除：embed-b。请重新选择后再保存。',
    );
    await i18n.changeLanguage('en');
    assert.match(
      referencedTemplateMessage(error, i18n.t.bind(i18n)),
      /Embedding Models was not found or has been deleted: embed-b/,
    );
  });

  test('multiple missing refs are listed together', async () => {
    const error = new ApiError(400, '引用的模板不存在或已被删除：model-x, embed-y。请重新选择后再保存。', {
      detail: {
        code: 'referenced_template_not_found',
        slot: 'default_model',
        template_id: 'model-x, embed-y',
        missing: [
          { slot: 'default_model', template_id: 'model-x' },
          { slot: 'embedding_model', template_id: 'embed-y' },
        ],
        message: '引用的模板不存在或已被删除：model-x, embed-y。请重新选择后再保存。',
      },
    });
    await i18n.changeLanguage('zh');
    assert.equal(
      referencedTemplateMessage(error, i18n.t.bind(i18n)),
      '引用的模板不存在或已被删除：model-x, embed-y。请重新选择后再保存。',
    );
  });
} finally {
  await server.close();
}
