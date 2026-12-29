<script lang="ts">
  import { afterNavigate } from '$app/navigation';
  import { page } from '$app/stores';
  import AppView from '$lib/components/packages/AppView.svelte';

  // A link to one of the app's buttons, followed while it is already on screen, opens it again at the button.
  let visit = $state(0);
  let entered = false;
  afterNavigate(({ to }) => {
    if (entered && to?.url.searchParams.has('action')) visit += 1;
    entered = true;
  });
</script>

{#key `${$page.params.configurationId} ${visit}`}
  <AppView configurationId={$page.params.configurationId ?? ''} />
{/key}
