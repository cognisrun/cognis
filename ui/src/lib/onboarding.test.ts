import { describe, expect, it } from 'vitest';
import { createEmptyAgentForm } from '$lib/agents';
import { configureInstanceManagement, INSTANCE_MANAGEMENT_TOOLS, INSTANCE_MANAGEMENT_SKILLS } from '$lib/instance-management';
import { executorInstallCommands, executorReady, executorWebsocketUrl } from '$lib/onboarding';
import type { ExecutorConfig, Skill } from '$lib/types/api';

describe('first-run resources', () => {
  it('uses the public Homebrew tap, persistent configure, doctor, and user service', () => {
    const script = executorInstallCommands('macos', 'https://cognis.localhost');
    expect(script).toContain('brew tap cognisrun/tap');
    expect(script).toContain('brew install cognisrun/tap/cognis-executor');
    expect(script).toContain('brew services start cognisrun/tap/cognis-executor');
    expect(script).toContain("configure --controller-url 'wss://cognis.localhost/api/executor/ws'");
    expect(script).toContain('doctor --test-connection');
    expect(script).not.toContain('--token');
    expect(script).not.toContain('sudo');
  });
  it('keeps tokens out of scripts and container command arguments', () => {
    const docker = executorInstallCommands('docker', 'https://cognis.localhost');
    expect(docker).toContain('-e COGNIS_EXECUTOR_TOKEN');
    expect(docker).toContain('ghcr.io/cognisrun/cognis-executor:latest');
    const kubernetes = executorInstallCommands('kubernetes', 'https://cognis.localhost');
    expect(kubernetes).toContain('PersistentVolumeClaim');
    expect(kubernetes).toContain('automountServiceAccountToken: false');
    expect(kubernetes).toContain('--from-env-file=');
    expect(kubernetes).not.toContain('--from-literal=');
  });
  it('does not generate unusable insecure remote installs', () => {
    expect(() => executorInstallCommands('kubernetes', 'http://localhost:8080')).toThrow();
    expect(() => executorInstallCommands('docker', 'http://host.docker.internal:8080')).toThrow();
    expect(executorInstallCommands('docker', 'http://localhost:8080')).toContain('--network host');
    expect(() => executorWebsocketUrl('https://user:password@localhost')).toThrow();
    expect(executorWebsocketUrl('https://localhost/?token=private')).not.toContain('private');
  });
  it('does not treat an offline or stale executor record as connected', () => {
    const executor = {
      status: 'active', available: true, runtime_state: 'active', desired_config_version: 2,
      applied_config_version: 2, observed_tools: [{ name: 'read' }]
    } as unknown as ExecutorConfig;
    expect(executorReady(executor)).toBe(true);
    expect(executorReady({ ...executor, runtime_state: 'offline' })).toBe(false);
    expect(executorReady({ ...executor, applied_config_version: 1 })).toBe(false);
    expect(executorReady({ ...executor, observed_tools: [] })).toBe(false);
  });
});

describe('instance management opt-in', () => {
  it('grants every management tool and skill, and takes them back', () => {
    const skills = INSTANCE_MANAGEMENT_SKILLS.map((skill_id) => ({ skill_id }) as Skill);
    const form = createEmptyAgentForm();
    configureInstanceManagement(form, skills, true);
    expect(form.optInBuiltinTools).toEqual(INSTANCE_MANAGEMENT_TOOLS.map((tool) => tool.id));
    expect(form.selectedSkillIds).toEqual(INSTANCE_MANAGEMENT_SKILLS);
    expect(form.autoLoadSkillIds).toEqual(INSTANCE_MANAGEMENT_SKILLS);
    configureInstanceManagement(form, skills, false);
    expect(form.optInBuiltinTools).toEqual([]);
    expect(form.selectedSkillIds).toEqual([]);
  });
});
