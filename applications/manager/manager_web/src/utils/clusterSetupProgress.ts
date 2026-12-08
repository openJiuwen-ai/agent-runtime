import type { InstanceDetail, InstanceSummary } from '../types';
import type { AgentDefinition, InstanceAgentResource, InstanceGrant, InstanceServiceResource } from '../services/api';
import { allComponentsConnected } from './overview';
import { isValidHttpUrl } from './url';

export type ClusterSetupSection = 'access' | 'service-resources' | 'agent-resources' | 'status';

type TimedConfiguration = { enabled: boolean; expires_at?: string | null };

/** Manager timestamps without an offset represent UTC, as in the backend grant checks. */
export function isActiveConfiguration(row: TimedConfiguration, now = Date.now()): boolean {
  if (!row.enabled) return false;
  if (!row.expires_at) return true;
  const timestamp = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(row.expires_at)
    ? row.expires_at
    : `${row.expires_at}Z`;
  const expires = Date.parse(timestamp);
  return Number.isFinite(expires) && expires > now;
}

/** Counts saved active allow rules, not a promise that any specific identity can log in. */
export function activeAdmissionRules(rows: InstanceGrant[], now = Date.now()): InstanceGrant[] {
  const active = rows.filter(row => isActiveConfiguration(row, now));
  const denied = new Set(active.filter(row => row.login_policy === 'deny').map(row => `${row.subject_type}:${row.subject_id}`));
  return active.filter(row => row.login_policy === 'allow' && !denied.has(`${row.subject_type}:${row.subject_id}`));
}

export interface ClusterSetupProgress<T extends InstanceSummary = InstanceDetail> {
  instance: T;
  admission: { users: number; orgs: number; total: number };
  runtime: { total: number };
  agents: { total: number; items: InstanceAgentResource[] };
  /** Required configuration is present. This does not validate scope intersection or a conversation. */
  configurationComplete: boolean;
  connected: boolean;
  nextSection: ClusterSetupSection;
  completedConfigurations: number;
  pairCount?: number;
}

type ClusterSetupInput<T extends InstanceSummary> = {
  instance: T;
  users: InstanceGrant[];
  orgs: InstanceGrant[];
  agents: InstanceAgentResource[];
  runtimes: InstanceServiceResource[];
};

export function deriveClusterSetupProgress<T extends InstanceSummary>(input: ClusterSetupInput<T>, now = Date.now()): ClusterSetupProgress<T> {
  const users = activeAdmissionRules(input.users, now).length;
  const orgs = activeAdmissionRules(input.orgs, now).length;
  const agents = input.agents.filter(row => isActiveConfiguration(row, now));
  const runtimes = input.runtimes.filter(row => isActiveConfiguration(row, now));
  const admission = { users, orgs, total: users + orgs };
  const completedConfigurations = [admission.total, runtimes.length, agents.length].filter(Boolean).length;
  // 向导顺序：准入 → Agent资源 → 运行资源 → 检查
  const nextSection: ClusterSetupSection = !admission.total ? 'access'
    : !agents.length ? 'agent-resources'
      : !runtimes.length ? 'service-resources'
        : 'status';
  return {
    instance: input.instance,
    admission,
    runtime: { total: runtimes.length },
    agents: { total: agents.length, items: agents },
    configurationComplete: completedConfigurations === 3,
    connected: allComponentsConnected(input.instance),
    nextSection,
    completedConfigurations,
  };
}

/** Disabled/missing templates and missing Agent/runtime pairs cannot complete setup. */
export function verifyClusterSetupProgress<T extends InstanceSummary>(input: ClusterSetupInput<T> & {
  agentTemplates: { template_id: string; enabled: boolean }[];
  runtimeTemplates: { template_id: string; enabled: boolean }[];
  definitions: Pick<AgentDefinition, 'agent_config_template_id' | 'runtime_template_id'>[];
}, now = Date.now()): ClusterSetupProgress<T> & { pairCount: number } {
  const agentIds = new Set(input.agentTemplates.filter(row => row.enabled).map(row => row.template_id));
  const runtimeIds = new Set(input.runtimeTemplates.filter(row => row.enabled).map(row => row.template_id));
  const agents = input.agents.filter(row => isActiveConfiguration(row, now) && agentIds.has(row.ref_template_id));
  const runtimes = input.runtimes.filter(row => isActiveConfiguration(row, now) && runtimeIds.has(row.ref_template_id));
  const activeAgentIds = new Set(agents.map(row => row.ref_template_id));
  const activeRuntimeIds = new Set(runtimes.map(row => row.ref_template_id));
  const pairCount = input.definitions.filter(row => activeAgentIds.has(row.agent_config_template_id) && activeRuntimeIds.has(row.runtime_template_id)).length;
  const progress = deriveClusterSetupProgress({ ...input, agents, runtimes }, now);
  // 步骤顺序：准入 → Agent → 运行资源；配对在保存运行资源后完成，不能阻塞「进入运行资源」
  const agentsReady = agents.length > 0;
  const runtimesReady = runtimes.length > 0;
  const pairsReady = pairCount > 0;
  const nextSection: ClusterSetupSection = !progress.admission.total ? 'access'
    : !agentsReady ? 'agent-resources'
      : !runtimesReady || !pairsReady ? 'service-resources'
        : 'status';
  return {
    ...progress,
    pairCount,
    configurationComplete: progress.configurationComplete && pairsReady,
    completedConfigurations: [progress.admission.total > 0, agentsReady, runtimesReady && pairsReady].filter(Boolean).length,
    nextSection,
  };
}

/** Completion reflects saved configuration and connectivity, not a successful conversation. */
export function completedClusterSetupStages(progress: ClusterSetupProgress<InstanceSummary>): Record<1 | 2 | 3 | 4 | 5, boolean> {
  const instance = progress.instance;
  const connectedServices = Boolean(instance.cluster_id && instance.cluster_name.trim()
    && /^[a-z0-9]([-a-z0-9]*[a-z0-9])?$/.test(instance.namespace) && instance.namespace.length <= 63
    && isValidHttpUrl(instance.gateway_host) && isValidHttpUrl(instance.runtime_host));
  const runtimeConfigured = progress.runtime.total > 0
    && (progress.pairCount === undefined || progress.pairCount > 0);
  return {
    1: connectedServices,
    2: progress.admission.total > 0,
    3: progress.agents.total > 0,
    4: runtimeConfigured,
    5: connectedServices && progress.configurationComplete && progress.connected,
  };
}
