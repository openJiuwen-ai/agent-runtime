import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { act, create } from 'react-test-renderer';
import { createServer } from 'vite';

const globals = ['window', 'document', 'localStorage', 'fetch'];
const originals = new Map(globals.map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
globalThis.window = { location: { origin: 'http://localhost', protocol: 'http:' } };
globalThis.document = {
  cookie: '', documentElement: { lang: '' },
  addEventListener() {}, removeEventListener() {},
};
globalThis.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
globalThis.fetch = async () => new Response(
  JSON.stringify({ code: 200, data: { items: [], total: 0, page_size: 100 } }),
  { status: 200, headers: { 'Content-Type': 'application/json' } },
);

// The modal shell renders through a portal; flatten it for react-test-renderer.
const inlineModal = {
  name: 'inline-modal',
  enforce: 'pre',
  transform(code, id) {
    if (!id.replace(/\\/g, '/').endsWith('/src/components/Modal.tsx')) return null;
    return { code: `${code.replace(/^import \{ createPortal \} from 'react-dom';/m, 'const createPortal = (children) => children;')}`, map: null };
  },
};

const server = await createServer({
  configFile: false,
  plugins: [inlineModal],
  optimizeDeps: { noDiscovery: true, include: [] },
  esbuild: { jsx: 'automatic' },
  server: { middlewareMode: true, hmr: false, ws: false },
  appType: 'custom',
});

try {
  const { AgentTemplateModal } = await server.ssrLoadModule('/src/pages/templates/AgentTemplateModal.tsx');
  const { TemplateRefEditor } = await server.ssrLoadModule('/src/components/TemplateRefEditor.tsx');
  const { AgentTemplateApi } = await server.ssrLoadModule('/src/services/api.ts');

  await test('local expert upload switch is hidden and saved as disabled', async () => {
    let body;
    AgentTemplateApi.update = async (_id, payload) => {
      body = payload;
      return payload;
    };
    const template = {
      template_id: 'tpl-1',
      template_name: 'Template',
      description: '',
      template_ref: { default_model: ['model-1'] },
      data: { upload_local_skill: true, upload_local_expert: true },
    };
    let renderer;
    await act(async () => {
      renderer = create(React.createElement(AgentTemplateModal, {
        open: true, template, onClose() {}, onSaved() {},
      }));
    });
    try {
      const refEditor = renderer.root.findByType(TemplateRefEditor);
      const ids = refEditor.props.optionalContent.props.children
        .filter(Boolean)
        .map(node => node.props['data-testid']);
      assert.ok(ids.includes('agent-template-upload-local-skill'));
      assert.ok(!ids.includes('agent-template-upload-local-expert'));
      assert.equal(refEditor.props.optionalSelectedCount, 1);

      const save = renderer.root.findAllByType('button').find(node => node.props.className === 'btn primary');
      await act(async () => {
        save.props.onClick();
      });
      assert.equal(body.data.upload_local_expert, false);
      assert.equal(body.data.upload_local_skill, true);
    } finally {
      await act(async () => renderer.unmount());
    }
  });
} finally {
  await server.close();
  for (const [key, descriptor] of originals) {
    if (descriptor) Object.defineProperty(globalThis, key, descriptor);
    else delete globalThis[key];
  }
}
