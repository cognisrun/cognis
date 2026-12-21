<script lang="ts">
  import ArrowLeft from 'lucide-svelte/icons/arrow-left';

  import Button from '$lib/components/ui/Button.svelte';
  import type { WorkstreamRef } from '$lib/chat-v2/types';
  import type { Agent } from '$lib/types/api';

  /** What the inspector shows above its tabs while a nested session is open: which one, and the way back. */
  let { title, node, agents, onBack } = $props<{
    title: string;
    node?: WorkstreamRef | null;
    agents: Agent[];
    onBack: () => void;
  }>();

  const agentName = $derived(
    node?.agent_display_name
      ?? agents.find((agent: Agent) => agent.agent_id === node?.agent_id)?.display_name
      ?? node?.agent_id
      ?? '',
  );
</script>

<section class="mb-4 min-w-0 border-b border-separator pb-4" aria-label="Selected session details" data-testid="child-sidebar-metadata">
  <h3 class="mb-2 text-xs font-semibold uppercase tracking-widest text-quiet">Selected session</h3>
  <p class="truncate text-sm text-foreground">{title}</p>
  <p class="text-xs text-secondary">{agentName}</p>
</section>
<Button variant="ghost" size="inline" class="mb-3 gap-1 text-xs text-accent hover:text-accent-hover" onclick={onBack}>
  <ArrowLeft class="h-3.5 w-3.5" /> Back
</Button>
