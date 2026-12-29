<script lang="ts">
  import { onMount, tick } from 'svelte';
  import Search from 'lucide-svelte/icons/search';
  import ListChecks from 'lucide-svelte/icons/list-checks';
  import CornerUpLeft from 'lucide-svelte/icons/corner-up-left';
  import { openHrefInWorkspace } from '$lib/dashboard/launcher';
  import { isPlainNavigation } from '$lib/chat-v2/navigation';
  import type { ConversationOrigin } from '$lib/chat-v2/conversation-origin';
  import type { DockPinnableChat } from '$lib/dashboard/dock';
  import Button from '$lib/components/ui/Button.svelte';
  import SessionDetailsButton from '$lib/components/session/SessionDetailsButton.svelte';
  import type { CommentWorkspace } from '$lib/feedback/comment-workspace';
  import ChatHeaderMenu from './ChatHeaderMenu.svelte';
  import type { ChatHeaderHost } from './chat-header-slot';

  /**
   * A conversation's header actions, the same in every host that shows a chat (page, window, panel): find and the
   * inspector as plain glyphs, and one "…" menu with the rest (Keep in Dock, comments, the way back to the chat's
   * task or controlling conversation, and the host's own items such as a window's layout). Find folds into the menu
   * while the header is narrow. Hosts add only their own chrome (close, minimise) beside them.
   */
  let {
    conversation,
    keepInDock = true,
    searchOpen,
    onToggleSearch,
    onOpenSearch,
    comments,
    infoOpen,
    infoLoading = false,
    infoControls,
    onToggleInfo,
    origin = null,
    host,
  }: {
    conversation: DockPinnableChat & { title?: string | null } | null | undefined;
    /** Off where the chat cannot be kept in the Dock (a task's control chat). */
    keepInDock?: boolean;
    searchOpen: boolean;
    onToggleSearch: () => void;
    onOpenSearch: () => void;
    comments: CommentWorkspace;
    infoOpen: boolean;
    infoLoading?: boolean;
    infoControls: string;
    onToggleInfo: () => void;
    /** The task or controlling conversation behind this chat; null when it has none or the host already is it. */
    origin?: ConversationOrigin | null;
    /** The host's own items for the "…" menu, listed after the chat's. */
    host?: ChatHeaderHost;
  } = $props();
  onMount(() => host?.claimMenu());
  const originLink = $derived.by(() => {
    if (origin?.kind === 'task') {
      return { href: `/tasks/${encodeURIComponent(origin.taskId)}`, label: origin.title ? `Task · ${origin.title}` : 'Task', menu: 'Open task', icon: 'task' as const };
    }
    if (origin?.kind === 'managed' && origin.parentConversationId) {
      return { href: `/chat/${encodeURIComponent(origin.parentConversationId)}`, label: 'Managed by a parent conversation', menu: 'Open parent conversation', icon: 'parent' as const };
    }
    return null;
  });
  const managedOnly = $derived(origin?.kind === 'managed' && !origin.parentConversationId);

  // Narrow is decided by the header's own width where the host marks it (`data-header-width`, a window's title
  // bar), else by the phone breakpoint: a small window on a large screen folds find into the menu like a phone.
  const NARROW_HEADER_PX = 480;
  let probe = $state<HTMLElement | null>(null);
  let narrow = $state(false);
  onMount(() => {
    let stop = () => {};
    let unmounted = false;
    // The host's slot is portaled into its header after this mounts: look for the header once that is done.
    void tick().then(() => {
      if (unmounted) return;
      const host = probe?.closest<HTMLElement>('[data-header-width]');
      if (host) {
        const measure = () => { narrow = host.getBoundingClientRect().width < NARROW_HEADER_PX; };
        measure();
        const observer = new ResizeObserver(measure);
        observer.observe(host);
        stop = () => observer.disconnect();
        return;
      }
      const query = window.matchMedia('(max-width: 639px)');
      const sync = () => { narrow = query.matches; };
      sync();
      query.addEventListener('change', sync);
      stop = () => query.removeEventListener('change', sync);
    });
    return () => { unmounted = true; stop(); };
  });
</script>

<span bind:this={probe} hidden></span>
{#if originLink && !narrow}
  {@const Icon = originLink.icon === 'task' ? ListChecks : CornerUpLeft}
  <a href={originLink.href} data-testid="chat-header-origin" title={originLink.label}
    class="inline-flex h-8 min-w-0 max-w-[12rem] items-center gap-1.5 rounded-lg px-2 text-xs text-muted transition hover:bg-surface-hover hover:text-foreground focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
    onclick={(event) => { if (isPlainNavigation(event)) { event.preventDefault(); void openHrefInWorkspace(originLink.href); } }}>
    <Icon class="h-4 w-4 shrink-0" aria-hidden="true" /><span class="truncate">{originLink.label}</span>
  </a>
{:else if managedOnly && !narrow}
  <span class="inline-flex h-8 items-center rounded-lg px-2 text-xs text-muted" data-testid="chat-header-origin">Managed by another conversation</span>
{/if}
{#if !narrow}
  <Button variant="ghost" size="glyph" class={searchOpen ? 'text-accent' : ''} onclick={onToggleSearch}
    title="Search conversation" aria-label="Search conversation" aria-pressed={searchOpen} disabled={!conversation}>
    <Search />
  </Button>
{/if}
<SessionDetailsButton open={infoOpen} loading={infoLoading} ariaControls={infoControls} testId="chat-header-info" onclick={onToggleInfo} />
<ChatHeaderMenu conversation={keepInDock ? conversation : undefined} items={[
  ...originLink && narrow ? [{ label: originLink.menu, icon: originLink.icon, run: () => void openHrefInWorkspace(originLink.href) }] : [],
  { label: 'Show comments', icon: 'comments', run: () => comments.showComments(), disabled: !conversation },
  ...narrow ? [{ label: 'Search conversation', icon: 'search' as const, run: onOpenSearch, disabled: !conversation }] : [],
  ...$host ?? [],
]} />
