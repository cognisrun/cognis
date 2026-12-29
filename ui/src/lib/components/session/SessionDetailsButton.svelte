<script lang="ts">
  import Info from 'lucide-svelte/icons/info';
  import Button from '$lib/components/ui/Button.svelte';

  let { open, loading = false, ariaControls, testId, onclick } = $props<{
    open: boolean;
    loading?: boolean;
    ariaControls: string;
    testId: string;
    onclick: (event: MouseEvent) => void;
  }>();
</script>

<Button
  variant="ghost"
  size="glyph"
  class={open ? 'text-accent' : ''}
  {onclick}
  title="Session details"
  aria-label="Toggle session details"
  aria-expanded={open}
  aria-controls={ariaControls}
  data-testid={testId}
>
  <Info class={loading ? 'animate-pulse' : ''} />
</Button>
