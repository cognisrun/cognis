import { loadInspectorPanels } from '$lib/components/inspector/inspector-panels-loader';

/**
 * A memoized loader for a component that stays off the chat critical path.
 * Render the result with `DeferredView`, which shows progress and a retry.
 * A failed load is forgotten so the retry imports again. A cancelled
 * preload resolves the import to undefined (app.html shows its recovery
 * screen), which counts as a failure here.
 */
export function lazyComponent<T>(name: string, load: () => Promise<{ default: T } | undefined>): () => Promise<T> {
  let request: Promise<T> | null = null;
  return () => {
    const current = request ??= load()
      .then(module => module?.default ?? Promise.reject(new Error(`${name} could not be loaded.`)));
    current.catch(() => { if (request === current) request = null; });
    return current;
  };
}

// The inspector's chunk failure stays inside the inspector (see inspector-panels-loader).
export const loadInspectorTabs = () => loadInspectorPanels().then(panels => panels.SharedInspectorTabs);
export const loadSurfaceSession = lazyComponent('The session view', () => import('$lib/components/chat-surface/SurfaceSession.svelte'));
export const loadRateLimitProviderSwitch = lazyComponent('The provider switch', () => import('$lib/components/chat/RateLimitProviderSwitch.svelte'));
export const loadManagedConversationControls = lazyComponent('The managed conversation controls', () => import('$lib/components/ManagedConversationControls.svelte'));
export const loadPendingInteractions = lazyComponent('The pending requests', () => import('$lib/components/chat-v2/ConversationPendingInteractions.svelte'));
export const loadQueuedMessagesPanel = lazyComponent('The queued messages', () => import('$lib/components/chat-v2/QueuedMessagesPanel.svelte'));
export const loadAttentionActionDialog = lazyComponent('The attention dialog', () => import('$lib/components/attention/AttentionActionDialog.svelte'));
