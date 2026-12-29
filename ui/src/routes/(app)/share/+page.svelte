<script lang="ts">
  import { onMount } from 'svelte';
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import Paperclip from 'lucide-svelte/icons/paperclip';
  import Link from 'lucide-svelte/icons/link';
  import { api } from '$lib/api/client';
  import AppIcon from '$lib/components/packages/AppIcon.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { appLaunchHref } from '$lib/packages';
  import { get } from 'svelte/store';
  import { auth } from '$lib/stores/auth';
  import { claimShare, discardShare, type SharedContent } from '$lib/share-inbox';
  import { SHARE_ACTION_PARAM, SHARE_ID_PARAM } from '$lib/components/rich/intake';
  import type { ShareTarget } from '$lib/types/api';

  // What another app shared to Cognis waits on this device; the person picks the app that takes it.
  // Choosing nothing does nothing: the share is dropped when they leave or after an hour.
  let shared = $state<SharedContent | null>(null);
  let targets = $state<ShareTarget[] | null>(null);
  let error = $state('');
  const storeFailed = page.url.searchParams.get('error') === '1';

  onMount(() => {
    void (async () => {
      try {
        const email = get(auth).user?.email;
        [shared, targets] = await Promise.all([email ? claimShare(email) : null, api.packages.shareTargets()]);
      } catch (caught) {
        error = caught instanceof Error ? caught.message : 'Could not load your apps.';
      }
    })();
  });

  // The link names this exact share: a newer share arriving meanwhile is not handed to this app.
  function choose(target: ShareTarget) {
    if (!shared) return;
    const href = appLaunchHref({ id: target.configuration_id, entry: { id: target.entry_id } });
    void goto(`${href}&${SHARE_ACTION_PARAM}=${encodeURIComponent(target.action)}&${SHARE_ID_PARAM}=${encodeURIComponent(shared.id)}`);
  }

  async function discard() {
    if (shared) await discardShare(shared.id);
    void goto('/');
  }

  const summary = $derived(shared ? [shared.title, shared.url || shared.text].filter(Boolean).join(' · ') : '');
</script>

<svelte:head><title>Share to Cognis</title></svelte:head>
<div class="mx-auto w-full max-w-2xl space-y-5 px-4 py-6">
  <div>
    <h1 class="text-2xl font-semibold text-strong">Share to an app</h1>
    <p class="mt-1 text-sm text-muted">Choose the app that takes it. Nothing is sent until you submit there.</p>
  </div>

  {#if storeFailed}
    <p class="text-sm text-danger" role="alert">This device could not keep what was shared. Try sharing again.</p>
  {:else if error}
    <p class="text-sm text-danger" role="alert">{error}</p>
  {:else if !targets}
    <p class="text-sm text-muted" role="status">Loading…</p>
  {:else if !shared}
    <p class="text-sm text-muted">Nothing is waiting to be shared. Share from another app to bring it here.</p>
  {:else}
    <section aria-label="Shared content" class="share-preview">
      {#if summary}<p class="flex min-w-0 items-center gap-2 text-sm"><Link size={14} aria-hidden="true" /><span class="truncate">{summary}</span></p>{/if}
      {#if shared.files.length}
        <p class="flex items-center gap-2 text-sm text-secondary"><Paperclip size={14} aria-hidden="true" />
          {shared.files.length === 1 ? shared.files[0].name : `${shared.files.length} files`}</p>
      {/if}
    </section>
    {#if targets.length}
      <ul class="space-y-1" aria-label="Apps">
        {#each targets as target (target.configuration_id)}
          <li>
            <Button variant="ghost" class="share-target" onclick={() => choose(target)}>
              <AppIcon app={target.app} src={target.icon_url} class="h-10 w-10 flex-none" />
              <span class="min-w-0 flex-1 text-start">
                <span class="block truncate font-medium text-foreground">{target.title}</span>
                <span class="block truncate text-xs text-muted">{target.action_label}</span>
              </span>
            </Button>
          </li>
        {/each}
      </ul>
    {:else}
      <p class="text-sm text-muted">None of your apps takes shared content yet.</p>
    {/if}
    <Button variant="ghost" onclick={() => void discard()}>Don't share</Button>
  {/if}
</div>

<style>
  .share-preview { display: flex; flex-direction: column; gap: .35rem; padding: .75rem 1rem; border-radius: .75rem; background: rgb(var(--color-surface-raised, var(--color-surface))); border: 1px solid rgb(var(--color-control-border)); }
  ul :global(.share-target) { width: 100%; justify-content: flex-start; gap: .75rem; min-height: 56px; padding: .5rem .75rem; border-radius: .75rem; }
</style>
