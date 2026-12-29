<script lang="ts">
  /**
   * The "⋯" of a dashboard row on a pointer device: it appears while the row is hovered or focused and
   * opens the row's secondary actions. Touch screens use the swipe instead. The row's `<li>` carries
   * the `group/row` class.
   */
  import Ellipsis from 'lucide-svelte/icons/ellipsis';

  import Button from '$lib/components/ui/Button.svelte';

  let { label, onclick }: { label: string; onclick: () => void } = $props();
</script>

<Button class="mr-1 hidden shrink-0 opacity-0 focus-visible:opacity-100 group-hover/row:opacity-100 group-focus-within/row:opacity-100 md:inline-flex [@media(hover:none)]:opacity-100"
  variant="ghost" size="sm" aria-label={label} aria-haspopup="dialog" data-testid="row-more" {onclick}>
  <Ellipsis class="h-4 w-4" aria-hidden="true" />
</Button>
