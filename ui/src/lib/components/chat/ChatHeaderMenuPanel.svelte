<script lang="ts">
  import { onMount } from 'svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import type { ChatHeaderMenuItem } from './header-menu-definition';
  import { userPreferences } from '$lib/stores/userPreferences';
  import { isChatKeptInDock, setChatKeptInDock } from '$lib/dashboard/dock-chat-pin';
  import type { DockPinnableChat } from '$lib/dashboard/dock';
  import Pin from 'lucide-svelte/icons/pin';
  import PinOff from 'lucide-svelte/icons/pin-off';
  import MessageCircle from 'lucide-svelte/icons/message-circle';
  import MessagesSquare from 'lucide-svelte/icons/messages-square';
  import RotateCcw from 'lucide-svelte/icons/rotate-ccw';
  import Search from 'lucide-svelte/icons/search';
  import Pencil from 'lucide-svelte/icons/pencil';
  import Square from 'lucide-svelte/icons/square';
  import Ban from 'lucide-svelte/icons/ban';
  import ListChecks from 'lucide-svelte/icons/list-checks';
  import CornerUpLeft from 'lucide-svelte/icons/corner-up-left';
  import ExternalLink from 'lucide-svelte/icons/external-link';
  import LayoutGrid from 'lucide-svelte/icons/layout-grid';
  const icons = { comment: MessageCircle, comments: MessagesSquare, resume: RotateCcw, search: Search, rename: Pencil, end: Square, block: Ban, keep: Pin, release: PinOff, task: ListChecks, parent: CornerUpLeft, external: ExternalLink, layout: LayoutGrid };
  let { items, conversation, trigger, onClose, label = 'Conversation options' }: { items: ChatHeaderMenuItem[]; label?: string;
    conversation?: DockPinnableChat & { title?: string | null } | null; trigger?: HTMLButtonElement; onClose: () => void } = $props();
  const kept = $derived(!!conversation && isChatKeptInDock($userPreferences.display.dock_pins, conversation));
  // The chat's own items, then Keep in Dock; the host's chrome (window layout) follows behind a divider.
  const entries = $derived<ChatHeaderMenuItem[]>([
    ...items.filter(item => !item.host),
    ...conversation ? [{
      label: kept ? 'Remove from Dock' : 'Keep in Dock', icon: kept ? 'release' : 'keep',
      run: () => void setChatKeptInDock(conversation, !kept, conversation.title),
    } satisfies ChatHeaderMenuItem] : [],
    ...items.filter(item => item.host),
  ]);
  let root: HTMLDivElement;
  onMount(() => root.querySelector<HTMLButtonElement>('button:not(:disabled)')?.focus({ preventScroll: true }));
</script>
<svelte:window onpointerdown={event => { if (event.target instanceof Node && !root?.contains(event.target) && !trigger?.contains(event.target)) onClose(); }}
  onkeydown={event => { if (event.key === 'Escape') { event.stopPropagation(); onClose(); trigger?.focus(); } }} />
<Card class="rounded-xl bg-elevated p-1 text-sm text-foreground shadow-xl">
<div bind:this={root} role="menu" data-header-menu tabindex="-1" aria-label={label}
  onkeydown={event => {
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    const buttons = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('button:not(:disabled),a')];
    const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
    event.preventDefault(); buttons[(index + (event.key === 'ArrowDown' ? 1 : buttons.length - 1)) % buttons.length]?.focus();
  }}
  onclick={event => { if (event.target instanceof Element && event.target.closest('button,a')) onClose(); }}>
  {#each entries as item, index}
    {@const Icon = icons[item.icon]}
    {#if item.host && !entries[index - 1]?.host && index > 0}<div class="mx-2 my-1 border-t border-separator" role="separator"></div>{/if}
    <button type="button" role={item.checked === undefined ? 'menuitem' : 'menuitemcheckbox'} aria-checked={item.checked}
      class="flex min-h-11 w-full items-center gap-3 rounded-lg px-3 text-left hover:bg-surface-hover disabled:opacity-40" disabled={item.disabled} onclick={event => { event.stopPropagation(); onClose(); trigger?.focus({ preventScroll: true }); item.run(); }}>
      <Icon class="h-4 w-4 shrink-0" aria-hidden="true" />
      <span class="flex-1">{item.label}</span>
      {#if item.checked}<span aria-hidden="true">✓</span>{/if}
    </button>
  {/each}
</div>
</Card>
