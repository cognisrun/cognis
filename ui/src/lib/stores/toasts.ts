import { derived, writable, type Readable } from 'svelte/store';

import { createId } from '$lib/utils';

export type ToastVariant = 'success' | 'error' | 'warning' | 'info';

export interface ToastItem {
  id: string;
  title: string | null;
  message: string;
  variant: ToastVariant;
  duration: number;
  /** Optional follow-up: a link (the task a toast reports on) or an action such as Undo. */
  action: ToastAction | null;
  /**
   * An undo bar: a compact bar at the bottom centre with a countdown, for the
   * result of something the reader just did (Done · Undo, Not saved · Retry).
   */
  bar: boolean;
}

export type ToastAction = { label: string; href: string } | { label: string; run: () => void };

const toasts = writable<ToastItem[]>([]);
const timers = new Map<string, number>();

function scheduleRemoval(id: string, duration: number): void {
  if (typeof window === 'undefined' || duration <= 0) {
    return;
  }
  const existing = timers.get(id);
  if (existing !== undefined) {
    window.clearTimeout(existing);
  }
  timers.set(
    id,
    window.setTimeout(() => {
      removeToast(id);
    }, duration)
  );
}

export function addToast(
  message: string,
  variant: ToastVariant = 'info',
  duration = 4_000,
  title: string | null = null,
  action: ToastAction | null = null,
  bar = false
): string {
  const id = createId('toast');
  const item: ToastItem = {
    id,
    title,
    message,
    variant,
    duration,
    action,
    bar
  };
  toasts.update((items) => [item, ...items.filter((other) => !(bar && other.bar))]);
  scheduleRemoval(id, duration);
  return id;
}

/** Shows an undo bar, replacing the previous one: only the latest result can be undone from it. */
export function addUndoBar(
  message: string,
  options: { title?: string | null; variant?: ToastVariant; action?: ToastAction | null; duration?: number } = {}
): string {
  return addToast(message, options.variant ?? 'success', options.duration ?? 6_000, options.title ?? null, options.action ?? null, true);
}

export function removeToast(id: string): void {
  if (typeof window !== 'undefined') {
    const timer = timers.get(id);
    if (timer !== undefined) {
      window.clearTimeout(timer);
      timers.delete(id);
    }
  }
  toasts.update((items) => items.filter((item) => item.id !== id));
}

export function clearToasts(): void {
  if (typeof window !== 'undefined') {
    for (const timer of timers.values()) {
      window.clearTimeout(timer);
    }
  }
  timers.clear();
  toasts.set([]);
}

export const toastStore = {
  subscribe: toasts.subscribe
};

// Surfaces without the app shell (a shared document, an export) mount their own
// viewport. The app's viewport wins; otherwise the first local one shows the toasts.
const hosts = writable<Array<{ id: string; app: boolean }>>([]);

export function registerToastViewport(app: boolean): { active: Readable<boolean>; release: () => void } {
  const id = createId('toast-host');
  hosts.update((items) => [...items, { id, app }]);
  const active = derived(hosts, (items) => {
    const winner = items.find((item) => item.app) ?? items[0];
    return winner?.id === id;
  });
  return { active, release: () => hosts.update((items) => items.filter((item) => item.id !== id)) };
}
