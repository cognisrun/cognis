<script lang="ts">
  /** Name, time zone, language and the template the assistant starts from. */
  import { onMount } from 'svelte';
  import Sparkles from 'lucide-svelte/icons/sparkles';
  import Code from 'lucide-svelte/icons/code';
  import UserRound from 'lucide-svelte/icons/user-round';

  import { api, asApiError } from '$lib/api/client';
  import { managesCognis, setInstanceManagement } from '$lib/instance-management';
  import { mainAssistantId } from '$lib/stores/main-assistant';
  import { executorReady } from '$lib/onboarding';
  import { templateAgentId } from '$lib/packages';
  import Button from '$lib/components/ui/Button.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import { isLanguageTag, languageOptions } from '$lib/setup';
  import Switch from '$lib/components/ui/Switch.svelte';
  import type { Agent, PackagePlan, PackageSummary, SetupView, Skill } from '$lib/types/api';
  import ChoiceList, { type Choice } from './ChoiceList.svelte';
  import Group from './Group.svelte';
  import StepFooter from './StepFooter.svelte';

  let { view, onContinue, onBack, onNeedExecutor }: {
    view: SetupView;
    onContinue: () => Promise<void>;
    onBack: () => void;
    onNeedExecutor: () => void;
  } = $props();

  const KEEP = 'keep';
  let loading = $state(true);
  let busy = $state(false);
  let error = $state('');
  let templates = $state<PackageSummary[]>([]);
  let executorId = $state('');
  let main = $state<Agent | null>(null);
  let skills: Skill[] = [];
  let choice = $state(KEEP);
  let name = $state('Ari');
  let timezone = $state('');
  let language = $state('');
  let manage = $state(false);
  let managed = false;
  /** Kept across a retry, so an apply whose answer was lost does not make a second agent. */
  let plan: PackagePlan | null = null;

  const creating = $derived(choice !== KEEP);
  const choices = $derived<Choice[]>([
    ...(main ? [{ id: KEEP, title: `Keep ${main.display_name || main.name}`, detail: 'Your main assistant now', icon: UserRound }] : []),
    ...templates.map((template) => ({
      id: template.id, title: template.name, detail: template.summary,
      icon: template.id === 'cognis.coding-agent' ? Code : Sparkles,
    })),
  ]);

  async function load(): Promise<void> {
    const [packages, executors, skillList] = await Promise.all([api.packages.list(), api.executor.list(), api.skills.list()]);
    skills = skillList;
    templates = packages.filter((item) => item.template).sort((a, b) => a.id.localeCompare(b.id));
    executorId = executors.find(executorReady)?.executor_id ?? '';
    if (view.main_assistant) {
      main = await api.agents.detail(view.main_assistant.agent_id);
      managed = manage = managesCognis(main);
      name = main.display_name || main.name;
    } else {
      choice = templates.find((item) => item.id === 'cognis.assistant')?.id ?? templates[0]?.id ?? KEEP;
    }
    timezone = view.state.timezone ?? Intl.DateTimeFormat().resolvedOptions().timeZone;
    const stored = view.state.language;
    language = stored && isLanguageTag(stored) ? stored : (navigator.language.split('-')[0] || 'en');
  }

  async function createAgent(): Promise<Agent> {
    plan ??= await api.packages.createPlan({
      package_id: choice, action: 'configure', config: { name: name.trim(), executor_id: executorId, memory: true },
    });
    const result = await api.packages.applyPlan(plan.plan_id, plan.plan_hash);
    if (result.status !== 'applied' || !result.configuration_id) {
      plan = null;
      throw new Error(result.operation_results.find((item) => item.error)?.error ?? 'The assistant could not be created.');
    }
    const agentId = templateAgentId(await api.packages.configuration(result.configuration_id));
    if (!agentId) throw new Error('The template made no agent.');
    return api.agents.detail(agentId);
  }

  async function submit(): Promise<void> {
    busy = true; error = '';
    try {
      let agent = main;
      if (creating) {
        agent = await createAgent();
        main = agent;
        choice = KEEP;
        plan = null;
      }
      if (!agent) throw new Error('Choose a template.');
      if (manage !== managed) {
        await setInstanceManagement(agent, skills, manage);
        managed = manage;
      }
      await api.setup.update({
        action: 'step', step: 'starters', agent_id: agent.agent_id,
        timezone: timezone.trim() || null, language: language || null,
      });
      mainAssistantId.set(agent.agent_id);
      await onContinue();
    } catch (caught) { error = asApiError(caught).message; }
    finally { busy = false; }
  }

  onMount(() => {
    void load().catch((caught) => { error = asApiError(caught).message; }).finally(() => { loading = false; });
  });
</script>

<p class="text-xs text-muted">Step 3 of 5</p>
<h1 class="mt-1 text-2xl font-semibold text-strong" tabindex="-1">Your assistant</h1>
<p class="mt-2 text-sm text-secondary">You can change all of this later in the assistant's settings, or ask the assistant to change it.</p>

{#if loading}
  <p class="mt-6 text-sm text-muted" role="status">Loading templates…</p>
{:else}
  <div class="mt-6 space-y-6">
    <ChoiceList label="Kind of assistant" heading="Kind" {choices} selected={[choice]} disabled={busy}
      footnote={creating ? 'Both start with the proven setup: memory, safety rules for a chat you attend, and an idle pass that tidies memory.' : ''}
      onchange={([next]) => { choice = next; plan = null; error = ''; if (creating && main && name === (main.display_name || main.name)) name = 'Ari'; }} />
    <Group>
      {#if creating}
        <li class="flex items-center gap-3 px-4 py-2"><label for="setup-name" class="w-24 shrink-0 text-sm">Name</label><Input id="setup-name" bind:value={name} maxlength={80} disabled={busy} oninput={() => { plan = null; }} /></li>
      {/if}
      <li class="flex items-center gap-3 px-4 py-2"><label for="setup-timezone" class="w-24 shrink-0 text-sm">Time zone</label><Input id="setup-timezone" bind:value={timezone} disabled={busy} /></li>
      <li class="flex items-center gap-3 px-4 py-2"><label for="setup-language" class="w-24 shrink-0 text-sm">Language</label><select id="setup-language" class="min-h-[44px] w-full rounded-xl border border-control-border bg-inset px-3 text-sm" bind:value={language} disabled={busy}>
          {#each languageOptions(language) as option (option.tag)}<option value={option.tag}>{option.name}</option>{/each}
        </select></li>
    </Group>
    <Group footnote="It can then change agents, models, connections and settings for you, within what your account may do. Off: you do that in Settings.">
      <li>
        <div class="flex min-h-[52px] items-center gap-3 px-4 py-2">
          <label for="setup-manage" class="flex-1 text-sm">Let my assistant manage Cognis</label>
          <Switch id="setup-manage" checked={manage} disabled={busy} onchange={(next) => { manage = next; }} />
        </div>
      </li>
    </Group>
    {#if creating && !executorId}
      <p role="alert" class="text-sm text-warning">The assistant needs an executor. <Button variant="link" size="inline" onclick={onNeedExecutor}>Connect one</Button></p>
    {/if}
    {#if error}<p role="alert" class="text-sm text-danger">{error}</p>{/if}
  </div>
{/if}

<StepFooter label={busy ? 'Saving…' : 'Continue'} disabled={loading || busy || (creating && (!name.trim() || !executorId))} onprimary={() => void submit()} secondary="Back" onsecondary={onBack} />
