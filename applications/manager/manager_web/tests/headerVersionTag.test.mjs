import assert from 'node:assert/strict';
import test from 'node:test';
import { createServer } from 'vite';

const server = await createServer({
  configFile: false,
  server: { middlewareMode: true, hmr: false, ws: false },
  appType: 'custom',
});
try {
  const { resolveHeaderVersionTag } = await server.ssrLoadModule('/src/utils/headerVersionTag.ts');

  test('shows draft when the current user has a draft', () => {
    assert.deepEqual(resolveHeaderVersionTag(true, '1.0.7'), { kind: 'draft' });
    assert.deepEqual(resolveHeaderVersionTag(true, null), { kind: 'draft' });
  });

  test('shows the fallback version when there is no draft', () => {
    assert.deepEqual(resolveHeaderVersionTag(false, '1.0.7'), { kind: 'version', version: '1.0.7' });
    assert.equal(resolveHeaderVersionTag(false, ''), null);
    assert.equal(resolveHeaderVersionTag(false, null), null);
  });
} finally {
  await server.close();
}
