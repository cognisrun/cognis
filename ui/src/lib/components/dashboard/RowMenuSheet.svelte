<script lang="ts" module>
  export interface RowMenuOption {
    id: string;
    label: string;
    tone?: 'danger';
  }
</script>

<script lang="ts">
  /**
   * The menu a dashboard row opens from a left swipe, a long press or the context menu key: the choices
   * as large touch targets in a bottom sheet, with what they act on under the title and a Cancel row.
   * A menu with one choice is never shown: the choice runs at once (`rowMenuPlan`). The owner runs the
   * choice.
   */
  import { rowMenuPlan } from '$lib/components/items/row-swipe';
  import Button from '$lib/components/ui/Button.svelte';
  import Sheet from '$lib/components/ui/Sheet.svelte';

  let { open, label, subtitle = null, options, onSelect, onClose }: {
    open: boolean;
    /** Names the sheet: what the options act on. */
    label: string;
    /** What the options act on, shown under the sheet's label (a row's title). */
    subtitle?: string | null;
    options: readonly RowMenuOption[];
    onSelect: (id: string) => void;
    onClose: () => void;
  } = $props();

  const plan = $derived(rowMenuPlan(options.length));
  $effect(() => {
    if (!open || plan !== 'run') return;
    onSelect(options[0].id);
    onClose();
  });
</script>

<Sheet open={open && plan === 'menu'} {onClose} side="bottom" {label}>
  {#snippet header()}
    <p class="text-sm font-semibold text-strong">{label}</p>
    {#if subtitle}<p class="mt-0.5 truncate text-xs text-muted" data-testid="row-menu-subtitle">{subtitle}</p>{/if}
  {/snippet}
  <ul class="flex flex-col py-1" data-testid="row-menu">
    {#each options as option (option.id)}
      <li>
        <Button variant="ghost" size="inline" data-testid={`row-menu-${option.id}`}
          class={`min-h-11 w-full justify-start rounded-none px-4 py-2 text-left text-sm ${option.tone === 'danger' ? 'text-danger' : ''}`}
          onclick={() => { onSelect(option.id); onClose(); }}>{option.label}</Button>
      </li>
    {/each}
    <li class="border-t border-separator">
      <Button variant="ghost" size="inline" data-testid="row-menu-cancel-sheet"
        class="min-h-11 w-full justify-start rounded-none px-4 py-2 text-left text-sm text-muted"
        onclick={onClose}>Cancel</Button>
    </li>
  </ul>
</Sheet>
