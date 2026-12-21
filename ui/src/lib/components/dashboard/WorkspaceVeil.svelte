<script lang="ts">
  let { testId = 'workspace-veil' } = $props<{ testId?: string }>();
</script>

<!-- A tint, never a backdrop filter: a full-screen blur is recomposited every frame anything beneath it moves. -->
<div
  aria-hidden="true"
  class="pointer-events-none fixed inset-0 bg-canvas/10 motion-safe:transition-opacity motion-safe:duration-150"
  data-testid={testId}
></div>
