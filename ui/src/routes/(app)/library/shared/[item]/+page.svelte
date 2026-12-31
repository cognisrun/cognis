<script lang="ts">
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import SharedDocumentPage from '$lib/components/shared-documents/SharedDocumentPage.svelte';
  import { sharedDocumentHref } from '$lib/shared-documents';

  const itemId = $derived(page.params.item ?? '');
</script>

<SharedDocumentPage {itemId} revision={page.url.searchParams.get('revision')}
  onRevision={revision => void goto(sharedDocumentHref(itemId, revision), { replaceState: true, keepFocus: true })} />
