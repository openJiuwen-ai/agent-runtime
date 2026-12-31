import assert from 'node:assert/strict';
import test from 'node:test';
import { createServer } from 'vite';

if (typeof globalThis.document === 'undefined') {
  globalThis.document = { documentElement: { lang: '' }, addEventListener() {}, removeEventListener() {} };
}

const server = await createServer({
  configFile: false,
  server: { middlewareMode: true, hmr: false, ws: false },
  appType: 'custom',
});
try {
  const {
    readClusterVersionShellSession,
    writeClusterVersionShellSession,
  } = await server.ssrLoadModule('/src/utils/clusterVersionShellSession.ts');

  test('keeps history and draft viewing per cluster across remounts', () => {
    writeClusterVersionShellSession('cluster-a', {
      historyOpen: true,
      selectedVersion: '1.0.0',
      draftEditing: false,
      viewingVersion: '1.0.0',
      viewing: { version: '1.0.0' },
    });
    writeClusterVersionShellSession('cluster-b', {
      historyOpen: false,
      selectedVersion: 'draft',
      draftEditing: true,
      viewingVersion: null,
      viewing: null,
    });

    assert.deepEqual(readClusterVersionShellSession('cluster-a'), {
      historyOpen: true,
      selectedVersion: '1.0.0',
      draftEditing: false,
      viewingVersion: '1.0.0',
      viewing: { version: '1.0.0' },
    });
    assert.equal(readClusterVersionShellSession('cluster-b')?.draftEditing, true);
    assert.equal(readClusterVersionShellSession('missing'), null);
    assert.equal(readClusterVersionShellSession(''), null);
  });
} finally {
  await server.close();
}
