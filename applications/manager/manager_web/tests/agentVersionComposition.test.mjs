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
  const { coerceAgentComposition } = await server.ssrLoadModule('/src/utils/agentVersionComposition.ts');

  const payload = {
    template_id: 'agent-1',
    template_name: 'Agent模板test',
    description: 'demo',
    enabled: true,
    template_ref: {
      default_model: ['model-1'],
      skill_prebuilt: ['skill-1'],
      mcp: ['mcp-1'],
    },
    data: {
      upload_local_skill: true,
      custom_config: [{ key: 'a' }],
    },
  };

  const snapshot = {
    default_model: [{
      template_id: 'model-1',
      template_name: 'qwen3.8-omni-flash',
      description: 'chat model',
      model_type: 'chat',
      api_base: 'https://az.example.invalid/v1',
      model_id: 'qwen3.8-omni-flash',
      model_provider: 'OpenAI',
      parameters: { temperature: 0.2 },
      timeout: 60,
      retry_count: 2,
      verify_ssl: true,
      enabled: true,
      data: { region: 'cn' },
    }],
    skill_prebuilt: [{
      template_id: 'skill-1',
      template_name: '蜂群技能自动生成专家',
      skill_id: 'swarm-skill',
      version_id: 'v3',
      enabled: true,
    }],
    mcp: [{
      template_id: 'mcp-1',
      template_name: 'tes',
      enabled: true,
      mcp_entry: { name: 'tes', transport: 'streamable-http', url: 'https://mcp.example.invalid' },
    }],
  };

  test('backend slot snapshots keep frozen names and full fields', () => {
    const composition = coerceAgentComposition(snapshot, payload);
    assert.ok(composition);
    assert.equal(composition.self.template_name, 'Agent模板test');
    assert.equal(composition.self.upload_local_skill, true);
    assert.deepEqual(composition.self.custom_config, [{ key: 'a' }]);
    assert.equal(composition.self.data.upload_local_skill, true);

    const model = composition.atoms.find((atom) => atom.slot === 'default_model');
    assert.equal(model.template_name, 'qwen3.8-omni-flash');
    assert.equal(model.snapshot.api_base, 'https://az.example.invalid/v1');
    assert.equal(model.snapshot.model_provider, 'OpenAI');
    assert.equal(model.snapshot.model_id, 'qwen3.8-omni-flash');
    assert.deepEqual(model.snapshot.parameters, { temperature: 0.2 });
    assert.equal(model.snapshot.timeout, 60);
    assert.equal(model.snapshot.retry_count, 2);
    assert.equal(model.snapshot.verify_ssl, true);
    assert.deepEqual(model.snapshot.data, { region: 'cn' });
    assert.equal(model.highlights.find((row) => row.label === 'provider')?.value, 'OpenAI');

    const skill = composition.atoms.find((atom) => atom.slot === 'skill_prebuilt');
    assert.equal(skill.template_name, '蜂群技能自动生成专家');
    assert.equal(skill.snapshot.skill_id, 'swarm-skill');
    assert.equal(skill.snapshot.version_id, 'v3');

    const mcp = composition.atoms.find((atom) => atom.slot === 'mcp');
    assert.equal(mcp.template_name, 'tes');
    assert.equal(mcp.snapshot.mcp_entry.url, 'https://mcp.example.invalid');
  });

  test('missing snapshot rows still list referenced ids', () => {
    const composition = coerceAgentComposition({ default_model: snapshot.default_model }, payload);
    const skill = composition.atoms.find((atom) => atom.slot === 'skill_prebuilt');
    assert.equal(skill.template_id, 'skill-1');
    assert.equal(skill.template_name, 'skill-1');
    assert.equal(skill.snapshot.note != null, true);
  });

  test('frozen composition still rebuilds from payload refs', () => {
    const frozen = {
      self: { template_id: 'agent-1' },
      atoms: [{
        slot: 'default_model',
        kind: 'model',
        template_id: 'model-1',
        template_name: 'frozen-name',
        enabled: true,
        highlights: [{ label: 'provider', value: 'OpenAI' }],
        snapshot: { template_id: 'model-1', template_name: 'frozen-name', api_base: 'https://frozen.invalid' },
      }],
      groups: [{ id: 'models', atoms: [] }],
      note: 'frozen',
    };
    frozen.groups[0].atoms = frozen.atoms;
    const composition = coerceAgentComposition(frozen, payload);
    const model = composition.atoms.find((atom) => atom.slot === 'default_model');
    assert.equal(model.template_name, 'frozen-name');
    assert.equal(model.snapshot.api_base, 'https://frozen.invalid');
  });
} finally {
  await server.close();
}
