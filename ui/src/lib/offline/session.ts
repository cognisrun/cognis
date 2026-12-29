import { writable } from 'svelte/store';
import { auth } from '$lib/stores/auth';
import { documentCoordination, CoordinationUnavailableError } from '$lib/document-coordination';
import { attachmentUploads } from '$lib/chat-v2/attachment-uploads';
import { clearTimelineMemory } from '$lib/chat-v2/timeline-controller.svelte';
import { linkPreviews } from '$lib/cognis-links';
import { installStartupReads, loadStartupReads, startupReads } from '$lib/api/startup-reads';
import { offlineCache } from './cache';
import { inspectRetainedData } from './quarantine';

export const deviceDataReady = writable(false);
export const deviceDataError = writable<string | null>(null);
let installed = false;
let transition = 0;

/** Historical export: session revocation no longer destroys retained work. */
export async function wipeAllDeviceData(): Promise<void> {
  attachmentUploads.reset();
  clearTimelineMemory();
  // What links and IDs showed was what the previous account may read.
  linkPreviews.clear();
  await offlineCache.setOwner(null);
}

/** Called before authenticated child pages mount; no storage permission prompts. */
export function installOfflineSession(): void {
  if (installed || typeof window === 'undefined') return;
  installed = true;
  installStartupReads();
  let boundOwner: string | null = null;
  let bindFailed = false;
  auth.subscribe((state) => {
    if (state.status !== 'authenticated' || !state.user?.email) return;
    const owner = state.user.email.trim().toLowerCase();
    // The same account verified again (after a resume lost storage) retries a bind that failed meanwhile.
    if (owner === boundOwner && !bindFailed) return;
    bindFailed = false;
    if (boundOwner !== null) linkPreviews.clear();
    boundOwner = owner;
    const generation = ++transition;
    deviceDataReady.set(false);
    deviceDataError.set(null);
    void (async () => {
      const coordination = documentCoordination();
      // A local namespace, not a network request: a provisionally shown account (stores/auth.ts) reads its
      // device data at once instead of waiting for the server's confirmation like account leases do.
      const lease = coordination.capture(false);
      await lease.validate();
      if (typeof indexedDB === 'undefined') throw new CoordinationUnavailableError();
      if (!lease.owner?.endsWith(`\n${owner}`)) throw new Error('Account verification changed');
      await offlineCache.setOwner(coordination.storageName('offline-cache', lease));
      await lease.validate();
      if (generation !== transition) return;
      // Before the dashboard and its windows mount, so their first reads join this one request.
      startupReads.start(lease.owner, lease.epoch, loadStartupReads);
      deviceDataReady.set(true);
      // Only a notice about data from before account namespaces; it does not gate this account's data.
      void inspectRetainedData().catch(() => undefined);
    })().catch((error) => {
      if (generation !== transition) return;
      bindFailed = true;
      deviceDataError.set(error instanceof Error ? error.message : 'Local storage unavailable');
    });
  });
  auth.onAnonymous(() => {
    ++transition;
    boundOwner = null;
    startupReads.stop();
    deviceDataReady.set(false);
    deviceDataError.set(null);
    void wipeAllDeviceData();
  });
}
