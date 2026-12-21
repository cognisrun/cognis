/**
 * Standalone documents (hosted and offline publications) are never an owner's view, so they
 * show no live work and carry no realtime client or session: vite.standalone.config.ts
 * resolves `$lib/stores/workItems` to this module.
 */
import { readable } from 'svelte/store';
import type * as live from './workItems';

export type { ShownWorkItem, WorkAgent, WorkOriginRef } from './workItems';

export const PENDING_WORK_TTL_MS: typeof live.PENDING_WORK_TTL_MS = 3 * 60_000;
export const originKey: typeof live.originKey = (origin) => `${origin.type}:${origin.id}`;
export const workItemsFor: typeof live.workItemsFor = () => readable([]);
export const anchoredItems: typeof live.anchoredItems = (items, anchor) => items.filter((item) => item.origin?.anchor === anchor);
export const upsertWorkItem: typeof live.upsertWorkItem = () => {};
export const insertOptimisticWork: typeof live.insertOptimisticWork = () => {};
export const actOnWorkItem: typeof live.actOnWorkItem = () => Promise.reject(new Error('Live work is not available here.'));
export const workClock: typeof live.workClock = readable(Date.now());
export const workAgents: typeof live.workAgents = readable(new Map());
