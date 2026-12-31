import { wsClient } from '$lib/ws/client';

/**
 * Call `refresh` when what others shared may have changed: a new notification, or the
 * person returning to the window. Returns the unsubscribe function.
 */
export function onSharesChanged(refresh: () => void): () => void {
  const stop = wsClient.subscribe((event) => {
    if (event.type === 'inbox_changed') refresh();
  });
  const visible = () => {
    if (document.visibilityState === 'visible') refresh();
  };
  document.addEventListener('visibilitychange', visible);
  return () => {
    stop();
    document.removeEventListener('visibilitychange', visible);
  };
}
