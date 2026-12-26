import type { AdvancedConfigTemplate } from '../../types';

export const ADVANCED_CONFIG_SWITCH_FIELDS = [
  'progressive_tool_enabled',
  'progressive_tool_optimize',
  'a4p_enabled',
  'enable_kv_cache_affinity',
] as const;

// KV 缓存亲和开关暂时不在管理面展示；保存时强制关闭。
export const ADVANCED_CONFIG_VISIBLE_SWITCH_FIELDS = [
  'progressive_tool_enabled',
  'progressive_tool_optimize',
  'a4p_enabled',
] as const;

export type AdvancedConfigSwitchField = (typeof ADVANCED_CONFIG_SWITCH_FIELDS)[number];

export type AdvancedConfigSwitchState = Pick<
  AdvancedConfigTemplate,
  AdvancedConfigSwitchField
>;

export function defaultAdvancedConfigSwitches(): AdvancedConfigSwitchState {
  return {
    progressive_tool_enabled: true,
    progressive_tool_optimize: false,
    a4p_enabled: false,
    enable_kv_cache_affinity: false,
  };
}

export function switchesFromTemplate(
  template: AdvancedConfigTemplate | null | undefined,
): AdvancedConfigSwitchState {
  const defaults = defaultAdvancedConfigSwitches();
  if (!template) return defaults;
  return {
    progressive_tool_enabled: template.progressive_tool_enabled,
    progressive_tool_optimize: template.progressive_tool_optimize,
    a4p_enabled: template.a4p_enabled,
    enable_kv_cache_affinity: template.enable_kv_cache_affinity,
  };
}

export function isProgressiveToolOptimizeActive(state: AdvancedConfigSwitchState): boolean {
  return state.progressive_tool_enabled && state.progressive_tool_optimize;
}

export function enabledSwitchFields(state: AdvancedConfigSwitchState): AdvancedConfigSwitchField[] {
  return ADVANCED_CONFIG_VISIBLE_SWITCH_FIELDS.filter((key) => {
    if (key === 'progressive_tool_optimize') return isProgressiveToolOptimizeActive(state);
    return state[key];
  });
}