/**
 * What is running or waiting for each chat, for the dock rings, the phone pill and Recent
 * conversations. Chat-local work (loops, goals, commands, delegates) comes from the background-work
 * projection; tasks and managed conversations come from the work store. Each item has one source.
 */
import { derived, type Readable } from 'svelte/store';
import { DASHBOARD_WORK_STATES } from '$lib/dashboard/home';
import { chatWorkFromWorkItems } from '$lib/ongoing-work';
import { backgroundWork } from '$lib/stores/backgroundWork';
import { workScope } from '$lib/stores/workItems';
import type { BackgroundWorkItem } from '$lib/types/api';

// The dashboard's own scope, so one read serves the lists and the rings.
const live = workScope({ states: DASHBOARD_WORK_STATES });

/** Tasks and managed conversations started from a chat. */
export const chatTaskWork: Readable<BackgroundWorkItem[]> = derived(live, (work) => chatWorkFromWorkItems(work.items));

export const chatWork: Readable<BackgroundWorkItem[]> = derived(
  [backgroundWork, chatTaskWork],
  ([local, tasks]) => [...local.items, ...tasks],
);
