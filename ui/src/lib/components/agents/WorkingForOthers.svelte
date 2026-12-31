<script lang="ts">
  /** Where the agent runs when it works for somebody else: one choice per audience. */
  import Card from '$lib/components/ui/Card.svelte';
  import Select from '$lib/components/ui/Select.svelte';
  import {
    ruleChoice,
    ruleNote,
    ruleOptions,
    SAME_AS_USUAL,
    type ExecutorAudience,
    type ExecutorRuleChoices
  } from '$lib/executor-rules';
  import { federationAvailable } from '$lib/federation';
  import type { ExecutorConfig } from '$lib/types/api';

  let {
    rules,
    choices = $bindable(),
    executors
  }: {
    rules: unknown[];
    choices: ExecutorRuleChoices;
    executors: ExecutorConfig[];
  } = $props();

  const titleId = $props.id();
  const audiences: { id: ExecutorAudience; label: string; detail: string }[] = [
    { id: 'shared', label: 'People it is shared with', detail: 'On this Cognis, using your executors' },
    { id: 'federated', label: 'People and programs elsewhere', detail: 'On other instances, or with an access key' },
    { id: 'contacts', label: 'Contacts', detail: 'Whom it writes to for you in a channel' }
  ];

  // Without federation nobody on another instance can use an agent. A rule that was made before stays visible.
  const shown = $derived(audiences.filter(({ id }) =>
    id !== 'federated' || $federationAvailable || ruleChoice(rules, id) !== SAME_AS_USUAL));

  function choose(audience: ExecutorAudience, choice: string): void {
    const next = { ...choices };
    if (choice === ruleChoice(rules, audience)) delete next[audience];
    else next[audience] = choice;
    choices = next;
  }
</script>

<section aria-labelledby={titleId}>
<Card class="p-5">
  <h2 id={titleId} class="mb-1 text-lg font-semibold text-strong">When working for others</h2>
  <p class="mb-2 text-sm text-muted">Where this agent runs when it works for somebody else. It never uses another executor instead.</p>
  <div class="divide-y divide-separator">
    {#each shown as audience (audience.id)}
      {@const choice = choices[audience.id] ?? ruleChoice(rules, audience.id)}
      {@const note = ruleNote(rules, audience.id, choice, executors)}
      <div class="flex flex-col gap-2 py-3 sm:flex-row sm:items-center sm:justify-between sm:gap-6">
        <div class="min-w-0">
          <p class="text-sm font-medium text-foreground">{audience.label}</p>
          <p class="mt-1 text-xs text-muted">{audience.detail}</p>
        </div>
        <div class="w-full shrink-0 sm:w-72">
          <Select
            class="w-full"
            label={`Executor for ${audience.label.toLowerCase()}`}
            value={choice}
            options={ruleOptions(rules, audience.id, executors)}
            onchange={(value) => choose(audience.id, value)}
          />
          {#if note}<p class="mt-1 text-xs text-muted">{note}</p>{/if}
        </div>
      </div>
    {/each}
  </div>
</Card>
</section>
