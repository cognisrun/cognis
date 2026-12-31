<script lang="ts">
  import { goto } from '$app/navigation';

  import Button from '$lib/components/ui/Button.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import type { SharedProjectProblem } from '$lib/projects/shared';

  /** Why a project of another instance, or something in it, cannot be shown. */
  let { problem, what, instance = null, onretry }: {
    problem: SharedProjectProblem;
    /** `project`, `conversation` or `task`. */
    what: string;
    instance?: string | null;
    onretry: () => void;
  } = $props();

  const title = $derived({
    ended: 'No longer shared', missing: `This ${what} is not available`,
    unusable: `This ${what} cannot be shown`, unavailable: 'Not available right now',
  }[problem.kind]);
  const text = $derived({
    ended: 'You no longer take part in this project.',
    missing: what === 'project' ? 'Check the address, or ask the person who shared it.' : 'It may have been made private, moved, or deleted.',
    unusable: problem.message,
    unavailable: `${instance ? `No answer from ${instance}, or sharing with it is paused.` : problem.message || 'It could not be loaded.'} Try again later.`,
  }[problem.kind]);
</script>

<div class="mx-auto mt-6 w-full max-w-lg" role="status" data-testid="shared-project-problem">
  <Card class="p-6">
    <h2 class="break-words text-lg font-semibold text-foreground">{title}</h2>
    <p class="mt-2 break-words text-sm leading-6 text-secondary">{text}</p>
    <div class="mt-4 flex flex-wrap gap-2">
      {#if problem.kind === 'unusable' || problem.kind === 'unavailable'}<Button onclick={onretry}>Try again</Button>{/if}
      <Button variant="secondary" onclick={() => void goto('/projects?view=all')}>All projects</Button>
    </div>
  </Card>
</div>
