<script lang="ts">
  // The expanded Ongoing work drawer. Loaded on first open so the chat
  // critical path carries only the collapsed summary line.
  import TodoStatusDot from '$lib/components/TodoStatusDot.svelte';
  import OngoingWorkRow from './OngoingWorkRow.svelte';
  import type { BackgroundWorkGroup } from '$lib/ongoing-work';
  import type { TodoSnapshotItem } from '$lib/todos';
  import type { BackgroundWorkActionResult, BackgroundWorkItem } from '$lib/types/api';

  let {
    todos,
    hasWork,
    groups,
    truncated = false,
    expandedCommandId,
    onToggleExpanded,
    onViewSession,
    onActionApplied,
  }: {
    todos: TodoSnapshotItem[];
    hasWork: boolean;
    groups: BackgroundWorkGroup[];
    truncated?: boolean;
    expandedCommandId: string | null;
    onToggleExpanded: (workId: string) => void;
    onViewSession?: (sessionId: string) => void;
    onActionApplied: (item: BackgroundWorkItem, result: BackgroundWorkActionResult) => void;
  } = $props();
</script>

<!-- Grouped lists: one inset container per section, rows divided by hairlines. -->
<div class={`grid w-full max-w-full auto-rows-max grid-cols-[minmax(0,1fr)] max-h-[45vh] min-h-0 min-w-0 gap-2.5 overflow-x-hidden overflow-y-auto overscroll-contain border-t border-separator px-2.5 pb-2.5 pt-2 lg:max-h-72 ${hasWork && todos.length > 0 ? 'lg:grid-cols-2' : ''}`}>
  {#if todos.length > 0}
    <section class="min-h-0 min-w-0" aria-label="Todos">
      <h3 class="mb-1 px-1 text-xs font-semibold uppercase tracking-wide text-quiet">Todos</h3>
      <ul class="min-w-0 divide-y divide-separator overflow-x-hidden overflow-y-auto rounded-lg bg-inset/35 lg:max-h-60">
        {#each todos as todo}
          <li class="flex items-center gap-2 px-2.5 py-1.5 text-sm text-foreground">
            <TodoStatusDot status={todo.status} />
            <span class="min-w-0 flex-1 truncate" title={todo.content}>{todo.content}</span>
          </li>
        {/each}
      </ul>
    </section>
  {/if}

  {#if hasWork}
    <div class="min-h-0 min-w-0 space-y-2.5 overflow-x-hidden overflow-y-auto lg:max-h-60">
      {#if truncated}
        <p class="px-1 text-xs text-warning">Showing the most recent work only; older items are omitted.</p>
      {/if}
      {#each groups as group (group.id)}
        <section class="min-w-0" aria-label={group.label}>
          <h3 class="mb-1 px-1 text-xs font-semibold uppercase tracking-wide text-quiet">
            {group.label} <span class="tabular-nums">({group.items.length})</span>
          </h3>
          <div class="min-w-0 divide-y divide-separator overflow-hidden rounded-lg bg-inset/35">
            {#each group.items as item (`${item.kind}:${item.work_id}`)}
              <OngoingWorkRow
                {item}
                {onViewSession}
                {onActionApplied}
                expanded={expandedCommandId === item.work_id}
                onToggleExpanded={() => onToggleExpanded(item.work_id)}
              />
            {/each}
          </div>
        </section>
      {:else}
        <p class="px-1 py-2 text-xs text-quiet">No ongoing work in this conversation.</p>
      {/each}
    </div>
  {/if}
</div>
