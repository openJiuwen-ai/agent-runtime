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
      '数值过大，超出允许范围',
    );
    await i18n.changeLanguage('en');
    assert.equal(
      formatApiErrorDetail([{
        type: 'int_parsing_size',
        loc: ['body', 'limit_bytes'],
        msg: 'Unable to parse input string as an integer, exceeded maximum size',
      }]),
      'The number is too large and out of the allowed range',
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

  test('execution guard overflow names the UI field in the active locale', async () => {
    await i18n.changeLanguage('zh');
    assert.equal(
      formatApiErrorDetail('max_retries must be <= 2147483647'),
      '流式重试次数不能大于 2147483647',
    );
    await i18n.changeLanguage('en');
    assert.equal(
      formatApiErrorDetail({
        code: 'execution_guard_above_maximum',
        field: 'max_retries',
        maximum: 2147483647,
        message: 'max_retries 不能大于 2147483647',
      }),
      'Stream retries must be at most 2147483647',
    );
  });

  test('invalid timezone import/save errors follow the UI language', async () => {
    await i18n.changeLanguage('zh');
    assert.equal(
      formatApiErrorDetail([{
        type: 'value_error',
        loc: ['body'],
        msg: "Value error, periodic_refresh_timezone 'Asia/asss' cannot be resolved; install tzdata or use a valid IANA name / UTC",
      }]),
      '时区「Asia/asss」无法识别，请从列表中选择 IANA 时区或 UTC。',
    );
    await i18n.changeLanguage('en');
    assert.equal(
      formatApiErrorDetail("periodic_refresh_timezone must be an IANA name or UTC (got 'local'); 'local' is not allowed"),
      'Timezone cannot be local. Select an IANA timezone or UTC from the list.',
    );
  });

  test('non-guard generic validation messages are not rewritten as execution guard errors', async () => {
    await i18n.changeLanguage('zh');
    assert.equal(
      formatApiErrorDetail([{
        type: 'value_error',
        loc: ['body', 'data'],
        msg: 'Value error, data.headers must be an object',
      }]),
      'data.headers must be an object',
    );
    assert.equal(
      formatApiErrorDetail('source_entry.verify_ssl must be a boolean'),
      'source_entry.verify_ssl must be a boolean',
    );
    assert.equal(
      formatApiErrorDetail('body must be an object'),
      '执行护栏须为对象',
    );
  });

  test('mixed validation arrays keep unmatched errors beside localized contract messages', async () => {
    const mixed = [
      {
        type: 'value_error',
        loc: ['body', 'templates', 0],
        msg: "Value error, periodic_refresh_timezone 'Asia/asss' cannot be resolved; install tzdata or use a valid IANA name / UTC",
      },
      {
        type: 'missing',
        loc: ['body', 'templates', 1, 'template_name'],
        msg: 'Field required',
      },
    ];
    await i18n.changeLanguage('zh');
    assert.equal(
      formatApiErrorDetail(mixed),
      '时区「Asia/asss」无法识别，请从列表中选择 IANA 时区或 UTC。, 此项为必填项',
    );
    await i18n.changeLanguage('en');
    assert.equal(
      formatApiErrorDetail(mixed),
      'Timezone "Asia/asss" cannot be resolved. Select an IANA timezone or UTC from the list., This field is required',
    );
  });
} finally { await server.close(); }
