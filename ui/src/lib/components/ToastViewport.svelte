<script lang="ts">
  import AlertCircle from 'lucide-svelte/icons/alert-circle';
  import CheckCircle2 from 'lucide-svelte/icons/check-circle-2';
  import Info from 'lucide-svelte/icons/info';
  import TriangleAlert from 'lucide-svelte/icons/triangle-alert';
  import X from 'lucide-svelte/icons/x';
  import { onDestroy, untrack } from 'svelte';

  import Button from '$lib/components/ui/Button.svelte';
  import { registerToastViewport, removeToast, toastStore, type ToastItem } from '$lib/stores/toasts';

  /** A viewport inside a surface without the app shell; it yields to the app's viewport. */
  let { local = false }: { local?: boolean } = $props();
  // Where a viewport lives does not change during its life.
  const host = registerToastViewport(untrack(() => !local));
  const active = host.active;
  onDestroy(host.release);

  const variants = {
    success: {
      className: 'border-success-border bg-success-subtle text-success',
      icon: CheckCircle2
    },
    error: {
      className: 'border-danger-border bg-danger-subtle text-danger',
      icon: AlertCircle
    },
    warning: {
      className: 'border-accent/40 bg-accent-subtle text-accent',
      icon: TriangleAlert
    },
    info: {
      className: 'border-accent/40 bg-accent-subtle text-accent',
      icon: Info
    }
  } as const;

  function variantConfig(toast: ToastItem) {
    return variants[toast.variant];
  }

  let cards = $derived($toastStore.filter((toast) => !toast.bar));
  let bar = $derived($toastStore.find((toast) => toast.bar));
</script>

{#if $active && cards.length > 0 && !local}
  <!-- Above dialogs and document overlays, so errors raised inside a dialog stay visible; below tooltips. -->
  <div
    aria-live="polite"
    class="app-floating-top-overlay pointer-events-none z-[2147483200] flex w-auto max-w-[22rem] flex-col gap-3 sm:left-auto sm:w-[22rem]"
    data-testid="toast-viewport"
  >
    {#each cards as toast (toast.id)}
      {@const config = variantConfig(toast)}
      {@const Icon = config.icon}
      <div
        class={`pointer-events-auto flex w-full items-start gap-3 rounded-2xl border px-4 py-3 text-left shadow-card backdrop-blur ${config.className}`}
        data-toast-variant={toast.variant}
      >
        <Icon class="mt-0.5 h-5 w-5 shrink-0" />
        <div class="min-w-0 flex-1">
          {#if toast.title}
            <p class="font-medium">{toast.title}</p>
          {/if}
          {#if toast.message}
            <p class={`line-clamp-3 break-words text-sm leading-6 ${toast.title ? 'mt-1 opacity-90' : ''}`}>{toast.message}</p>
          {/if}
          {#if toast.action && 'href' in toast.action}
            <a class="mt-1 inline-block text-sm font-medium underline underline-offset-2" href={toast.action.href} onclick={() => removeToast(toast.id)}>{toast.action.label}</a>
          {:else if toast.action}
            {@const action = toast.action}
            <Button variant="link" size="inline" class="mt-1 text-sm font-medium text-current underline underline-offset-2" onclick={() => { removeToast(toast.id); action.run(); }}>{action.label}</Button>
          {/if}
        </div>
        <Button class="-mr-2 -mt-1 shrink-0" size="icon" variant="ghost" aria-label="Dismiss notification" onclick={() => removeToast(toast.id)}>
          <X class="h-4 w-4" />
        </Button>
      </div>
    {/each}
  </div>
{/if}

<div class="undo-bar-region" aria-live="polite" aria-atomic="true">
  {#if $active && bar}
    {@const action = bar.action}
    {#key bar.id}
      <div class="undo-bar" data-toast-variant={bar.variant} data-testid="undo-bar" role={bar.variant === 'error' ? 'alert' : 'status'}>
        {#if bar.variant === 'error'}<AlertCircle class="undo-bar-icon error" size={18} aria-hidden="true" />{:else}<CheckCircle2 class="undo-bar-icon" size={18} aria-hidden="true" />{/if}
        <p class="undo-bar-text">{#if bar.title}<b>{bar.title}</b>{' '}{/if}{bar.message}</p>
        {#if action && 'run' in action}
          <Button variant="ghost" class="undo-bar-action" onclick={() => { const run = action.run; removeToast(bar.id); run(); }}>{action.label}</Button>
        {/if}
        <Button variant="ghost" size="icon" class="undo-bar-close" aria-label="Dismiss" onclick={() => removeToast(bar.id)}><X size={16} /></Button>
        {#if bar.duration > 0}<span class="undo-bar-timer" style:animation-duration={`${bar.duration}ms`} aria-hidden="true"></span>{/if}
      </div>
    {/key}
  {/if}
</div>

<style>
  .undo-bar-region {
    position: fixed;
    z-index: 2147483200;
    left: 50%;
    bottom: calc(var(--app-safe-area-bottom, 0px) + 1.25rem);
    transform: translateX(-50%);
    width: min(28rem, calc(100vw - 1.5rem));
    pointer-events: none;
  }
  .undo-bar {
    --bar-ink: var(--rich-surface-solid, rgb(var(--color-canvas)));
    position: relative;
    display: flex;
    align-items: center;
    gap: 0.625rem;
    min-height: 3.25rem;
    padding: 0.25rem 0.25rem 0.25rem 0.875rem;
    overflow: hidden;
    border-radius: 0.875rem;
    background: var(--rich-text, rgb(var(--color-foreground)));
    color: var(--bar-ink);
    box-shadow: var(--shadow-overlay, var(--rich-shadow-lg, 0 8px 28px color-mix(in srgb, black 28%, transparent)));
    font-family: var(--rich-font-sans, inherit);
    pointer-events: auto;
    animation: undo-bar-in 160ms ease-out;
  }
  .undo-bar :global(.undo-bar-icon) { flex: none; color: color-mix(in srgb, rgb(var(--color-success, 22 163 74)) 70%, var(--bar-ink)); }
  .undo-bar :global(.undo-bar-icon.error) { color: color-mix(in srgb, rgb(var(--color-danger, 220 38 38)) 70%, var(--bar-ink)); }
  .undo-bar-text { flex: 1; min-width: 0; margin: 0; font-size: 0.875rem; line-height: 1.35; overflow-wrap: anywhere; }
  .undo-bar-text b { font-weight: 600; }
  .undo-bar :global(.undo-bar-action) {
    min-height: 44px;
    color: color-mix(in srgb, var(--rich-accent, rgb(var(--color-accent))) 55%, var(--bar-ink));
    font-weight: 700;
  }
  .undo-bar :global(.undo-bar-close) { min-width: 44px; min-height: 44px; color: inherit; opacity: 0.7; }
  .undo-bar-timer {
    position: absolute;
    left: 0;
    bottom: 0;
    height: 3px;
    width: 100%;
    transform-origin: left;
    background: color-mix(in srgb, var(--rich-accent, rgb(var(--color-accent))) 60%, var(--bar-ink));
    animation-name: undo-bar-timer;
    animation-timing-function: linear;
    animation-fill-mode: forwards;
  }
  @keyframes undo-bar-in { from { opacity: 0; transform: translateY(0.5rem); } }
  @keyframes undo-bar-timer { to { transform: scaleX(0); } }
  @media (prefers-reduced-motion: reduce) {
    .undo-bar { animation: none; }
    .undo-bar-timer { display: none; }
  }
</style>
