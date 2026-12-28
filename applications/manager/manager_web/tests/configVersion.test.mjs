import assert from 'node:assert/strict';
import test from 'node:test';
import { createServer } from 'vite';

if (typeof globalThis.document === 'undefined') {
  globalThis.document = { documentElement: { lang: '' }, addEventListener() {}, removeEventListener() {} };
}
if (typeof globalThis.localStorage === 'undefined') {
  globalThis.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
}
if (typeof globalThis.window === 'undefined') {
  globalThis.window = globalThis;
}

const server = await createServer({
  configFile: false,
  server: { middlewareMode: true, hmr: false, ws: false },
  appType: 'custom',
});
try {
  const {
    INITIAL_CONFIG_VERSION,
    checkPublishVersion,
    compareConfigVersion,
    nextConfigVersion,
    normalizeConfigVersion,
    parseConfigVersion,
  } = await server.ssrLoadModule('/src/utils/configVersion.ts');

  test('parses semver and legacy vN', () => {
    assert.deepEqual(parseConfigVersion('1.0.0'), { major: 1, minor: 0, patch: 0 });
    assert.deepEqual(parseConfigVersion('v1'), { major: 1, minor: 0, patch: 0 });
    assert.deepEqual(parseConfigVersion('v3'), { major: 1, minor: 0, patch: 2 });
    assert.equal(normalizeConfigVersion('v2'), '1.0.1');
    assert.equal(normalizeConfigVersion('1.2.3'), '1.2.3');
  });

  test('increments patch from 1.0.0', () => {
    assert.equal(nextConfigVersion([]), INITIAL_CONFIG_VERSION);
    assert.equal(nextConfigVersion(['1.0.0']), '1.0.1');
    assert.equal(nextConfigVersion(['1.0.0', '1.0.9']), '1.0.10');
    assert.equal(nextConfigVersion(['v1', 'v2']), '1.0.2');
    assert.ok(compareConfigVersion('1.0.10', '1.0.9') > 0);
  });

  test('publish version must be semver greater than latest', () => {
    assert.equal(checkPublishVersion('1.0.1', ['1.0.0']).ok, true);
    assert.equal(checkPublishVersion('1.1.0', ['1.0.0']).ok, true);
    assert.equal(checkPublishVersion('1.0.0', ['1.0.0']).ok, false);
    assert.equal(checkPublishVersion('1.0.0', ['1.0.0']).issue, 'not_greater');
    assert.equal(checkPublishVersion('1.0.8', ['1.0.9']).issue, 'not_greater');
    assert.equal(checkPublishVersion('v2', ['1.0.0']).issue, 'format');
    assert.equal(checkPublishVersion('', ['1.0.0']).issue, 'empty');
    assert.equal(checkPublishVersion('1.0.0', []).ok, true);
  });
} finally {
  await server.close();
}
