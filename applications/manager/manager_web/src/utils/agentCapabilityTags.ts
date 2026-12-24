import type { AgentTemplate } from '../services/api';
import { readAgentSlashCommands } from './agentSlashCommands';

export interface AgentCapabilityTag {
  key: string;
  text: string;
}

export interface AgentCapabilityTagLabels {
  uploadLocalSkill: string;
  allowSkillPublish: string;
  allowCustomConnector: string;
  slashCommands: string;
}

/**
 * Agent template data 中开启的可选能力标签（不含 template_ref 槽位）。
 */
export function agentOptionalCapabilityTags(
  agent: Pick<AgentTemplate, 'data'>,
  labels: AgentCapabilityTagLabels,
): AgentCapabilityTag[] {
  const tags: AgentCapabilityTag[] = [];
  if (agent.data?.upload_local_skill === true) {
    tags.push({ key: 'upload_local_skill', text: labels.uploadLocalSkill });
  }
  if (agent.data?.allow_skill_publish === true) {
    tags.push({ key: 'allow_skill_publish', text: labels.allowSkillPublish });
  }
  if (agent.data?.allow_custom_connector === true) {
    tags.push({ key: 'allow_custom_connector', text: labels.allowCustomConnector });
  }
  if (Object.keys(readAgentSlashCommands(agent.data)).length > 0) {
    tags.push({ key: 'slash_commands', text: labels.slashCommands });
  }
  return tags;
}

/**
 * 能力配置汇总标签：template_ref 槽位 + Agent 模板 data 中开启的能力开关/可选项。
 */
export function agentCapabilityTags(
  agent: Pick<AgentTemplate, 'template_ref' | 'data'>,
  slotLabel: (slot: string, count: number) => string,
  labels: AgentCapabilityTagLabels,
): AgentCapabilityTag[] {
  const tags = Object.entries(agent.template_ref ?? {})
    .filter(([, refs]) => Array.isArray(refs) && refs.length > 0)
    .map(([slot, refs]) => ({ key: slot, text: slotLabel(slot, refs.length) }));
  return [...tags, ...agentOptionalCapabilityTags(agent, labels)];
}
