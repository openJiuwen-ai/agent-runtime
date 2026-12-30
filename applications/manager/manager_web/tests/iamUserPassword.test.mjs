import assert from 'node:assert/strict';
import test from 'node:test';
import { createServer } from 'vite';

const server = await createServer({
  configFile: false,
  appType: 'custom',
  esbuild: { jsx: 'automatic' },
  optimizeDeps: { noDiscovery: true, include: [] },
  server: { middlewareMode: true, ws: false, hmr: false, watch: null },
});

test.after(() => server.close());

test('password reset requires current password, minimum length and matching confirmation', async () => {
  const { validatePasswordReset } = await server.ssrLoadModule('/src/pages/iam/userPassword.ts');
  assert.deepEqual(validatePasswordReset('', 'NewPass@1', 'NewPass@1'), {
    ok: false, error: 'currentPasswordRequired',
  });
  assert.deepEqual(validatePasswordReset('admin-pass', 'short', 'short'), {
    ok: false, error: 'passwordTooShort',
  });
  assert.deepEqual(validatePasswordReset('admin-pass', 'NewPass@1', 'NewPass@2'), {
    ok: false, error: 'passwordMismatch',
  });
  assert.deepEqual(validatePasswordReset('admin-pass', 'NewPass@1', 'NewPass@1'), { ok: true });
});
