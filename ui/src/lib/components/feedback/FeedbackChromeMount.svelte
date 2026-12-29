<script lang="ts" generics="P extends Record<string, unknown>">
  import DeferredPrivateView from '../ui/DeferredPrivateView.svelte';
  import type { DeferredDefinition } from '../ui/deferred-definition';
  let { definition, viewProps, guard, onClose, quiet = false }: {
    definition: DeferredDefinition<P>; viewProps: P; guard?: () => void; onClose?: () => void;
    /** Inline chrome that shows only on selection takes no space while it loads. */
    quiet?: boolean;
  } = $props();
</script>
<DeferredPrivateView {definition} {viewProps} label="feedback controls" {guard} {onClose} {quiet} />
