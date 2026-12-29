<script lang="ts">
  /**
   * A task's pipeline stages in order (`WorkItem.stages`, docs/specs/work-board-v2.md §7):
   * each stage shows its label and its state as an icon plus text, never colour alone.
   */
  import { hscroll } from '$lib/dashboard/hscroll';
  import { statusPresentation } from '$lib/status';
  import type { WorkItemStage } from '$lib/types/api';
  import { stageStatus, type WorkCopy } from './work-item-view';

  let { stages, copy }: { stages: WorkItemStage[]; copy: WorkCopy } = $props();
</script>

<ol class="work-stages" aria-label={copy.stages} use:hscroll data-testid="work-stages">
  {#each stages as stage (stage.id)}
    {@const shown = statusPresentation(stageStatus(stage.state))}
    {@const label = copy.stageState[stage.state]}
    <li class="work-stage" class:current={stage.state === 'running' || stage.state === 'waiting'}
      data-stage={stage.id} data-stage-state={stage.state} title={`${stage.label}: ${label}`}>
      <span class="work-stage-icon {shown.textClass}" aria-hidden="true">{shown.icon}</span>
      <span class="work-stage-label">{stage.label}</span>
      <span class="sr-only">{label}</span>
    </li>
  {/each}
</ol>

<style>
  .work-stages {
    display: flex; gap: .25rem; margin: 0; padding: 0; list-style: none;
    overflow-x: auto; scrollbar-width: none; font-size: .75rem;
  }
  .work-stage {
    display: inline-flex; align-items: center; gap: .25rem; flex-shrink: 0;
    padding: .125rem .5rem; border-radius: 999px; white-space: nowrap;
    color: var(--work-muted, rgb(var(--color-muted)));
    background: color-mix(in srgb, var(--work-text, rgb(var(--color-foreground))) 5%, transparent);
  }
  .work-stage.current { color: var(--work-text, rgb(var(--color-foreground))); font-weight: 600; }
  .work-stage-icon { font-weight: 700; }
</style>
