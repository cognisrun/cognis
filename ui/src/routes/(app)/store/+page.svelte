<script lang="ts">
  import { goto } from '$app/navigation';
  import { page } from '$app/stores';
  import StoreView from '$lib/components/store/StoreView.svelte';

  const tabs = ['discover', 'categories', 'installed'] as const;
  const requested = $derived($page.url.searchParams.get('tab'));
  const tab = $derived(tabs.find((item) => item === requested) ?? 'discover');
  const category = $derived($page.url.searchParams.get('category'));
  // A setup started from a project page carries the project through the store.
  const projectId = $derived($page.url.searchParams.get('project'));

  function select(next: (typeof tabs)[number], nextCategory: string | null = null): void {
    const params = new URLSearchParams();
    if (next !== 'discover') params.set('tab', next);
    if (nextCategory) params.set('category', nextCategory);
    if (projectId) params.set('project', projectId);
    const query = params.toString();
    void goto(query ? `/store?${query}` : '/store', { keepFocus: true, noScroll: true });
  }
</script>

<StoreView {tab} {category} {projectId} onSelect={select} />
