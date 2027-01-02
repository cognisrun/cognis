<script lang="ts">
  import Badge from '$lib/components/ui/Badge.svelte';
  import type { CapabilityLine } from '$lib/store-lifecycle';
  import type { StoreCapability, StoreCapabilityCode } from '$lib/types/api';
  import Bot from 'lucide-svelte/icons/bot';
  import Clock from 'lucide-svelte/icons/clock';
  import Code from 'lucide-svelte/icons/code';
  import Database from 'lucide-svelte/icons/database';
  import FileText from 'lucide-svelte/icons/file-text';
  import Globe from 'lucide-svelte/icons/globe';
  import KeyRound from 'lucide-svelte/icons/key-round';
  import ShieldCheck from 'lucide-svelte/icons/shield-check';
  import UserPlus from 'lucide-svelte/icons/user-plus';
  import Wrench from 'lucide-svelte/icons/wrench';

  /**
   * What an app can do, in plain words. With `lines` (a comparison against an earlier release),
   * what is new is marked in words, so it never depends on colour.
   */
  let { capabilities, label, lines = null }: { capabilities: StoreCapability[]; label: string; lines?: CapabilityLine[] | null } = $props();

  const icons: Record<StoreCapabilityCode, typeof Clock> = {
    creates_schedules: Clock, runs_agents: Bot, writes_data: Database, creates_documents: FileText, grants_access: ShieldCheck,
    runs_program_tools: Code, uses_tools: Wrench, network: Globe, credentials: KeyRound,
    creates_agents: UserPlus,
  };
  const items = $derived<CapabilityLine[]>(lines ?? capabilities.map((capability) => ({ capability, isNew: false, newDetails: [], changed: false })));
</script>

<ul class="space-y-3" aria-label={label}>
  {#each items as line (line.capability.code)}
    {@const Icon = icons[line.capability.code]}
    <li class="flex min-w-0 items-start gap-3">
      <span class="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-accent-subtle text-accent"><Icon class="h-4 w-4" aria-hidden="true" /></span>
      <span class="min-w-0 text-sm">
        <span class="block font-medium text-foreground">{line.capability.label}{#if line.isNew}<Badge class="ml-2 align-middle">New</Badge>{:else if line.changed}<Badge class="ml-2 align-middle">Changed</Badge>{/if}</span>
        {#if line.capability.detail.length}
          <span class="block text-secondary [overflow-wrap:anywhere]">{line.capability.detail.map((item) => (line.newDetails.includes(item) ? `${item} (new)` : item)).join(', ')}</span>
        {/if}
      </span>
    </li>
  {/each}
</ul>
