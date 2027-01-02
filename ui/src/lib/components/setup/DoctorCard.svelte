<script lang="ts">
  /** Doctor: the last real check of models, executors, services and apps, and Fix it on failures. */
  import { onMount } from 'svelte';
  import { api, asApiError } from '$lib/api/client';
  import { checkState } from '$lib/setup';
  import { confirmAction } from '$lib/stores/confirm';
  import Button from '$lib/components/ui/Button.svelte';
  import NoticeFixActions from '$lib/components/agent-fix/NoticeFixActions.svelte';
  import type { DoctorCheck, DoctorReport } from '$lib/types/api';
  import CheckRow from './CheckRow.svelte';
  import Group from './Group.svelte';

  const GROUPS: { id: DoctorCheck['group']; label: string }[] = [
    { id: 'models', label: 'Models' },
    { id: 'executors', label: 'Executors' },
    { id: 'apps', label: 'Apps' },
    { id: 'services', label: 'Services' },
    { id: 'memory', label: 'Memory' },
  ];

  let report = $state<DoctorReport | null>(null);
  let occurrences = $state<Record<string, number>>({});
  let loading = $state(true);
  let running = $state(false);
  let error = $state('');
  /** The executor being removed, so its row cannot be tapped twice. */
  let removing = $state('');

  /** The stored report links each failure to its notice; Fix it needs the notice's occurrence. */
  async function load(): Promise<void> {
    try {
      report = await api.doctor.latest();
    } catch (caught) {
      if (asApiError(caught).status !== 404) throw caught;
      return;
    }
    const notices = await api.inbox.list({ limit: 100 });
    occurrences = Object.fromEntries(notices.items.map((item) => [item.notification_id, item.occurrence ?? 1]));
  }

  async function run(): Promise<void> {
    running = true; error = '';
    try { await api.doctor.run(); await load(); }
    catch (caught) { error = asApiError(caught).message; }
    finally { running = false; }
  }

  /** An executor that never connected holds nothing: removing it only drops its connection code. */
  async function remove(check: DoctorCheck): Promise<void> {
    const executorId = check.subject?.executor_id;
    if (!executorId || removing) return;
    const confirmed = await confirmAction({
      title: `Remove ${check.label}?`,
      message: 'It never connected. Its connection code stops working.',
      confirmLabel: 'Remove',
    });
    if (!confirmed || !report) return;
    removing = executorId;
    error = '';
    try {
      await api.executor.delete(executorId);
      report = { ...report, checks: report.checks.filter((item) => item.check_id !== check.check_id) };
    } catch (caught) { error = asApiError(caught).message; }
    finally { removing = ''; }
  }

  onMount(() => {
    void load().catch((caught) => { error = asApiError(caught).message; }).finally(() => { loading = false; });
  });
</script>

<section class="space-y-4" aria-labelledby="doctor-heading">
  <div class="flex flex-wrap items-end justify-between gap-3 px-4">
    <div>
      <h2 id="doctor-heading" class="text-lg font-semibold text-strong">Doctor</h2>
      <p class="text-sm text-secondary">
        Checks that everything works, with real calls.{#if report?.finished_at}{' '}Last run {new Date(report.finished_at).toLocaleString()}.{/if}
      </p>
    </div>
    <Button disabled={running || loading} onclick={() => void run()}>{running ? 'Checking…' : report ? 'Check again' : 'Run Doctor'}</Button>
  </div>
  {#if error}<p role="alert" class="px-4 text-sm text-danger">{error}</p>{/if}
  {#if loading}
    <p role="status" class="px-4 text-sm text-muted">Loading the last check…</p>
  {:else if report}
    {#each GROUPS as group (group.id)}
      {@const checks = report.checks.filter((check) => check.group === group.id)}
      {#if checks.length}
        <Group heading={group.label}>
          {#each checks as check (check.check_id)}
            {@const state = checkState(check)}
            {#snippet fix()}
              {#if check.code === 'never_connected'}
                <Button variant="danger" size="sm" disabled={removing !== ''} onclick={() => void remove(check)}>{removing === check.subject?.executor_id ? 'Removing…' : 'Remove'}</Button>
              {:else if check.notification_id && occurrences[check.notification_id]}
                <div class="w-full"><NoticeFixActions notificationId={check.notification_id} occurrence={occurrences[check.notification_id]} title={check.label} /></div>
              {/if}
            {/snippet}
            <CheckRow title={check.label} detail={check.model?.split('/').pop() ?? ''} tone={state.tone} status={state.text} action={fix} />
          {/each}
        </Group>
      {/if}
    {/each}
  {/if}
</section>
