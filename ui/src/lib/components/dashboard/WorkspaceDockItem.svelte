<script lang="ts" module>
  /** The tile shapes of the dock: the shape alone tells the kind, the badge the owner. */
  export type DockTileShape = 'agent' | 'app' | 'bubble' | 'task' | 'page' | 'schedule' | 'attention';
</script>

<script lang="ts">
  import ListChecks from 'lucide-svelte/icons/list-checks';
  import LayoutGrid from 'lucide-svelte/icons/layout-grid';
  import FileText from 'lucide-svelte/icons/file-text';
  import Clock from 'lucide-svelte/icons/clock';
  import TriangleAlert from 'lucide-svelte/icons/triangle-alert';
  import ActivityAvatar from '$lib/components/ActivityAvatar.svelte';
  import TopicIcon from '$lib/components/TopicIcon.svelte';
  import AgentAvatar from '$lib/components/AgentAvatar.svelte';
  import DeliverableIcon from '$lib/components/DeliverableIcon.svelte';
  import AppIcon from '$lib/components/packages/AppIcon.svelte';
  import HealthDot from '$lib/components/packages/HealthDot.svelte';
  import ProjectAvatar from '$lib/components/projects/ProjectAvatar.svelte';
  import type { ActivityAvatarState } from '$lib/conversation-activity';
  import type { DeliverableIcon as DeliverableIconValue, PackageConfigurationSummary } from '$lib/types/api';

  /**
   * One dock tile, drawn only: the dock owns the button around it, its label, menu and keyboard.
   * Live state: a blue orbit while a turn runs, a violet one while workers run, a dot for waiting
   * (amber), failed (red) or unread (blue).
   */
  let {
    shape,
    name,
    avatarUrl = null,
    state = null,
    tint = null,
    topic = null,
    owner = null,
    project = null,
    progress = null,
    app = null,
    documentIcon = null,
  }: {
    shape: DockTileShape;
    name: string;
    avatarUrl?: string | null;
    state?: ActivityAvatarState | null;
    /** The owning agent's colour, for a topic chat bubble. */
    tint?: string | null;
    /** A topic chat's title and generated icon (`lucide:<name>`); TopicIcon shows initials without an icon. */
    topic?: { title: string; icon: string | null } | null;
    /** The agent badge of a topic chat or task. */
    owner?: { name: string; avatarUrl: string | null } | null;
    /** The project of a topic chat: a second, smaller badge beside the agent's. */
    project?: { name: string; avatarUrl: string | null; icon: unknown; color: string | null } | null;
    /** A task's completed share, 0 to 100; null without a step list. */
    progress?: number | null;
    app?: PackageConfigurationSummary | null;
    documentIcon?: DeliverableIconValue | null;
  } = $props();

  const running = $derived(state?.active ? 'active' : state?.background ? 'background' : null);
  const dot = $derived(state?.error ? 'error' : state?.attention ? 'attention' : state?.unread ? 'unread' : null);
</script>

{#if shape === 'agent'}
  <ActivityAvatar {name} {avatarUrl} {state} draggable={false} nativeTitle={false} class="dock-agent h-10 w-10" />
{:else if shape === 'app' && app}
  <span class="dock-app" data-dock-shape="app">
    <AppIcon app={app.app} src={app.icon_url} class="h-11 w-11" />
    {#if app.badge}<span class="dock-app-badge tabular-nums" data-testid="dock-app-badge">{app.badge}<span class="sr-only"> need you</span></span>{/if}
    {#if app.health_status && app.health_status !== 'ok'}<HealthDot status={app.health_status} class="absolute -bottom-0.5 -right-0.5" />{/if}
  </span>
{:else if shape === 'app'}
  <!-- An app's window whose app is not listed (yet): the icon its document has, in the app's shape. -->
  <span class="dock-app h-11 w-11 rounded-[22%] bg-inset text-secondary" data-dock-shape="app">
    <DeliverableIcon icon={documentIcon ? { ...documentIcon, alt: '' } : null} size="fill">
      {#snippet fallback()}<LayoutGrid class="h-5 w-5" aria-hidden="true" />{/snippet}
    </DeliverableIcon>
  </span>
{:else}
  <span
    class={`dock-tile dock-tile--${shape} ${progress !== null ? 'dock-tile--bar' : ''}`}
    style={tint ? `--dock-tint:${tint}` : undefined}
    data-dock-shape={shape}
    data-dock-running={running ?? undefined}
  >
    {#if running}
      <span class={`dock-orbit ${running === 'background' ? 'dock-orbit--background' : ''}`} data-testid="dock-tile-orbit" aria-hidden="true"><i></i></span>
    {/if}
    {#if shape === 'bubble'}
      <TopicIcon icon={topic?.icon ?? null} title={topic?.title ?? null} class="dock-topic h-7 w-7 text-sm tracking-tight" iconClass="h-5 w-5" />
    {:else if shape === 'task'}
      <ListChecks class="h-[18px] w-[18px]" aria-hidden="true" />
    {:else if shape === 'page'}
      <DeliverableIcon icon={documentIcon ? { ...documentIcon, alt: '' } : null} class="!h-5 !w-5">
        {#snippet fallback()}<FileText class="h-[18px] w-[18px]" aria-hidden="true" />{/snippet}
      </DeliverableIcon>
    {:else if shape === 'schedule'}
      <Clock class="h-5 w-5" aria-hidden="true" />
    {:else}
      <TriangleAlert class="h-5 w-5" aria-hidden="true" />
    {/if}
    {#if progress !== null}
      <span class="dock-bar" aria-hidden="true"><i style={`transform:scaleX(${Math.max(0, Math.min(100, progress)) / 100})`}></i></span>
    {/if}
    {#if owner}
      <span class="dock-owner"><AgentAvatar name={owner.name} avatarUrl={owner.avatarUrl} draggable={false} class="h-5 w-5 rounded-full" /></span>
    {/if}
    {#if project}
      <span class="dock-project" data-testid="dock-tile-project"><ProjectAvatar name={project.name} avatarUrl={project.avatarUrl} icon={project.icon} color={project.color} class="h-4 w-4" /></span>
    {/if}
    {#if dot}<span class={`dock-dot dock-dot--${dot}`} data-testid={`dock-tile-${dot}`} aria-hidden="true"></span>{/if}
  </span>
{/if}

<style>
  .dock-app { position: relative; display: grid; place-items: center; }
  .dock-app-badge {
    position: absolute; right: -6px; top: -5px; min-width: 18px; height: 18px; padding: 0 5px; border-radius: 9px;
    background: rgb(var(--color-danger)); color: white; font-size: 11px; font-weight: 600; line-height: 18px; text-align: center;
    box-shadow: 0 0 0 2px rgb(var(--color-chrome));
  }
  .dock-tile {
    position: relative; display: grid; place-items: center; width: 44px; height: 44px; border-radius: 12px;
    background: rgb(var(--color-surface)); border: 1px solid rgb(var(--color-separator)); color: rgb(var(--color-secondary));
  }
  .dock-tile--bubble {
    border: 0; border-radius: 16px 16px 16px 4px;
    background: color-mix(in srgb, var(--dock-tint, rgb(var(--color-muted))) 24%, rgb(var(--color-surface)));
    color: color-mix(in srgb, var(--dock-tint, rgb(var(--color-muted))) 80%, rgb(var(--color-foreground)));
    box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--dock-tint, rgb(var(--color-muted))) 35%, transparent);
  }
  /* The bubble is the icon's tile here: TopicIcon's own tile takes the bubble's tint instead of its grey. */
  .dock-tile--bubble :global(.dock-topic) { background: transparent; color: inherit; font-weight: 700; }
  .dock-tile--task, .dock-tile--schedule { border-radius: 9px; }
  .dock-tile--attention {
    border-radius: 9px; background: rgb(var(--color-warning) / 0.14); color: rgb(var(--color-warning));
    border-color: rgb(var(--color-warning) / 0.4);
  }
  .dock-tile--page { width: 36px; border-radius: 5px 12px 5px 5px; }
  .dock-tile--page::after {
    content: ''; position: absolute; right: -1px; top: -1px; width: 11px; height: 11px; border-radius: 0 12px 0 4px;
    background: linear-gradient(225deg, rgb(var(--color-chrome)) 50%, rgb(var(--color-separator)) 50%);
  }
  .dock-tile--bar > :global(svg) { margin-top: -6px; }
  .dock-bar {
    position: absolute; left: 7px; right: 7px; bottom: 5px; height: 4px; border-radius: 2px; overflow: hidden;
    background: rgb(var(--color-foreground) / 0.14);
  }
  .dock-bar i { display: block; height: 100%; background: rgb(var(--color-success)); transform-origin: left; }
  .dock-owner { position: absolute; right: -5px; bottom: -5px; border-radius: 9999px; box-shadow: 0 0 0 2px rgb(var(--color-chrome)); }
  .dock-project { position: absolute; left: -5px; bottom: -5px; border-radius: 22%; box-shadow: 0 0 0 2px rgb(var(--color-chrome)); }
  .dock-dot {
    position: absolute; right: -3px; top: -3px; width: 11px; height: 11px; border-radius: 50%;
    border: 2px solid rgb(var(--color-chrome));
  }
  .dock-dot--attention { background: rgb(var(--color-warning)); }
  .dock-dot--unread { background: rgb(var(--color-info)); }
  .dock-dot--error { background: rgb(var(--color-danger)); }
  /* ActivityAvatar's orbit drawn around the whole tile: a static ring mask over a spinning conic gradient,
     so only a transform animates (compositor), never the ring's paint. */
  .dock-orbit {
    --ring: var(--color-info);
    position: absolute; inset: -4px; border-radius: 15px; padding: 2px; overflow: hidden; pointer-events: none;
    -webkit-mask: linear-gradient(black 0 0) content-box, linear-gradient(black 0 0);
    mask: linear-gradient(black 0 0) content-box, linear-gradient(black 0 0);
    -webkit-mask-composite: xor; mask-composite: exclude;
  }
  .dock-tile--bubble .dock-orbit { border-radius: 19px 19px 19px 7px; }
  .dock-tile--task .dock-orbit, .dock-tile--schedule .dock-orbit, .dock-tile--attention .dock-orbit { border-radius: 12px; }
  .dock-orbit--background { --ring: var(--color-violet-tone); }
  .dock-orbit i {
    position: absolute; left: 50%; top: 50%; width: 200%; aspect-ratio: 1;
    background: conic-gradient(rgb(var(--ring)) 0 28%, rgb(var(--ring) / 0.22) 28% 100%);
    animation: dock-orbit-spin 1.2s linear infinite;
  }
  /* Explicit endpoints keep the animation on the compositor in WebKit (see ActivityAvatar). */
  @keyframes dock-orbit-spin {
    from { transform: translate(-50%, -50%) rotate(0deg); }
    to { transform: translate(-50%, -50%) rotate(360deg); }
  }
  @media (prefers-reduced-motion: reduce) {
    .dock-orbit i { animation: none; transform: translate(-50%, -50%) rotate(20deg); }
  }
</style>
