<script lang="ts">
  import Button from '$lib/components/ui/Button.svelte';

  /** The step's one primary action: a full-width bar on a phone, bottom right on a wide screen. */
  let { label, disabled = false, onprimary, secondary = '', onsecondary }: {
    label: string;
    disabled?: boolean;
    onprimary: () => void;
    secondary?: string;
    onsecondary?: () => void;
  } = $props();
</script>

<div class="sticky bottom-0 z-10 -mx-4 mt-8 flex flex-row-reverse items-center gap-2 border-t border-separator bg-canvas px-4 py-3 pb-[max(0.75rem,var(--app-safe-area-bottom,0px))] sm:static sm:mx-0 sm:border-0 sm:p-0">
  <Button size="lg" class="min-w-0 flex-1 sm:flex-none" {disabled} onclick={onprimary}>{label}</Button>
  {#if secondary}<Button size="lg" variant="ghost" onclick={() => onsecondary?.()}>{secondary}</Button>{/if}
</div>
