import type { A2uiTemplate } from '../../types';

export const A2UI_SWITCH_FIELDS = [
  'a2ui_enabled',
] as const;

export type A2uiSwitchField = (typeof A2UI_SWITCH_FIELDS)[number];

export type A2uiSwitchState = Pick<A2uiTemplate, A2uiSwitchField>;

export function defaultA2uiSwitches(): A2uiSwitchState {
  return {
    a2ui_enabled: false,
  };
}

export function a2uiSwitchesFromTemplate(
  template: A2uiTemplate | null | undefined,
): A2uiSwitchState {
  const defaults = defaultA2uiSwitches();
  if (!template) return defaults;
  return {
    a2ui_enabled: template.a2ui_enabled,
  };
}

export function enabledA2uiSwitchFields(state: A2uiSwitchState): A2uiSwitchField[] {
  return A2UI_SWITCH_FIELDS.filter((key) => state[key]);
}
