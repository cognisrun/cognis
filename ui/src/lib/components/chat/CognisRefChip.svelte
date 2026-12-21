<script lang="ts">
  import CalendarClock from 'lucide-svelte/icons/calendar-clock';
  import Check from 'lucide-svelte/icons/check';
  import Copy from 'lucide-svelte/icons/copy';
  import FilePen from 'lucide-svelte/icons/file-pen';
  import FolderKanban from 'lucide-svelte/icons/folder-kanban';
  import ListChecks from 'lucide-svelte/icons/list-checks';
  import ListTree from 'lucide-svelte/icons/list-tree';
  import MessageSquare from 'lucide-svelte/icons/message-square';
  import WorkflowIcon from 'lucide-svelte/icons/workflow';
  import { onDestroy } from 'svelte';
  import { portal } from '$lib/actions/portal';
  import { referenceDetail } from '$lib/cognis-ref-detail';
  import DeliverableIcon from '$lib/components/DeliverableIcon.svelte';
  import { fileKindIcons } from '$lib/components/library/file-kind-icons';
  import AgentAvatar from '$lib/components/AgentAvatar.svelte';
  import AppIcon from '$lib/components/packages/AppIcon.svelte';
  import TopicIcon from '$lib/components/TopicIcon.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { fileKind } from '$lib/library';
  import type { LinkPreviewItem, LinkPreviewObjectKind } from '$lib/types/api';

  /**
   * A bare Cognis ID in text, shown as what it names: icon, title and a short detail, inline with
   * the sentence. Hover or focus shows the ID itself with a copy button.
   */
  let { item, id }: { item: LinkPreviewItem; id: string } = $props();

  const objectIcons: Record<LinkPreviewObjectKind, typeof MessageSquare> = {
    conversation: MessageSquare, managed_conversation: MessageSquare, session: MessageSquare, task: ListChecks,
    schedule: CalendarClock, project: FolderKanban, step_run: ListTree, workflow: WorkflowIcon, draft: FilePen,
  };

  const title = $derived(item.app?.title ?? item.object?.title ?? item.document?.title ?? id);
  const detail = $derived(referenceDetail(item));
  const avatar = $derived(item.object?.agent?.avatar_url ?? null);
  const agent = $derived(item.object?.agent ?? null);
  // A chat shows its topic with the agent as a badge; an agent's main chat has no topic, only the agent.
  const mainChat = $derived(item.object?.agent_main_chat === true);
  const topic = $derived((item.object?.kind === 'conversation' || item.object?.kind === 'managed_conversation') && !mainChat);
  const KindIcon = $derived(
    item.object ? objectIcons[item.object.kind]
      : item.document ? fileKindIcons[fileKind({ kind: item.document.kind, format: item.document.format, title: item.document.title })]
        : null,
  );

  let chip = $state<HTMLElement | null>(null);
  let card = $state<{ top: number; left: number } | null>(null);
  let copied = $state(false);
  let timer: ReturnType<typeof setTimeout> | undefined;

  function show(delay: number): void {
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (!chip) return;
      const box = chip.getBoundingClientRect();
      const width = Math.min(360, window.innerWidth - 16);
      card = { top: box.bottom + 6, left: Math.max(8, Math.min(box.left, window.innerWidth - width - 8)) };
    }, delay);
  }

  function hide(delay = 150): void {
    clearTimeout(timer);
    timer = setTimeout(() => { card = null; copied = false; }, delay);
  }

  async function copy(): Promise<void> {
    await navigator.clipboard.writeText(id);
    copied = true;
  }

  onDestroy(() => clearTimeout(timer));
</script>

{#snippet agentFace(face: { name: string; avatar_url: string | null }, text: string)}
  <!-- Initials when the agent has no picture, as everywhere else agents show. -->
  <AgentAvatar name={face.name} avatarUrl={face.avatar_url} draggable={false}
    class={`cognis-ref-avatar h-full w-full rounded-full leading-none ${text}`} />
{/snippet}

{#snippet face()}
  {#if item.app}
    <AppIcon app={item.app.app} src={item.app.icon_url} class="cognis-ref-icon" />
  {:else if topic}
    <span class="cognis-ref-icon cognis-ref-topic" data-testid="cognis-ref-topic">
      <TopicIcon icon={item.object?.icon ?? null} {title} class="h-full w-full rounded text-[0.5em] tracking-tighter" iconClass="h-[80%] w-[80%]" />
      {#if agent}<span class="cognis-ref-badge">{@render agentFace(agent, 'text-[0.4em]')}</span>{/if}
    </span>
  {:else if mainChat && agent}
    <span class="cognis-ref-icon">{@render agentFace(agent, 'text-[0.55em]')}</span>
  {:else if avatar}
    <img class="cognis-ref-icon cognis-ref-avatar" src={avatar} alt="" loading="lazy" />
  {:else if item.document?.icon}
    <span class="cognis-ref-icon"><DeliverableIcon icon={item.document.icon} size="fill">
      {#snippet fallback()}{#if KindIcon}<KindIcon size={14} aria-hidden="true" />{/if}{/snippet}
    </DeliverableIcon></span>
  {:else if KindIcon}
    <span class="cognis-ref-icon"><KindIcon size={14} aria-hidden="true" /></span>
  {/if}
  <span class="cognis-ref-title">{title}</span>
  {#if detail}<span class="cognis-ref-detail">{detail}</span>{/if}
{/snippet}

<span class="cognis-ref" role="presentation" bind:this={chip}
  onpointerenter={(event) => { if (event.pointerType === 'mouse') show(350); }}
  onpointerleave={(event) => { if (event.pointerType === 'mouse') hide(); }}
  onfocusin={() => show(0)}
  onfocusout={(event) => { if (!(event.relatedTarget instanceof Node && event.currentTarget.contains(event.relatedTarget))) hide(); }}>
  {#if item.open_href}
    <a class="cognis-ref-chip" href={item.open_href} data-workspace-launch data-testid="cognis-ref-chip" data-kind={item.kind}
      aria-label={detail ? `${title}, ${detail}` : title}>{@render face()}</a>
  {:else}
    <span class="cognis-ref-chip" data-testid="cognis-ref-chip" data-kind={item.kind}>{@render face()}</span>
  {/if}
</span>

{#if card}
  <span class="cognis-ref-card shadow-lg" role="tooltip" use:portal style:top={`${card.top}px`} style:left={`${card.left}px`}
    onpointerenter={() => clearTimeout(timer)} onpointerleave={() => hide()}>
    <code>{id}</code>
    <Button variant="ghost" size="inline" class="cognis-ref-copy" aria-label={copied ? 'Copied' : 'Copy ID'}
      onfocus={() => clearTimeout(timer)} onblur={() => hide()} onclick={() => void copy()}>
      {#if copied}<Check size={14} aria-hidden="true" />{:else}<Copy size={14} aria-hidden="true" />{/if}
    </Button>
  </span>
{/if}

<style>
  .cognis-ref { display: inline; }
  .cognis-ref-chip {
    display: inline-flex; align-items: baseline; gap: 0.3em; max-width: 100%;
    padding: 0 0.4em; border: 1px solid rgb(var(--color-control-border)); border-radius: 0.375rem;
    background: rgb(var(--color-surface)); color: rgb(var(--color-foreground)); line-height: inherit;
    vertical-align: baseline; white-space: nowrap; text-decoration: none; cursor: pointer;
    /* The border must not make the line taller than its text. */
    margin-block: -1px;
    transition: border-color 120ms, background-color 120ms;
  }
  /* Prose links (a user's bubble underlines and recolours them) must not restyle the chip. */
  a.cognis-ref-chip.cognis-ref-chip { color: rgb(var(--color-foreground)); text-decoration: none; }
  a.cognis-ref-chip:hover { border-color: rgb(var(--color-border-strong)); background: rgb(var(--color-raised)); }
  .cognis-ref-chip:focus-visible { outline: 2px solid rgb(var(--color-accent)); outline-offset: 1px; }
  span.cognis-ref-chip { cursor: default; }
  .cognis-ref-chip :global(.cognis-ref-icon) {
    /* `margin: 0`: prose gives an avatar <img> block margins that would push it below the line. */
    display: inline-flex; width: 1em; height: 1em; margin: 0; flex-shrink: 0; align-self: center; align-items: center;
    justify-content: center; overflow: hidden; border-radius: 0.25rem; color: rgb(var(--color-accent));
  }
  .cognis-ref-chip :global(.cognis-ref-avatar) { margin: 0; border-radius: 9999px; object-fit: cover; }
  .cognis-ref-chip .cognis-ref-topic { position: relative; overflow: visible; margin-right: 0.15em; }
  .cognis-ref-badge {
    position: absolute; right: -0.25em; bottom: -0.2em; display: flex; width: 0.6em; height: 0.6em;
    border-radius: 9999px; box-shadow: 0 0 0 1px rgb(var(--color-surface));
  }
  .cognis-ref-title { min-width: 0; max-width: 28ch; overflow: hidden; font-weight: 600; text-overflow: ellipsis; }
  .cognis-ref-detail { overflow: hidden; color: rgb(var(--color-secondary)); font-size: 0.875em; text-overflow: ellipsis; }
  .cognis-ref-card {
    position: fixed; z-index: 80; display: flex; max-width: min(360px, calc(100vw - 16px)); align-items: center; gap: 0.5rem;
    padding: 0.375rem 0.5rem; border: 1px solid rgb(var(--color-border)); border-radius: 0.5rem;
    background: rgb(var(--color-elevated));
    color: rgb(var(--color-foreground)); font-size: 0.75rem;
  }
  .cognis-ref-card code { min-width: 0; overflow-wrap: anywhere; font-family: var(--font-mono, ui-monospace, monospace); }
  .cognis-ref-card :global(.cognis-ref-copy) { flex-shrink: 0; padding: 0.25rem; color: rgb(var(--color-secondary)); }
</style>
