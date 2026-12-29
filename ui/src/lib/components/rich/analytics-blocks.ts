// Metric, data table, filter, proposal and work list renderers load when their block mounts,
// while its data loads.
// Once loaded they render synchronously, so a block that receives its data never shows an empty
// pending state first and moves the blocks below it.
import type { Component } from 'svelte';

type BlockModule = { default: Component<{ block: Record<string, unknown> }> } | undefined;

const filter = () => import('./blocks/FilterBlock.svelte') as Promise<BlockModule>;
const work = () => import('./blocks/WorkBlocks.svelte') as Promise<BlockModule>;
const LOADERS: Record<string, () => Promise<BlockModule>> = {
  metric: () => import('./blocks/MetricBlock.svelte') as Promise<BlockModule>,
  data_table: () => import('./blocks/DataTableBlock.svelte') as Promise<BlockModule>,
  select: filter,
  date_range: filter,
  toggle: filter,
  search: filter,
  segmented: filter,
  proposal: work,
  work_list: work,
  item_filter: () => import('./blocks/ItemFilterBlock.svelte') as Promise<BlockModule>,
};

const loaded = new Map<string, NonNullable<BlockModule>>();
const pending = new Map<string, Promise<BlockModule>>();

/** The renderer for an analytics block type once it is loaded. */
export function loadedAnalyticsBlock(type: string): NonNullable<BlockModule> | undefined {
  return loaded.get(type);
}

/** Load the renderer for an analytics block type; null for other types. */
export function loadAnalyticsBlock(type: string): Promise<BlockModule> | null {
  const loader = LOADERS[type];
  if (!loader) return null;
  const ready = loaded.get(type);
  if (ready) return Promise.resolve(ready);
  let request = pending.get(type);
  if (!request) {
    // Vite resolves a failed chunk to undefined when the app's preloadError handler cancels it.
    request = loader().then((module) => {
      if (module?.default) loaded.set(type, module);
      return module;
    }).finally(() => pending.delete(type));
    pending.set(type, request);
  }
  return request;
}
