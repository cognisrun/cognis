<script lang="ts">
  import { beforeNavigate, goto } from '$app/navigation';
  import { onMount } from 'svelte';
  import { page } from '$app/state';
  import {
    applyNewAgentMemoryDefault,
    createEmptyAgentForm,
    defaultSystemPrompt,
    formStateToEffectiveToolsPreviewPayload,
    type AgentFormState
  } from '$lib/agents';
  import { api, asApiError } from '$lib/api/client';
  import { createEffectiveToolsPreviewScheduler } from '$lib/effective-tools-preview';
  import { templateAgentId } from '$lib/packages';
  import AgentForm from '$lib/components/agents/AgentForm.svelte';
  import LoadingState from '$lib/components/LoadingState.svelte';
  import PlanFlow from '$lib/components/packages/PlanFlow.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import { installBeforeUnloadGuard, blockNavigationIfDirty } from '$lib/navigation/unsaved';
  import { addToast } from '$lib/stores/toasts';
  import Button from '$lib/components/ui/Button.svelte';
  import type { Agent, CredentialMetadata, EffectiveToolItem, EffectiveToolsResponse, ExecutorConfig, IntarisMCPServer, KnowledgebaseModel, LLMProvider, MemoryBackendDescriptor, PackageDetail, PackagePlanResult, PackageSummary, SecretMetadata, Skill, Workflow } from '$lib/types/api';

  let loading = $state(true);
  let error = $state('');
  let templates = $state.raw<PackageSummary[]>([]);
  let chosen = $state.raw<PackageDetail | null>(null);
  let choosing = $state('');
  let blank = $state(false);
  let blankLoaded = $state(false);
  let saving = $state(false);
  let tools = $state<EffectiveToolItem[]>([]);
  let workflows = $state<Workflow[]>([]);
  let providers = $state<LLMProvider[]>([]);
  let memoryBackends = $state<MemoryBackendDescriptor[]>([]);
  let executors = $state<ExecutorConfig[]>([]);
  let secrets = $state<SecretMetadata[]>([]);
  let credentials = $state<CredentialMetadata[]>([]);
  let knowledgebases = $state<KnowledgebaseModel[]>([]);
  let skills = $state<Skill[]>([]);
  let intarisMcpServers = $state<IntarisMCPServer[]>([]);
  let agents = $state<Agent[]>([]);
  let form: AgentFormState = $state(createEmptyAgentForm());
  let initialSnapshot = '';

  const preview = createEffectiveToolsPreviewScheduler({
    fetch: (payload: Record<string, unknown>, signal: AbortSignal) =>
      api.agents.previewEffectiveTools(payload, { signal }),
    onResult: (result: EffectiveToolsResponse) => {
      tools = result.configured_state.tools;
    },
  });

  function isDirty(): boolean {
    return blankLoaded && JSON.stringify($state.snapshot(form)) !== initialSnapshot;
  }

  beforeNavigate((navigation) => {
    if (saving) return;
    blockNavigationIfDirty(navigation, isDirty);
  });

  async function choose(packageId: string): Promise<void> {
    if (choosing) return;
    choosing = packageId;
    error = '';
    try {
      chosen = await api.packages.detail(packageId);
    } catch (caught) {
      error = asApiError(caught).message;
    } finally {
      choosing = '';
    }
  }

  async function madeAgent(result: PackagePlanResult): Promise<void> {
    if (result.status !== 'applied' || !result.configuration_id) return;
    const agentId = templateAgentId(await api.packages.configuration(result.configuration_id));
    addToast('Agent created.', 'success');
    await goto(agentId ? `/agents/${agentId}` : '/agents');
  }

  async function loadTemplates(): Promise<void> {
    loading = true;
    try {
      templates = (await api.packages.list()).filter((item) => item.template);
      const wanted = page.url.searchParams.get('template');
      const packageId = wanted;
      if (packageId && templates.some((item) => item.id === packageId)) await choose(packageId);
    } catch (caught) {
      error = asApiError(caught).message;
    } finally {
      loading = false;
    }
  }

  async function openBlank(): Promise<void> {
    blank = true;
    if (blankLoaded) return;
    loading = true;
    try {
      const [, loadedWorkflows] = await Promise.all([api.tools.list(), api.workflows.listAll()]);
      workflows = loadedWorkflows;
      // These are non-critical — load gracefully
      try { secrets = await api.secrets.list(); } catch { secrets = []; }
      try { credentials = await api.credentials.list(); } catch { credentials = []; }
      try { knowledgebases = await api.knowledgebases.list(); } catch { knowledgebases = []; }
      try { skills = await api.skills.list(); } catch { skills = []; }
      try { executors = await api.executor.list(); } catch { executors = []; }
      try { providers = (await api.llmProviders.list()).items; } catch { providers = []; }
      try {
        const memory = await api.agents.memoryBackends();
        memoryBackends = memory.items;
        applyNewAgentMemoryDefault(form, memoryBackends, memory.new_agent_default);
      } catch { memoryBackends = []; }
      try { intarisMcpServers = await api.tools.intarisMcpServers(); } catch { intarisMcpServers = []; }
      try { agents = await api.agents.listAll(); } catch { agents = []; }
      form.systemPrompt = defaultSystemPrompt('');
      const fullCatalogPayload = formStateToEffectiveToolsPreviewPayload({
        ...form, disabledTools: [], disabledCategories: [], disabledMcpServers: [],
      });
      preview.prime(fullCatalogPayload);
      tools = (await api.agents.previewEffectiveTools(fullCatalogPayload)).configured_state.tools;
      initialSnapshot = JSON.stringify($state.snapshot(form));
      blankLoaded = true;
    } catch (caught) {
      error = asApiError(caught).message;
    } finally {
      loading = false;
    }
  }

  async function saveAgent(payload: Record<string, unknown>): Promise<void> {
    saving = true;
    error = '';
    try {
      const agent = await api.agents.create(payload);
      addToast('Agent created.', 'success');
      await goto(`/agents/${agent.agent_id}`);
    } catch (caught) {
      error = asApiError(caught).message;
      addToast(error, 'error', 4_000, 'Unable to create agent');
    } finally {
      saving = false;
    }
  }

  onMount(() => {
    const cleanup = installBeforeUnloadGuard(isDirty);
    void loadTemplates();
    return () => {
      cleanup();
      preview.dispose();
    };
  });

  $effect(() => {
    if (!blankLoaded) return;
    // The full tool catalog without disabled filters, so unchecked tools stay visible.
    preview.schedule(formStateToEffectiveToolsPreviewPayload({
      ...form, disabledTools: [], disabledCategories: [], disabledMcpServers: [],
    }));
  });
</script>

<svelte:head>
  <title>New Agent · Cognis</title>
</svelte:head>

{#if loading}
  <LoadingState label="Preparing agent editor" description="Loading templates and options." />
{:else}
  <section class="mx-auto max-w-3xl space-y-5" data-testid="agent-new">
    <div class="space-y-3">
      <Button size="sm" variant="secondary" onclick={() => goto('/agents')}>Back to agents</Button>
      <h1 class="text-2xl font-semibold text-strong">New agent</h1>
    </div>

    {#if chosen}
      <Card class="space-y-4 p-5">
        <div class="flex items-start justify-between gap-3">
          <div class="min-w-0">
            <h2 class="text-lg font-semibold text-strong">{chosen.name}</h2>
            <p class="mt-1 text-sm text-secondary">{chosen.summary}</p>
          </div>
          <Button variant="ghost" size="sm" onclick={() => { chosen = null; }}>Choose another</Button>
        </div>
        <PlanFlow kind="setup" detail={chosen} onClose={() => { chosen = null; }} onApplied={(result) => void madeAgent(result)} />
      </Card>
    {:else if blank}
      <AgentForm mode="create" bind:form {tools} {workflows} {providers} {memoryBackends} {executors} {secrets} {credentials} {knowledgebases} {skills} {intarisMcpServers} {agents} {saving} {error} onSave={saveAgent} />
    {:else}
      <p class="text-sm text-secondary">Start from a template: it sets the model grades, skills and hooks for the job. You change anything later; the template's updates keep what you changed.</p>
      <div class="grid gap-3 md:grid-cols-2" data-testid="agent-templates">
        {#each templates as template (template.id)}
          <Card class="flex flex-col gap-3 p-5">
            <div class="min-w-0 flex-1">
              <h2 class="text-base font-semibold text-strong">{template.name}</h2>
              <p class="mt-1 text-sm text-secondary">{template.summary}</p>
            </div>
            <div>
              <Button variant="secondary" size="sm" disabled={choosing !== ''} onclick={() => void choose(template.id)}>
                {choosing === template.id ? 'Opening…' : 'Set up'}
              </Button>
            </div>
          </Card>
        {/each}
      </div>
      {#if error}<p role="alert" class="text-sm text-danger">{error}</p>{/if}
      <Button variant="link" size="inline" onclick={() => void openBlank()}>Start from a blank agent instead</Button>
    {/if}
  </section>
{/if}
