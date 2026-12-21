<script lang="ts">
  import { onMount } from 'svelte';
  import { get } from 'svelte/store';

  import { closeQuickChat, openQuickChat, quickChatRequest } from '$lib/chat/quick-chat';
  import { isQuickChatShortcut } from '$lib/palette/shortcuts';
  import { auth } from '$lib/stores/auth';
  import { overlayStack } from '$lib/stores/overlays';
  import { addToast } from '$lib/stores/toasts';

  // The composer stays off the critical bundle path and loads once, on first use or idle time.
  type QuickChatComponent = typeof import('./QuickChat.svelte').default;
  let Component = $state<QuickChatComponent>();
  let loading: Promise<void> | null = null;
  function load(): Promise<void> {
    loading ??= import('./QuickChat.svelte').then((module) => { Component = module.default; })
      .catch((error) => { loading = null; throw error; });
    return loading;
  }

  $effect(() => {
    if (!$quickChatRequest) return;
    void load().catch(() => {
      addToast('The new conversation composer could not load. Please try again.', 'error');
      closeQuickChat();
    });
  });

  onMount(() => {
    const warm = () => { void load().catch(() => {}); };
    const supportsIdle = typeof window.requestIdleCallback === 'function';
    const idle = supportsIdle ? window.requestIdleCallback(warm, { timeout: 4000 }) : window.setTimeout(warm, 2000);
    // Next to Cmd+K: the composer opens from any screen. Spotlight handles the shortcut itself to carry its text over.
    function shortcut(event: KeyboardEvent) {
      if (event.isComposing || event.repeat || !isQuickChatShortcut(event)) return;
      const state = get(auth);
      if (state.status !== 'authenticated' || state.user?.role === 'viewer') return;
      if (get(quickChatRequest)) { event.preventDefault(); return; }
      if (get(overlayStack).length > 0) return;
      event.preventDefault(); event.stopImmediatePropagation();
      openQuickChat();
    }
    window.addEventListener('keydown', shortcut, true);
    return () => {
      window.removeEventListener('keydown', shortcut, true);
      if (supportsIdle) window.cancelIdleCallback(idle); else clearTimeout(idle);
    };
  });
</script>

{#if Component && $quickChatRequest}
  {#key $quickChatRequest.id}
    <Component request={$quickChatRequest} onClose={closeQuickChat} />
  {/key}
{/if}
