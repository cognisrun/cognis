<script lang="ts">
  import { afterNavigate } from '$app/navigation';
  import { page } from '$app/state';
  import LibraryResourceView from '$lib/components/library/LibraryResourceView.svelte';
  import { documentRevisionRef } from '$lib/document-links';

  // A document link opens the newest revision the reader may read; ?rev=N pins one.
  const id = $derived(page.params.id ?? '');
  const kind = $derived(id.startsWith('dlv_') ? 'deliverable' : id.startsWith('art_') ? 'artifact' : '');
  const revision = $derived(page.url.searchParams.get('rev'));
  const resolveRef = $derived(() => documentRevisionRef(id, revision));
  // A link to one of the document's buttons, followed while it is already on screen, opens it again at the button.
  let visit = $state(0);
  let entered = false;
  afterNavigate(({ to }) => {
    if (entered && to?.url.searchParams.has('action')) visit += 1;
    entered = true;
  });
</script>

{#key visit}
  <LibraryResourceView {kind} {resolveRef} />
{/key}
