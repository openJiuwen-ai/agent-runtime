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

const server = await createServer({ configFile: false, server: { middlewareMode: true, hmr: false, ws: false }, appType: 'custom' });
try {
  const { formatApiErrorDetail } = await server.ssrLoadModule('/src/services/api.ts');
  const i18n = (await server.ssrLoadModule('/src/i18n/index.ts')).default;

  test('pydantic int overflow is localized instead of leaking its English msg', async () => {
    await i18n.changeLanguage('zh');
    assert.equal(
      formatApiErrorDetail([{
        type: 'int_parsing_size',
        loc: ['body', 'limit_bytes'],
        msg: 'Unable to parse input string as an integer, exceeded maximum size',
      }]),
      '请输入整数',
    );
    await i18n.changeLanguage('en');
    assert.equal(
      formatApiErrorDetail([{
        type: 'int_parsing_size',
        loc: ['body', 'limit_bytes'],
        msg: 'Unable to parse input string as an integer, exceeded maximum size',
      }]),
      'Enter an integer',
    );
  });

  test('range validation uses its ctx bound in the active locale', async () => {
    await i18n.changeLanguage('zh');
    assert.equal(
      formatApiErrorDetail([{
        type: 'less_than_equal',
        loc: ['body', 'priority'],
        msg: 'Input should be less than or equal to 2147483647',
        ctx: { le: 2147483647 },
      }]),
      '不能大于 2147483647',
    );
  });
} finally { await server.close(); }
