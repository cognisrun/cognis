<script lang="ts">
  /** Settings → Setup: the main assistant, running setup again and Doctor. */
  import { onMount } from 'svelte';
  import { goto } from '$app/navigation';
  import { api, asApiError } from '$lib/api/client';
  import { auth } from '$lib/stores/auth';
  import { managesCognis, setInstanceManagement } from '$lib/instance-management';
  import { mainAssistantId } from '$lib/stores/main-assistant';
  import Button from '$lib/components/ui/Button.svelte';
  import Switch from '$lib/components/ui/Switch.svelte';
  import type { Agent, Skill } from '$lib/types/api';
  import DoctorCard from './DoctorCard.svelte';
  import Group from './Group.svelte';

  let agents = $state<Agent[]>([]);
  let mainId = $state('');
  let busy = $state(false);
  let error = $state('');
  let skills: Skill[] = [];
  /** The main assistant with its tools; null while they are read. */
  let main = $state<Agent | null>(null);
  let manage = $state(false);

  async function readMain(agentId: string): Promise<void> {
    main = null;
    if (!agentId) return;
    const detail = await api.agents.detail(agentId);
    if (agentId !== mainId) return;
    main = detail;
    manage = managesCognis(detail);
  }

  async function setManage(enabled: boolean): Promise<void> {
    const agent = main;
    if (!agent) return;
    busy = true; error = '';
    manage = enabled;
    try {
      await setInstanceManagement(agent, skills, enabled);
      await readMain(agent.agent_id);
    } catch (caught) { manage = !enabled; error = asApiError(caught).message; }
    finally { busy = false; }
  }

  async function load(): Promise<void> {
    const [view, all, skillList] = await Promise.all([api.setup.get(), api.agents.listAll(), api.skills.list()]);
    skills = skillList;
    const email = auth.getSnapshot().user?.email;
    agents = all.filter((agent) => agent.owner_email === email && agent.agent_type === 'primary' && agent.status === 'active');
    mainId = view.main_assistant?.agent_id ?? '';
    await readMain(mainId);
  }

  async function choose(agentId: string): Promise<void> {
    busy = true; error = '';
    const previous = mainId;
    mainId = agentId;
    try {
      await api.setup.update({ action: 'update', agent_id: agentId });
      mainAssistantId.set(agentId);
      await readMain(agentId);
    }
    catch (caught) { mainId = previous; error = asApiError(caught).message; }
    finally { busy = false; }
  }

  onMount(() => { void load().catch((caught) => { error = asApiError(caught).message; }); });
</script>

<div class="mx-auto w-full max-w-2xl space-y-8">
  <div class="space-y-3">
    <Group footnote="It comes first in the dock, and Fix it asks it.">
      <li class="flex flex-wrap items-center justify-between gap-2 px-4 py-2">
        <label for="main-assistant" class="text-sm">Main assistant</label>
        <select id="main-assistant" class="min-h-[44px] max-w-full rounded-xl border border-control-border bg-inset px-3 text-sm" value={mainId} disabled={busy || !agents.length}
          onchange={(event) => void choose(event.currentTarget.value)}>
          {#if !agents.length}<option value="">No assistant yet</option>{/if}
          {#each agents as agent (agent.agent_id)}<option value={agent.agent_id}>{agent.display_name || agent.name}</option>{/each}
        </select>
      </li>
    </Group>
    <Group footnote="It can then change agents, models, connections and settings for you, within what your account may do. Off: you do that here.">
      <li class="flex min-h-[52px] items-center gap-3 px-4 py-2">
        <label for="settings-manage" class="flex-1 text-sm">Let my assistant manage Cognis</label>
        <Switch id="settings-manage" checked={manage} disabled={busy || !main} onchange={(next) => void setManage(next)} />
      </li>
    </Group>
    {#if error}<p role="alert" class="px-4 text-sm text-danger">{error}</p>{/if}
    <div class="px-4"><Button variant="secondary" onclick={() => void goto('/setup?run=1')}>Run setup again</Button></div>
  </div>
  <DoctorCard />
</div>
