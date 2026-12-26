import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { act, create } from 'react-test-renderer';
import { createServer } from 'vite';

const keys = ['window', 'document', 'localStorage', 'fetch'];
const originals = new Map(keys.map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
globalThis.window = { location: { origin: 'http://localhost', protocol: 'http:' } };
globalThis.document = { cookie: '', documentElement: { lang: '' }, addEventListener() {}, removeEventListener() {} };
globalThis.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
const server = await createServer({
  configFile: false, esbuild: { jsx: 'automatic' },
  server: { middlewareMode: true, hmr: false, ws: false }, appType: 'custom',
});

try {
  const { TeamQuotaUsageTab } = await server.ssrLoadModule('/src/pages/instance/instanceQuotaPanel/TeamQuotaUsageTab.tsx');
  await test('legacy organization zero is unlimited; finite quotas and zero usage stay unchanged', async () => {
    globalThis.fetch = async () => new Response(JSON.stringify({ code: 200, data: {
      items: [], orgs: [
        { group_id: 'legacy', used: 0, limit: 0 },
        { group_id: 'finite', used: 2, limit: 1001 },
        { group_id: 'unlimited', used: 3, limit: 2147483647 },
      ],
    } }), { status: 200 });
    let renderer;
    try {
      await act(async () => { renderer = create(React.createElement(TeamQuotaUsageTab, { instanceId: 'cluster' })); });
      const cells = renderer.root.findAllByType('td').map(cell => cell.children.join(''));
      assert.deepEqual(cells.slice(0, 9), [
        'legacy', '0', '2,147,483,647', 'finite', '2', '1,001', 'unlimited', '3', '2,147,483,647',
      ]);
    } finally {
      if (renderer) await act(async () => renderer.unmount());
    }
  });
} finally {
  await server.close();
  for (const [key, descriptor] of originals) {
    if (descriptor) Object.defineProperty(globalThis, key, descriptor);
    else delete globalThis[key];
  }
}
