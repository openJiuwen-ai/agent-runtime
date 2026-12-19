import assert from 'node:assert/strict';
import test from 'node:test';
import { createServer } from 'vite';

globalThis.window = { location: { protocol: 'http:' } };
globalThis.document = { cookie: '', documentElement: { lang: '' } };
globalThis.localStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
const server = await createServer({ configFile: false, server: { middlewareMode: true, hmr: false, ws: false }, appType: 'custom' });
try {
  const { resourceKindForEditorSlot } = await server.ssrLoadModule('/src/components/TemplateResourceEditor.tsx');

  await test('inline editor maps skill and connector source slots to source configs', () => {
    assert.equal(resourceKindForEditorSlot('source_config'), 'source');
    assert.equal(resourceKindForEditorSlot('connector_source'), 'source');
  });

  await test('other editor slots keep their original resource kinds', () => {
    assert.equal(resourceKindForEditorSlot('default_model'), 'model');
    assert.equal(resourceKindForEditorSlot('video_model'), 'model');
    assert.equal(resourceKindForEditorSlot('skill_prebuilt'), 'skill');
    assert.equal(resourceKindForEditorSlot('mcp'), 'mcp');
    assert.equal(resourceKindForEditorSlot('embedding_model'), 'embedding');
    assert.equal(resourceKindForEditorSlot('permissions'), 'permissions');
  });
} finally {
  await server.close();
}
