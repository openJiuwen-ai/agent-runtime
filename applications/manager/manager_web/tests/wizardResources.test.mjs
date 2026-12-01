import assert from 'node:assert/strict';
import test from 'node:test';
import { createServer } from 'vite';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
const cacheDir = await mkdtemp(join(tmpdir(), 'wizard-resource-test-'));
const server = await createServer({ cacheDir, optimizeDeps: { noDiscovery: true, include: [] }, configFile: false, server: { middlewareMode: true, hmr: false, ws: false }, appType: 'custom' });
try {
  const { activeRuntimeTemplateIds, initialWizardResource, runtimePriorityConflict, matchingAttemptResource, ensureWizardAgentDefinition } = await server.ssrLoadModule('/src/utils/wizardResources.ts');
  class ApiError extends Error {
    constructor(status, message, raw) { super(message); this.name = 'ApiError'; this.status = status; this.raw = raw; }
  }
  const row = { resource_id: 'binding-1', resource_name: 'My runtime', ref_template_id: 'runtime-a', match_expr: '', priority: 3, enabled: true, expires_at: null };
  await test('an explicit template handoff never selects an unrelated existing binding', () => {
    assert.equal(initialWizardResource([row], 'runtime-new'), undefined);
    assert.equal(initialWizardResource([row], 'runtime-a'), row);
    const expired = {...row, resource_id: 'expired', expires_at: '2000-01-01T00:00:00Z'};
    assert.equal(initialWizardResource([expired, row]), row);
  });
  await test('runtime choices exclude expired, disabled and missing templates and de-duplicate bindings', () => {
    assert.deepEqual(activeRuntimeTemplateIds([row, { ...row, resource_id: 'duplicate' }, { ...row, ref_template_id: 'disabled', enabled: false }, { ...row, ref_template_id: 'expired', expires_at: '2000-01-01T00:00:00Z' }, { ...row, ref_template_id: 'missing' }], ['runtime-a', 'disabled', 'expired']), ['runtime-a']);
  });
  await test('runtime choices follow priority then resource ID regardless of API ordering', () => {
    const resources = [{ ...row, resource_id: 'z', priority: 5 }, { ...row, resource_id: 'b', priority: 0, ref_template_id: 'b' }, { ...row, resource_id: 'a', priority: 0, ref_template_id: 'a' }];
    assert.deepEqual(activeRuntimeTemplateIds(resources, ['a', 'b', 'runtime-a']), ['a', 'b', 'runtime-a']);
    assert.equal(resources[0].resource_id, 'z');
  });
  await test('enabled runtime priorities are unique across scopes, and editing excludes own binding', () => {
    assert.equal(runtimePriorityConflict([row], 3), true);
    assert.equal(runtimePriorityConflict([row], 3, 'binding-1'), false);
    assert.equal(runtimePriorityConflict([{ ...row, enabled: false }], 3), false);
  });
  await test('a partial binding retry only reuses its exact resource and preserves server timestamp formatting', () => {
    const attempt = { templateId: 'runtime-a', name: 'My runtime', scope: '', priority: 3, enabled: true, expiresAt: null };
    assert.equal(matchingAttemptResource([row], attempt), row);
    assert.equal(matchingAttemptResource([row], { ...attempt, name: 'Another binding' }), undefined);
    assert.equal(matchingAttemptResource([row], { ...attempt, scope: "user_id in ('bob')" }), undefined);
    assert.equal(matchingAttemptResource([row], { ...attempt, priority: 4 }), undefined);
    const timed = { ...row, expires_at: '2030-01-01T00:00:00+00:00' };
    assert.equal(matchingAttemptResource([timed], { ...attempt, expiresAt: '2030-01-01T00:00:00.000Z' }), timed);
  });
  const definition = { agent_id: 'agent-1', agent_config_template_id: 'config-a', runtime_template_id: 'runtime-a', agent_name: 'Existing Agent' };
  await test('an exact Agent definition pair is reused without creating another global Agent', async () => {
    let creates = 0;
    const saved = await ensureWizardAgentDefinition({ list: async () => [definition], create: async () => { creates++; return definition; } }, 'config-a', 'runtime-a');
    assert.equal(saved, definition); assert.equal(creates, 0);
  });
  await test('different runtime pair creates an independent Agent definition', async () => {
    let creates = 0;
    await ensureWizardAgentDefinition({ list: async () => [definition], create: async () => { creates++; return { ...definition, runtime_template_id: 'runtime-b' }; } }, 'config-a', 'runtime-b');
    assert.equal(creates, 1);
  });
  await test('a concurrent save or lost create response recovers the exact pair on retry', async () => {
    let lists = 0;
    assert.equal(await ensureWizardAgentDefinition({ list: async () => ++lists === 1 ? [] : [definition], create: async () => { throw new Error('lost response'); } }, 'config-a', 'runtime-a'), definition);
    assert.equal(lists, 2);
  });
  await test('definition failure is propagated when no exact pair was saved', async () => {
    await assert.rejects(() => ensureWizardAgentDefinition({ list: async () => [], create: async () => { throw new Error('permission denied'); } }, 'config-a', 'runtime-a'), /permission denied/);
  });
  await test('replacing a runtime preserves the existing definition and creates a unique name for the new pair', async () => {
    const definitions = [definition, { ...definition, agent_id: 'other', agent_name: 'Existing Agent (2)' }];
    let requested;
    const saved = await ensureWizardAgentDefinition({ list: async () => definitions, create: async name => { requested = name; return { ...definition, runtime_template_id: 'runtime-new', agent_name: name }; } }, 'config-a', 'runtime-new', 'existing agent');
    assert.equal(requested, 'existing agent (3)');
    assert.equal(saved.runtime_template_id, 'runtime-new');
    assert.equal(definition.runtime_template_id, 'runtime-a');
  });
  await test('a concurrent name collision relists and retries with a free name', async () => {
    let definitions = [], creates = 0;
    const names = [];
    const collision = new ApiError(409, 'duplicate', { detail: { code: 'agent_name_duplicated' } });
    await ensureWizardAgentDefinition({ list: async () => definitions, create: async name => {
      names.push(name);
      if (++creates === 1) { definitions = [definition]; throw collision; }
      return { ...definition, runtime_template_id: 'runtime-b', agent_name: name };
    } }, 'config-a', 'runtime-b', 'Existing Agent');
    assert.deepEqual(names, ['Existing Agent', 'Existing Agent (2)']);
  });
  await test('a name rejected only by the backend is skipped on retry', async () => {
    const names = [];
    const collision = new ApiError(409, 'duplicate', { detail: { code: 'agent_name_duplicated' } });
    await ensureWizardAgentDefinition({ list: async () => [], create: async name => {
      names.push(name);
      if (name === 'Agent') throw collision;
      return { ...definition, runtime_template_id: 'runtime-b', agent_name: name };
    } }, 'config-a', 'runtime-b', 'Agent');
    assert.deepEqual(names, ['Agent', 'Agent (2)']);
  });
  await test('name collision retries are bounded and unrelated failures never retry a create', async () => {
    for (const error of [new ApiError(403, 'forbidden'), new Error('network down'), new ApiError(409, 'duplicate', { detail: { code: 'agent_id_duplicated' } }), new ApiError(409, 'duplicate', { detail: { code: 'agent_name_duplicated' } })]) {
      let creates = 0;
      await assert.rejects(() => ensureWizardAgentDefinition({ list: async () => [], create: async () => { creates++; throw error; } }, 'config-a', 'runtime-b', 'Name'), e => e === error);
      assert.equal(creates, error.raw?.detail?.code === 'agent_name_duplicated' ? 3 : 1);
    }
  });
  await test('generated names respect the 128 character limit', async () => {
    const name = 'a'.repeat(128);
    await ensureWizardAgentDefinition({ list: async () => [{ ...definition, agent_name: name }], create: async value => {
      assert.equal(value.length, 128); assert.ok(value.endsWith(' (2)'));
      return { ...definition, agent_name: value };
    } }, 'config-b', 'runtime-b', name);
  });
} finally { await server.close(); await rm(cacheDir, { recursive: true, force: true }); }
