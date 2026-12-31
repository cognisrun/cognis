<script lang="ts">
  import Globe from 'lucide-svelte/icons/globe';

  import type { ExternalAgentCard } from '$lib/types/api';

  /**
   * What an external agent says about itself. All of it is the agent's own words, so it is plain text, and the
   * host that gets every message stands apart from it.
   */
  let { card }: { card: ExternalAgentCard } = $props();

  const limits = $derived([
    ...(card.streaming ? [] : ['Its answers appear when they are finished, not while it writes.']),
    ...(card.takes_files ? [] : ['It takes text, and at most text files.'])
  ]);
</script>

<div class="space-y-3 text-sm">
  <div class="space-y-1">
    <p class="text-base font-semibold text-strong [overflow-wrap:anywhere]"><bdi>{card.name}</bdi></p>
    <p class="flex items-start gap-1.5 font-medium text-secondary">
      <Globe size={14} class="mt-0.5 shrink-0" aria-hidden="true" />
      <span class="min-w-0 [overflow-wrap:anywhere]"><span class="sr-only">Works on </span>{card.host}</span>
    </p>
    {#if card.provider}<p class="text-xs text-muted [overflow-wrap:anywhere]">Says it is from <bdi>{card.provider}</bdi></p>{/if}
  </div>
  {#if card.description}<p class="text-secondary [overflow-wrap:anywhere]"><bdi>{card.description}</bdi></p>{/if}
  {#if card.skills.length}
    <div>
      <h4 class="font-medium text-foreground">What it offers</h4>
      <ul class="mt-1 max-h-48 space-y-1.5 overflow-y-auto" aria-label="What it offers">
        {#each card.skills as skill, index (index)}
          <li class="[overflow-wrap:anywhere]">
            <span class="text-foreground"><bdi>{skill.name}</bdi></span>
            {#if skill.description}<span class="block text-xs text-muted"><bdi>{skill.description}</bdi></span>{/if}
          </li>
        {/each}
      </ul>
    </div>
  {/if}
  {#each limits as limit (limit)}<p class="text-xs text-muted">{limit}</p>{/each}
</div>
