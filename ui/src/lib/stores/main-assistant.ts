import { writable } from 'svelte/store';

import { api } from '$lib/api/client';

/** The person's main assistant, which leads the dock. Settings and Setup publish a change here. */
export const mainAssistantId = writable<string | null>(null);

export async function loadMainAssistant(): Promise<void> {
  // The dock keeps its usual order when this cannot be read.
  try { mainAssistantId.set((await api.setup.get()).main_assistant?.agent_id ?? null); } catch { /* next visit */ }
}
