<script lang="ts">
  /**
   * Setup, full screen: five steps with progress kept on the server, so it resumes on any device and
   * can be run again. Every action here is also in the assistant's `cognis_setup` tool.
   */
  import { onMount, tick } from 'svelte';
  import { goto } from '$app/navigation';
  import Check from 'lucide-svelte/icons/check';

  import { api, asApiError } from '$lib/api/client';
  import { SETUP_STEPS } from '$lib/setup';
  import { auth } from '$lib/stores/auth';
  import LoadingState from '$lib/components/LoadingState.svelte';
  import ToastViewport from '$lib/components/ToastViewport.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import type { SetupStep, SetupView } from '$lib/types/api';
  import StepModels from './StepModels.svelte';
  import StepExecutor from './StepExecutor.svelte';
  import StepAssistant from './StepAssistant.svelte';
  import StepStarters from './StepStarters.svelte';
  import StepFooter from './StepFooter.svelte';

  /** `restart`: the person asked to run setup again. */
  let { restart = false }: { restart?: boolean } = $props();

  let view = $state<SetupView | null>(null);
  let step = $state<SetupStep>('models');
  let error = $state('');
  let main = $state<HTMLElement>();
  /** Set while a step sent the person to another one and wants them back. */
  let returnTo: SetupStep | null = null;

  const isAdmin = $derived($auth.user?.role === 'admin');
  const index = $derived(SETUP_STEPS.findIndex((item) => item.id === step));
  const finished = $derived(view?.state.status === 'completed');

  async function show(next: SetupStep): Promise<void> {
    step = next;
    await tick();
    main?.scrollTo({ top: 0 });
    main?.querySelector<HTMLElement>('h1')?.focus({ preventScroll: true });
  }

  async function go(next: SetupStep): Promise<void> {
    error = '';
    try {
      view = await api.setup.update({ action: 'step', step: next });
      await show(next);
    } catch (caught) { error = asApiError(caught).message; }
  }

  const back = () => void go(SETUP_STEPS[Math.max(0, index - 1)].id);
  function forward(): void {
    const next = returnTo ?? SETUP_STEPS[index + 1].id;
    returnTo = null;
    void go(next);
  }
  function needExecutor(): void {
    returnTo = step;
    void go('executor');
  }

  async function close(): Promise<void> {
    error = '';
    try {
      // Closing an unfinished run stops offering it; a finished one stays finished.
      if (view?.state.status === 'in_progress' || view?.state.status === 'pending') {
        await api.setup.update({ action: 'dismiss' });
      }
      await goto('/');
    } catch (caught) { error = asApiError(caught).message; }
  }

  async function load(): Promise<void> {
    let current = await api.setup.get();
    if (restart || current.state.status === 'pending' || current.state.status === 'dismissed') {
      current = await api.setup.update({ action: 'start' });
      if (restart) await goto('/setup', { replaceState: true, keepFocus: true });
    }
    view = current;
    step = current.state.status === 'completed' ? 'chat' : current.state.current_step ?? 'models';
  }

  async function again(): Promise<void> {
    error = '';
    try {
      view = await api.setup.update({ action: 'start' });
      await show('models');
    } catch (caught) { error = asApiError(caught).message; }
  }

  async function openChat(conversationId: string): Promise<void> {
    await goto(`/chat/${encodeURIComponent(conversationId)}`);
  }

  onMount(() => {
    void load().catch((caught) => { error = asApiError(caught).message; });
  });
</script>

<ToastViewport />
<div class="flex h-[var(--app-viewport-height,100dvh)] w-full bg-canvas pt-[var(--app-safe-area-top,0px)] text-foreground">
  <nav class="hidden w-64 shrink-0 border-r border-separator bg-surface p-4 md:block" aria-label="Setup steps">
    <p class="px-2 pb-4 pt-1 text-base font-semibold text-strong">Set up Cognis</p>
    <ol class="space-y-1">
      {#each SETUP_STEPS as item, position (item.id)}
        {@const done = finished || position < index}
        <li aria-current={item.id === step ? 'step' : undefined} class="flex min-h-[40px] items-center gap-3 rounded-xl px-2 text-sm {item.id === step ? 'bg-accent-subtle text-strong' : done ? 'text-foreground' : 'text-muted'}">
          <span class="flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-xs {done && item.id !== step ? 'bg-success-subtle text-success' : 'border border-control-border'}" aria-hidden="true">
            {#if done && item.id !== step}<Check class="h-3.5 w-3.5" />{:else}{position + 1}{/if}
          </span>
          {item.label}
        </li>
      {/each}
    </ol>
    <Button variant="ghost" class="mt-6" onclick={() => void close()}>Close</Button>
  </nav>

  <main bind:this={main} class="min-w-0 flex-1 overflow-y-auto">
    <div class="mx-auto flex min-h-full w-full max-w-2xl flex-col px-4 pt-3 md:px-8 md:pt-10">
      <header class="mb-6 md:hidden">
        <div class="flex items-center justify-between">
          <Button variant="ghost" size="sm" class="-ml-3" onclick={() => void close()}>Close</Button>
          <span class="text-xs text-muted">{index + 1} of {SETUP_STEPS.length}</span>
        </div>
        <div class="mt-1 flex gap-1" aria-hidden="true">
          {#each SETUP_STEPS as item, position (item.id)}
            <span class="h-1 flex-1 rounded-full {position <= index ? 'bg-accent' : 'bg-separator'}"></span>
          {/each}
        </div>
      </header>

      <div class="flex-1 pb-4">
        {#if error}<p role="alert" class="mb-4 text-sm text-danger">{error}</p>{/if}
        {#if !view}
          {#if !error}<LoadingState label="Preparing setup" description="Loading where you left off." />{/if}
        {:else if step === 'models'}
          <StepModels {isAdmin} onContinue={forward} onNeedExecutor={needExecutor} />
        {:else if step === 'executor'}
          <StepExecutor onContinue={forward} onBack={back} />
        {:else if step === 'assistant'}
          <StepAssistant {view} onContinue={async () => { view = await api.setup.get(); await show('starters'); }} onBack={back} onNeedExecutor={needExecutor} />
        {:else if step === 'starters'}
          <StepStarters {view} onStarted={openChat} onBack={back} />
        {:else}
          {@const chat = view.state.kickoff_conversation_id}
          <p class="text-xs text-muted">Step 5 of 5</p>
          {#if chat}
            <h1 class="mt-1 text-2xl font-semibold text-strong" tabindex="-1">{view.main_assistant ? `Meet ${view.main_assistant.name}` : 'You are set up'}</h1>
            <p class="mt-2 text-sm text-secondary">The rest of the setup continues in your chat. Settings → Setup checks that everything works and runs these steps again.</p>
            <Button variant="secondary" class="mt-6" onclick={() => void again()}>Run setup again</Button>
            <StepFooter label="Open the chat" onprimary={() => void openChat(chat)} />
          {:else}
            <h1 class="mt-1 text-2xl font-semibold text-strong" tabindex="-1">First chat</h1>
            <p class="mt-2 text-sm text-secondary">{finished ? 'Setup is finished.' : 'Choose what to start with, then your assistant takes over.'}</p>
            {#if finished}
              <Button variant="secondary" class="mt-6" onclick={() => void again()}>Run setup again</Button>
              <StepFooter label="Go to the dashboard" onprimary={() => void goto('/')} />
            {:else}
              <StepFooter label="Choose" onprimary={() => void go('starters')} />
            {/if}
          {/if}
        {/if}
      </div>
    </div>
  </main>
</div>
