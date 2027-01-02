<script lang="ts">
  import Clock from 'lucide-svelte/icons/clock';
  import Sparkles from 'lucide-svelte/icons/sparkles';
  import LoaderCircle from 'lucide-svelte/icons/loader-circle';
  import { onMount, untrack } from 'svelte';
  import Button from './ui/Button.svelte';
  import type { TimelineScope } from '$lib/chat-v2/types';
  import { canDescribe, describeCommand, lacksDescription, loadDescriptions, withDescription } from '$lib/command-descriptions.svelte';
  import { isCancellation } from '$lib/document-coordination';
  import { addToast } from '$lib/stores/toasts';
  import LiveDots from './LiveDots.svelte';
  import { isActiveToolStatus, type ToolCallTimelineItem } from '$lib/timeline-render-model';
  import {
    backgroundChildState, delegationIsActive, delegationIsQueued, isPythonKernelResetTool, toolCallDisplayTitle,
    toolCallSubtitle, toolHeaderDuration,
  } from '$lib/tool-call-header';
  import { shouldShowPatchPreparationProgress } from '$lib/tool-call-progress';

  let {
    item: call, scope, expanded = false, controlsId, onclick, density = 'default',
    summaryMode = 'default', compactLabelMode, now, busy = false, focusOnMount = false,
  } = $props<{
    item: ToolCallTimelineItem;
    /** Where the call is shown; without it a missing description cannot be generated. */
    scope?: TimelineScope;
    expanded?: boolean;
    controlsId: string;
    onclick: (event: MouseEvent) => void;
    density?: 'default' | 'compact';
    summaryMode?: 'default' | 'command';
    compactLabelMode?: 'command' | 'description';
    now?: number;
    busy?: boolean;
    focusOnMount?: boolean;
  }>();
  let button: HTMLButtonElement;
  let localNow = $state(Date.now());
  let describing = $state(false);
  const item = $derived(withDescription(call, scope));
  const describable = $derived(canDescribe(item, scope));
  const undescribed = $derived(lacksDescription(item));
  $effect(() => {
    if (undescribed && scope) { const target = scope; untrack(() => void loadDescriptions(target)); }
  });
  async function describe(): Promise<void> {
    if (describing || !scope) return;
    describing = true;
    try {
      await describeCommand(call, scope);
    } catch (error) {
      if (!isCancellation(error)) addToast('The command could not be described. Try again.', 'error');
    } finally {
      describing = false;
    }
  }
  const subtitle = $derived(toolCallSubtitle(item));
  const duration = $derived(toolHeaderDuration(item, now ?? localNow));
  const command = $derived(typeof item.arguments?.command === 'string' ? item.arguments.command : item.toolName);
  const description = $derived(typeof item.arguments?.description === 'string' ? item.arguments.description.trim() : '');
  const compactLabel = $derived(compactLabelMode === 'description' ? description || command : command);
  const childState = $derived(backgroundChildState(item));
  const inBackground = $derived(childState === 'running');
  // A delegation that returned while its child kept working shows how the child ended.
  const shownStatus = $derived(childState === 'failed' || childState === 'cancelled' ? childState : item.status);
  const statusColor = $derived(inBackground ? 'text-info' : shownStatus === 'completed' ? 'text-success'
    : shownStatus === 'failed' ? 'text-danger'
    : shownStatus === 'denied' || shownStatus === 'waiting' || shownStatus === 'cancelled' ? 'text-warning' : 'text-info');
  const statusIcon = $derived(shownStatus === 'completed' ? '\u2713' : shownStatus === 'failed' ? '\u2717'
    : shownStatus === 'denied' ? '\u2298' : '');
  const isCompletedKernelReset = $derived(isPythonKernelResetTool(item)
    && (item.status === 'complete' || item.status === 'completed'));
  $effect(() => {
    if (now !== undefined || delegationIsQueued(item) || !(isActiveToolStatus(item.status) || delegationIsActive(item))) return;
    localNow = Date.now();
    const timer = window.setInterval(() => localNow = Date.now(), 1000);
    return () => window.clearInterval(timer);
  });
  onMount(() => {
    if (focusOnMount && document.activeElement === document.body) button.focus({ preventScroll: true });
  });
</script>

<div class="relative flex min-w-0 items-center transition hover:bg-surface-hover">
<button bind:this={button}
  class={`flex min-w-0 flex-1 text-left ${density === 'compact' ? 'items-center gap-2 px-3 py-2' : 'items-start gap-3 px-4 py-3 sm:items-center'}`}
  {onclick} type="button" aria-expanded={expanded} aria-controls={controlsId} aria-busy={busy}>
  <span class={`legacy-quiet shrink-0 text-quiet ${density === 'compact' ? 'text-[10px]' : 'text-xs'}`}>{expanded ? '\u25BC' : '\u25B6'}</span>
  {#if summaryMode === 'command' || compactLabelMode}
    <span class="command-scroll min-w-0 flex-1 overflow-x-auto overscroll-x-contain whitespace-nowrap font-mono text-xs text-foreground [-webkit-overflow-scrolling:touch]"
      data-testid="tool-command-summary-scroll" title={compactLabel}>
      <span class="inline-block min-w-max font-mono"><span class="text-syntax-string">$</span>
        {compactLabelMode ? compactLabel : command.replace(/\s*\n\s*/g, ' ↵ ').trim()}
      </span>
    </span>
  {:else}
    <span class="min-w-0 flex flex-1 flex-col gap-0.5 sm:flex-row sm:items-center sm:gap-3">
      <span class="min-w-0 font-semibold text-cyan-tone [overflow-wrap:anywhere]" title={item.toolName}>{toolCallDisplayTitle(item)}</span>
      {#if subtitle}<span class="min-w-0 text-xs text-muted sm:flex-1 sm:truncate">{subtitle}</span>{/if}
    </span>
  {/if}
  <span class={`flex shrink-0 items-center gap-1.5 self-start text-xs font-medium ${statusColor} sm:self-auto`}>
    {#if item.status === 'waiting'}
      <Clock class="h-3.5 w-3.5" aria-hidden="true" /><span>Waiting for approval</span>
    {:else if delegationIsQueued(item)}
      <Clock class="h-3.5 w-3.5" aria-hidden="true" /><span>Queued</span>
    {:else if isActiveToolStatus(item.status)}
      <LiveDots inline={true} size="sm" tone="sky" />
      <span class="sr-only">{shouldShowPatchPreparationProgress(item) ? 'Preparing' : 'Running'}</span>
    {:else if inBackground}
      <LiveDots inline={true} size="sm" tone="sky" />
      <span class:sr-only={density === 'compact'}>In background</span>
    {:else if isCompletedKernelReset}
      <span aria-hidden="true">&#x21bb;</span>
      <span>Kernel reset</span>
    {:else}
      <span>{statusIcon}</span>
      <span class:sr-only={density === 'compact'}>{shownStatus === 'denied' ? 'Denied' : shownStatus}</span>
    {/if}
    {#if duration}<span class="legacy-quiet text-quiet">{duration}</span>{/if}
  </span>
</button>
{#if describable}
  <!-- On a phone it sits under the status, beside the command; elsewhere at the end of the row. -->
  <Button variant="ghost" size="glyph" class={density === 'compact' ? '-my-2' : 'absolute bottom-0 right-1 sm:static sm:mr-1'}
    aria-label="Describe command" title="Describe command" aria-busy={describing} disabled={describing} onclick={() => void describe()}>
    {#if describing}<LoaderCircle class="h-4 w-4 animate-spin" aria-hidden="true" />{:else}<Sparkles class="h-4 w-4" aria-hidden="true" />{/if}
  </Button>
{/if}
</div>

<style>
  .command-scroll { scrollbar-width: none; }
  .command-scroll::-webkit-scrollbar { display: none; width: 0; height: 0; }
</style>
