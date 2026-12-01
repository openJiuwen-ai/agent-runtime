import type { AgentDefinition, InstanceAgentResource, InstanceServiceResource } from '../services/api';
import { isActiveConfiguration } from './clusterSetupProgress';
import { matchExprToEditorString } from './matchExpr';

/** An explicit template handoff starts a new binding when that template is not bound yet. */
export function initialWizardResource<T extends InstanceServiceResource | InstanceAgentResource>(resources: T[], templateId?: string): T | undefined {
  if (templateId) return resources.find(row => row.ref_template_id === templateId);
  return resources.find(row => isActiveConfiguration(row)) ?? resources.find(row => row.enabled) ?? resources[0];
}

export function definitionForPair(definitions: AgentDefinition[], configId: string, runtimeId: string): AgentDefinition | undefined {
  return definitions.find(item => item.agent_config_template_id === configId && item.runtime_template_id === runtimeId);
}

export async function ensureWizardAgentDefinition(
  api: { list: () => Promise<AgentDefinition[]>; create: (name: string) => Promise<AgentDefinition> },
  configId: string, runtimeId: string, preferredName = 'Agent',
): Promise<AgentDefinition> {
  let definitions = await api.list();
  const rejectedNames = new Set<string>();
  for (let attempt = 0; attempt < 3; attempt++) {
    const existing = definitionForPair(definitions, configId, runtimeId);
    if (existing) return existing;
    const names = new Set(definitions.map(row => row.agent_name.trim().toLowerCase()));
    const base = preferredName.trim().slice(0, 128) || 'Agent';
    let name = base;
    for (let suffix = 2; names.has(name.toLowerCase()) || rejectedNames.has(name.toLowerCase()); suffix++) {
      const tail = ` (${suffix})`;
      name = base.slice(0, 128 - tail.length) + tail;
    }
    try { return await api.create(name); }
    catch (error) {
      // A lost response can still have saved this exact pair. Preserve the
      // original failure if even the recovery read fails.
      try { definitions = await api.list(); } catch { throw error; }
      const recovered = definitionForPair(definitions, configId, runtimeId);
      if (recovered) return recovered;
      const failure = error as { name?: string; status?: number; raw?: { detail?: { code?: string } } } | null;
      if (!(error instanceof Error) || failure?.name !== 'ApiError' || failure.status !== 409 || failure.raw?.detail?.code !== 'agent_name_duplicated' || attempt === 2) throw error;
      rejectedNames.add(name.toLowerCase());
    }
  }
  throw new Error('Unable to create Agent definition');
}

/** Disabled / expired resources cannot supply a runtime to an Agent definition. */
export function activeRuntimeTemplateIds(resources: InstanceServiceResource[], enabledTemplateIds: string[]): string[] {
  const enabled = new Set(enabledTemplateIds);
  return [...new Set(resources.filter(row => isActiveConfiguration(row) && enabled.has(row.ref_template_id))
    .sort((a, b) => a.priority - b.priority || (a.resource_id < b.resource_id ? -1 : a.resource_id > b.resource_id ? 1 : 0))
    .map(row => row.ref_template_id))];
}

export function runtimePriorityConflict(resources: InstanceServiceResource[], priority: number, editingId?: string): boolean {
  return resources.some(row => row.resource_id !== editingId && row.enabled && row.priority === priority);
}

/** On retry after a partially successful request, reuse only this attempt's exact binding. */
export function matchingAttemptResource<T extends InstanceServiceResource | InstanceAgentResource>(
  resources: T[], attempt: { templateId: string; name: string; scope: string; priority?: number; enabled: boolean; expiresAt: string | null },
): T | undefined {
  return resources.find(row => row.ref_template_id === attempt.templateId && row.resource_name === attempt.name
    && matchExprToEditorString(row.match_expr) === attempt.scope
    && row.enabled === attempt.enabled && ((!row.expires_at && !attempt.expiresAt)
      || Boolean(row.expires_at && attempt.expiresAt && Date.parse(row.expires_at) === Date.parse(attempt.expiresAt)))
    && (attempt.priority === undefined || ('priority' in row && row.priority === attempt.priority)));
}
