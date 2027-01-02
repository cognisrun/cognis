import { agentToFormState, formStateToPayload, type AgentFormState } from '$lib/agents';
import { api } from '$lib/api/client';
import type { Agent, Skill } from '$lib/types/api';

export const INSTANCE_MANAGEMENT_TOOLS = [
  { id: 'manage_agents', label: 'Manage agents', description: 'Create, configure, and share your agents.' },
  { id: 'manage_mcp', label: 'Manage MCP', description: 'Configure MCP servers and executor assignments.' },
  { id: 'manage_providers', label: 'Manage providers', description: 'Configure model providers and authentication.' },
  { id: 'manage_routes', label: 'Manage routes', description: 'Configure custom inference routes and system model bindings.' },
  { id: 'manage_settings', label: 'Manage settings', description: 'Configure system settings and workflow step profiles.' },
  { id: 'manage_executors', label: 'Manage executors', description: 'Configure executor connections and availability.' },
  { id: 'manage_federation', label: 'Manage federation', description: 'Choose which other Cognis instances may take part, and inspect delivery.' },
  { id: 'manage_credentials', label: 'Manage credentials', description: 'Edit, revoke, and delete every stored credential and secret. Values stay hidden.' }
];

export const INSTANCE_MANAGEMENT_SKILLS = [
  'cognis-agent-manager', 'cognis-mcp-manager', 'cognis-provider-manager',
  'cognis-route-manager', 'cognis-settings-manager', 'cognis-executor-manager',
  'cognis-credential-manager'
];

/** Explicit instance opt-in; this does not bypass owner, role, or approval checks. */
export function configureInstanceManagement(form: AgentFormState, skills: Skill[], enabled: boolean): void {
  const toolIds = new Set(INSTANCE_MANAGEMENT_TOOLS.map((tool) => tool.id));
  form.optInBuiltinTools = form.optInBuiltinTools.filter((id) => !toolIds.has(id));
  if (enabled) form.optInBuiltinTools.push(...toolIds);
  const available = new Set(skills.map((skill) => skill.skill_id));
  const managementSkills = INSTANCE_MANAGEMENT_SKILLS.filter((id) => available.has(id));
  for (const key of ['selectedSkillIds', 'autoLoadSkillIds'] as const) {
    form[key] = form[key].filter((id) => !INSTANCE_MANAGEMENT_SKILLS.includes(id));
    if (enabled) form[key] = [...new Set([...form[key], ...managementSkills])];
  }
}

export const managesCognis = (agent: Agent): boolean => agentToFormState(agent).optInBuiltinTools.includes('manage_agents');

/** Only the person turns this on; templates never grant it. */
export async function setInstanceManagement(agent: Agent, skills: Skill[], enabled: boolean): Promise<void> {
  const form = agentToFormState(agent);
  configureInstanceManagement(form, skills, enabled);
  const payload = formStateToPayload(form);
  await api.agents.update(agent.agent_id, { tools: payload.tools, skills: payload.skills });
}
