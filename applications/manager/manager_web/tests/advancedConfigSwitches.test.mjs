import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { createServer } from 'vite';

const server = await createServer({
  appType: 'custom', configFile: false, server: { middlewareMode: true, ws: false },
});
after(() => server.close());
const {
  defaultAdvancedConfigSwitches,
  enabledSwitchFields,
  isProgressiveToolOptimizeActive,
} = await server.ssrLoadModule('/src/pages/templates/advancedConfigSwitches.ts');

test('列表摘要仅在渐进式工具与优化同时开启时展示工具优化', () => {
  const defaults = defaultAdvancedConfigSwitches();
  assert.deepEqual(enabledSwitchFields(defaults), ['progressive_tool_enabled']);
  assert.equal(isProgressiveToolOptimizeActive(defaults), false);

  const bothOn = { ...defaults, progressive_tool_optimize: true };
  assert.deepEqual(enabledSwitchFields(bothOn), ['progressive_tool_enabled', 'progressive_tool_optimize']);
  assert.equal(isProgressiveToolOptimizeActive(bothOn), true);

  const parentOffOptimizeOn = {
    ...defaults,
    progressive_tool_enabled: false,
    progressive_tool_optimize: true,
    a4p_enabled: true,
  };
  assert.deepEqual(enabledSwitchFields(parentOffOptimizeOn), ['a4p_enabled']);
  assert.equal(isProgressiveToolOptimizeActive(parentOffOptimizeOn), false);
});
