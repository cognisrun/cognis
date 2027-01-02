<script lang="ts">
  /** Where the assistant works: an isolated pod or container first, then the person's own computer. */
  import { onMount } from 'svelte';
  import Boxes from 'lucide-svelte/icons/boxes';
  import Container from 'lucide-svelte/icons/container';
  import Laptop from 'lucide-svelte/icons/laptop';

  import { api, asApiError } from '$lib/api/client';
  import { executorInstallCommands, executorReady } from '$lib/onboarding';
  import { checkState } from '$lib/setup';
  import Button from '$lib/components/ui/Button.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import type { DoctorReport, ExecutorConfig } from '$lib/types/api';
  import ChoiceList, { type Choice } from './ChoiceList.svelte';
  import CheckRow from './CheckRow.svelte';
  import Group from './Group.svelte';
  import StepFooter from './StepFooter.svelte';

  let { onContinue, onBack }: { onContinue: () => void; onBack: () => void } = $props();

  type Platform = 'kubernetes' | 'docker' | 'macos';
  const CHOICES: Choice[] = [
    { id: 'kubernetes', title: 'Kubernetes pod', detail: 'Isolated · runs next to Cognis', icon: Boxes, badge: 'Recommended' },
    { id: 'docker', title: 'Docker container', detail: 'Isolated · on any computer with Docker', icon: Container },
    { id: 'macos', title: 'A Mac', detail: 'Your own files and apps · less isolated', icon: Laptop },
  ];
  const NAMES: Record<Platform, string> = { kubernetes: 'Kubernetes pod', docker: 'Docker', macos: 'Mac' };

  let executors = $state<ExecutorConfig[]>([]);
  let loading = $state(true);
  let platform = $state<Platform>('kubernetes');
  let origin = $state('');
  let token = $state('');
  let createdId = $state('');
  let adding = $state(false);
  let busy = $state(false);
  let checking = $state(false);
  let error = $state('');
  let notice = $state('');
  let report = $state<DoctorReport | null>(null);
  let polling = false;

  const ready = $derived(executors.filter(executorReady));
  const installing = $derived(adding || (!loading && !ready.length));
  const checks = $derived(report?.checks.filter((check) => check.group === 'executors'
    && ready.some((executor) => executor.executor_id === check.subject?.executor_id)) ?? []);
  const commands = $derived.by(() => {
    if (!origin) return '';
    try { return executorInstallCommands(platform, origin); } catch { return ''; }
  });

  async function check(): Promise<void> {
    checking = true; error = '';
    try { report = await api.doctor.run(); }
    catch (caught) { error = asApiError(caught).message; }
    finally { checking = false; }
  }

  async function refresh(): Promise<void> {
    if (polling) return;
    polling = true;
    try {
      executors = await api.executor.list();
      if (createdId && ready.some((executor) => executor.executor_id === createdId)) {
        token = ''; createdId = ''; adding = false;
        void check();
      }
    } catch (caught) { error = asApiError(caught).message; }
    finally { polling = false; }
  }

  async function prepare(): Promise<void> {
    busy = true; error = '';
    try {
      if (!createdId) {
        createdId = (await api.executor.create({
          name: NAMES[platform], executor_type: 'websocket', shared: false,
          enabled_tool_groups: ['filesystem', 'shell', 'browser'],
        })).executor_id;
      }
      token = (await api.executor.generateToken(createdId)).token;
    } catch (caught) { error = asApiError(caught).message; }
    finally { busy = false; }
  }

  async function copy(value: string, label: string): Promise<void> {
    try { await navigator.clipboard.writeText(value); notice = `${label} copied.`; }
    catch { error = 'Clipboard unavailable. Select and copy the text.'; }
  }

  onMount(() => {
    origin = window.location.origin;
    void refresh().then(async () => { report = await api.doctor.latest().catch(() => null); }).finally(() => { loading = false; });
    const timer = setInterval(() => { if (createdId && !document.hidden) void refresh(); }, 3000);
    return () => clearInterval(timer);
  });
</script>

<p class="text-xs text-muted">Step 2 of 5</p>
<h1 class="mt-1 text-2xl font-semibold text-strong" tabindex="-1">Where your assistant works</h1>
<p class="mt-2 text-sm text-secondary">The executor runs commands, files and the browser. An isolated one keeps mistakes away from your own files.</p>

{#if loading}
  <p class="mt-6 text-sm text-muted" role="status">Looking for your executors…</p>
{:else}
  <div class="mt-6 space-y-6">
    {#if ready.length}
      <Group heading="Connected">
        {#each ready as executor (executor.executor_id)}
          <CheckRow title={executor.name} tone="success" status="Connected" />
        {/each}
        {#each checks as item (item.check_id)}
          {@const state = checkState(item)}
          <CheckRow title={item.label} tone={state.tone} status={state.text} />
        {/each}
        {#if checking}<CheckRow title="Self-test" tone="running" status="Checking…" />{/if}
      </Group>
      <div class="flex flex-wrap gap-2">
        <Button variant="secondary" disabled={checking} onclick={() => void check()}>{checks.length ? 'Check again' : 'Run the self-test'}</Button>
        {#if !adding}<Button variant="ghost" onclick={() => { adding = true; }}>Connect another</Button>{/if}
      </div>
    {/if}

    {#if installing}
      <ChoiceList label="Kind of executor" choices={CHOICES} selected={[platform]} disabled={!!token}
        onchange={([next]) => { platform = next as Platform; error = ''; }} />
      <Group heading="Install">
        <li class="space-y-3 px-4 py-4">
          {#if !token}
            <p class="text-sm text-secondary">Cognis makes a connection code and the commands that use it.</p>
            <Button variant="secondary" disabled={busy} onclick={() => void prepare()}>{busy ? 'Preparing…' : 'Get the commands'}</Button>
          {:else}
            {#if commands}
              <pre class="max-h-48 overflow-auto rounded-xl bg-inset p-3 text-xs text-secondary">{commands}</pre>
              <Button variant="secondary" onclick={() => void copy(commands, 'Commands')}>Copy commands</Button>
            {:else}
              <p role="alert" class="text-sm text-warning">This needs an HTTPS address of Cognis; set it below.</p>
            {/if}
            <p class="text-sm text-secondary">Paste the connection code when asked.</p>
            <div class="flex gap-2">
              <Input type="password" aria-label="Connection code" value={token} readonly />
              <Button variant="secondary" class="shrink-0" onclick={() => void copy(token, 'Code')}>Copy code</Button>
            </div>
            <p class="text-sm text-muted" role="status">Waiting for it to connect…</p>
          {/if}
        </li>
      </Group>
      <details class="px-4 text-sm">
        <summary class="cursor-pointer text-muted">Address and help</summary>
        <label class="mt-3 block space-y-1.5">Address of Cognis<Input bind:value={origin} /></label>
        <a class="mt-2 inline-block text-accent underline" href="/docs/executors">Installation help</a>
      </details>
    {/if}
    {#if error}<p role="alert" class="text-sm text-danger">{error}</p>{/if}
    {#if notice}<p role="status" class="text-xs text-muted">{notice}</p>{/if}
  </div>
{/if}

<StepFooter label="Continue" disabled={loading || !ready.length} onprimary={onContinue} secondary="Back" onsecondary={onBack} />
