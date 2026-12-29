import { version as appVersion } from '$app/environment';
import { get, readable, writable } from 'svelte/store';

/**
 * PWA lifecycle stores + helpers.
 *
 * - `installPromptAvailable`: true when the browser has fired `beforeinstallprompt`
 *   and we've stashed the event. Components can call `promptInstall()` to trigger.
 * - `displayMode`: 'standalone' | 'browser' — detects whether the app is launched
 *   from the home screen / installed app vs a regular tab.
 * - `updatePending`: a newer build is installed (waiting worker) or already
 *   activated by another window while this page still runs the old build. It is
 *   applied only at a natural boundary (see `applyPendingUpdateIfSafe`), never
 *   immediately on resume or focus.
 * - `updateOffered`: a pending update has waited long enough to say so. The person
 *   may apply it at once (`applyUpdateNow`) or put the offer away for a few hours.
 * - `isIosSafari`: true on iOS Safari where Add-to-Home-Screen is manual.
 */

// --- Install prompt (Android/Chrome/Edge) ---------------------------------

interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: 'accepted' | 'dismissed'; platform: string }>;
}

let deferredPrompt: BeforeInstallPromptEvent | null = null;

const INSTALL_DISMISS_KEY = 'cognis-pwa-install-dismissed-until';
const INSTALL_DISMISS_TTL_MS = 30 * 24 * 60 * 60 * 1000;

export const installPromptAvailable = writable(false);

export const updatePending = writable(false);

export const updateOffered = writable(false);

// A morning of steady work may never reach a boundary; after this long the person is asked instead.
const UPDATE_OFFER_AFTER_MS = 10 * 60_000;
const UPDATE_OFFER_SNOOZE_MS = 4 * 60 * 60_000;
let pendingSince: number | null = null;
let offerSnoozedUntil = 0;

function refreshUpdateOffer(): void {
  const now = Date.now();
  updateOffered.set(pendingSince !== null && now - pendingSince >= UPDATE_OFFER_AFTER_MS && now >= offerSnoozedUntil);
}

/** Put the offer away; the update still applies by itself at the next boundary. */
export function snoozeUpdateOffer(): void {
  offerSnoozedUntil = Date.now() + UPDATE_OFFER_SNOOZE_MS;
  refreshUpdateOffer();
}

const UPDATE_RELOAD_TIMEOUT_MS = 5000;
const SERVICE_WORKER_MESSAGE_TIMEOUT_MS = 1000;

let waitingUpdateWorker: ServiceWorker | null = null;
// Another window activated the new worker; this page still runs the old build.
let activatedElsewhere = false;
let controllerChangeObserverInstalled = false;
let serviceWorkerMessageObserverInstalled = false;

type ServiceWorkerVersionReply = {
  type?: string;
  version?: unknown;
};

type ServiceWorkerClientMessage = {
  type?: string;
  version?: unknown;
};

function hasActiveServiceWorkerController(): boolean {
  return typeof navigator !== 'undefined'
    && 'serviceWorker' in navigator
    && Boolean(navigator.serviceWorker.controller);
}

function setWaitingUpdateWorker(worker: ServiceWorker | null): void {
  if (worker && worker !== waitingUpdateWorker) reloadStayed = false;
  waitingUpdateWorker = worker;
  const pending = activatedElsewhere || (Boolean(worker) && hasActiveServiceWorkerController());
  updatePending.set(pending);
  pendingSince = pending ? pendingSince ?? Date.now() : null;
  refreshUpdateOffer();
  if (pending) applyPendingUpdateIfSafe('window');
}

function observeServiceWorkerControllerChange(): void {
  if (controllerChangeObserverInstalled) return;
  if (typeof navigator === 'undefined' || !('serviceWorker' in navigator)) return;
  if (typeof navigator.serviceWorker.addEventListener !== 'function') return;
  controllerChangeObserverInstalled = true;
  navigator.serviceWorker.addEventListener('controllerchange', () => {
    setWaitingUpdateWorker(null);
  });
}

// Pages of builds before boundary updates reload at once on the older COGNIS_SW_UPDATED message, so
// the worker announces activation under a name they ignore.
export const SW_ACTIVATED_MESSAGE = 'COGNIS_SW_ACTIVATED';

/** A new worker took over this page; reload only at the next boundary. */
export function handleServiceWorkerClientMessage(data: ServiceWorkerClientMessage | undefined): boolean {
  if (data?.type !== SW_ACTIVATED_MESSAGE) return false;
  // A page that already runs the activated build (a launch that activated the worker) has nothing to apply.
  if (data.version === appVersion) return true;
  activatedElsewhere = true;
  setWaitingUpdateWorker(null);
  return true;
}

function observeServiceWorkerMessages(): void {
  if (serviceWorkerMessageObserverInstalled) return;
  if (typeof navigator === 'undefined' || !('serviceWorker' in navigator)) return;
  if (typeof navigator.serviceWorker.addEventListener !== 'function') return;
  serviceWorkerMessageObserverInstalled = true;
  navigator.serviceWorker.addEventListener('message', (event) => {
    handleServiceWorkerClientMessage(event.data as ServiceWorkerClientMessage | undefined);
  });
}

async function resolveCurrentWaitingUpdateWorker(): Promise<ServiceWorker | null> {
  if (typeof navigator === 'undefined' || !('serviceWorker' in navigator)) return null;
  try {
    const registration = await navigator.serviceWorker.getRegistration?.();
    if (registration) {
      setWaitingUpdateWorker(registration.waiting ?? null);
      return registration.waiting ?? null;
    }
  } catch {
    // Fall back to the worker observed during registration; update activation is best-effort.
  }
  return waitingUpdateWorker;
}

function reconcileWaitingUpdateWorker(registration: ServiceWorkerRegistration): void {
  setWaitingUpdateWorker(
    hasActiveServiceWorkerController()
      ? registration.waiting ?? null
      : null,
  );
}

function observeInstallingWorker(
  registration: ServiceWorkerRegistration,
  worker: ServiceWorker,
): void {
  reconcileWaitingUpdateWorker(registration);
  worker.addEventListener('statechange', () => {
    reconcileWaitingUpdateWorker(registration);
  });
}

function observeServiceWorkerRegistration(registration: ServiceWorkerRegistration): void {
  reconcileWaitingUpdateWorker(registration);

  if (registration.installing) {
    observeInstallingWorker(registration, registration.installing);
  }

  registration.addEventListener('updatefound', () => {
    if (registration.installing) {
      observeInstallingWorker(registration, registration.installing);
    }
  });
}

function postServiceWorkerMessageWithReply(
  worker: ServiceWorker,
  message: Record<string, unknown>,
  timeoutMs = SERVICE_WORKER_MESSAGE_TIMEOUT_MS,
): Promise<ServiceWorkerVersionReply | null> {
  if (typeof window === 'undefined' || typeof MessageChannel === 'undefined') {
    return Promise.resolve(null);
  }

  return new Promise((resolve) => {
    const channel = new MessageChannel();
    let settled = false;
    const finish = (reply: ServiceWorkerVersionReply | null) => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timeout);
      channel.port1.onmessage = null;
      channel.port1.close();
      channel.port2.close();
      resolve(reply);
    };
    const timeout = window.setTimeout(() => finish(null), timeoutMs);
    channel.port1.onmessage = (event) => finish(event.data as ServiceWorkerVersionReply | null);
    channel.port1.start?.();

    try {
      worker.postMessage(message, [channel.port2]);
    } catch {
      finish(null);
    }
  });
}

async function serviceWorkerVersion(worker: ServiceWorker | null | undefined): Promise<string | null> {
  if (!worker) return null;
  const reply = await postServiceWorkerMessageWithReply(worker, { type: 'GET_VERSION' });
  return reply?.type === 'VERSION' && typeof reply.version === 'string' ? reply.version : null;
}

async function waitForControllerChange(targetVersion: string | null): Promise<boolean> {
  if (typeof navigator === 'undefined' || !('serviceWorker' in navigator)) return false;
  if (typeof navigator.serviceWorker.addEventListener !== 'function') return false;

  return new Promise((resolve) => {
    let settled = false;
    const cleanup = () => {
      window.clearTimeout(timeout);
      navigator.serviceWorker.removeEventListener?.('controllerchange', handleControllerChange);
    };
    const finish = (activated: boolean) => {
      if (settled) return;
      settled = true;
      cleanup();
      resolve(activated);
    };
    const timeout = window.setTimeout(() => finish(false), UPDATE_RELOAD_TIMEOUT_MS);
    const handleControllerChange = () => {
      void (async () => {
        if (!targetVersion) {
          finish(true);
          return;
        }
        const controllerVersion = await serviceWorkerVersion(navigator.serviceWorker.controller);
        finish(controllerVersion === targetVersion);
      })();
    };

    navigator.serviceWorker.addEventListener('controllerchange', handleControllerChange, { once: true });
  });
}



function installPromptEligiblePath(pathname: string): boolean {
  return pathname === '/getting-started' || pathname === '/login' || pathname === '/setup';
}

export function isInstallPromptDismissed(): boolean {
  if (typeof window === 'undefined') return false;
  const raw = window.localStorage.getItem(INSTALL_DISMISS_KEY);
  if (!raw) return false;
  const until = Number(raw);
  if (!Number.isFinite(until)) {
    window.localStorage.removeItem(INSTALL_DISMISS_KEY);
    return false;
  }
  if (until <= Date.now()) {
    window.localStorage.removeItem(INSTALL_DISMISS_KEY);
    return false;
  }
  return true;
}

export function dismissInstallPromptForNow(): void {
  if (typeof window === 'undefined') return;
  window.localStorage.setItem(INSTALL_DISMISS_KEY, String(Date.now() + INSTALL_DISMISS_TTL_MS));
  installPromptAvailable.set(false);
}

// --- update boundaries ------------------------------------------------------
//
// A returning user is never interrupted by a reload just because a new build
// exists. A pending update is applied only:
//   - right after a cold start or a return from more than LONG_HIDDEN_MS in the
//     background (iOS often discards such a page anyway), until the first
//     input, including when the update check started by that return finishes;
//   - on the dashboard after DASHBOARD_IDLE_MS without input;
// and never while the page holds input that only it has, an open dialog/sheet, or a
// recording (`updateApplyBlocked`). The reload saves composer drafts, keeps the
// current route and restores the open windows, so neither a window nor a saved draft
// holds an update back at a start; on an idle dashboard an open window does, since
// someone may be reading it. One that still waits is offered after UPDATE_OFFER_AFTER_MS.

const LONG_HIDDEN_MS = 30 * 60_000;
const DASHBOARD_IDLE_MS = 2 * 60_000;
const BOUNDARY_WINDOW_MS = 20_000;
const IDLE_CHECK_PERIOD_MS = 15_000;

let hiddenAt: number | null = null;
let lastInteractionAt = Date.now();
// Page load is a cold start: the boundary is open until the first input.
let boundaryOpenUntil = Date.now() + BOUNDARY_WINDOW_MS;
let updateApplying = false;
// The last reload did not happen (a draft could not be saved): an idle page does not try the same again.
let reloadStayed = false;

type UpdateBoundary = 'window' | 'dashboard-idle';

// A dashboard window is a non-modal dialog that a reload restores.
const OPEN_WINDOW_SELECTOR = '[role="dialog"][aria-modal="false"]:not([data-minimized="true"])';
const BLOCKING_UI_SELECTOR = 'dialog[open], [role="dialog"]:not([aria-modal="false"]), [role="alertdialog"], [aria-modal="true"], [data-update-hold]';

/** Text a reload brings back (a saved draft) or nobody misses (a search). */
function textSurvivesReload(field: HTMLTextAreaElement | HTMLInputElement): boolean {
  return field.hasAttribute('data-draft-persisted') || field.type === 'search';
}

function formControlChanged(control: Element): boolean {
  if (control instanceof HTMLSelectElement) {
    return Array.from(control.options).some((option) => option.selected !== option.defaultSelected);
  }
  if (control instanceof HTMLInputElement && (control.type === 'checkbox' || control.type === 'radio')) {
    return control.checked !== control.defaultChecked;
  }
  return false;
}

/** True when a reload now could lose or interrupt something the user is doing. */
export function updateApplyBlocked(root: Document = document): boolean {
  if (root.querySelector(BLOCKING_UI_SELECTOR)) return true;
  for (const field of root.querySelectorAll<HTMLTextAreaElement | HTMLInputElement>('textarea, input')) {
    if (field instanceof HTMLInputElement && !/^(?:text|search|url|email|tel|number|)$/.test(field.type)) continue;
    if (field.value.trim() && !textSurvivesReload(field)) return true;
  }
  for (const editable of root.querySelectorAll<HTMLElement>('[contenteditable]:not([contenteditable="false"])')) {
    if (editable.textContent?.trim()) return true;
  }
  for (const control of root.querySelectorAll('form select, form input[type="checkbox"], form input[type="radio"]')) {
    if (formControlChanged(control)) return true;
  }
  return false;
}

// Single-line fields the person typed in: a filled settings form holds values nobody typed here.
const typedFields = new Set<HTMLInputElement>();

/** True when a reload the person asks for would lose text only this page has, or a running recording. */
export function updateWouldLoseInput(root: Document = document): boolean {
  if (root.querySelector('[data-update-hold]')) return true;
  for (const field of typedFields) {
    if (!field.isConnected) typedFields.delete(field);
    else if (field.value.trim() && !textSurvivesReload(field)) return true;
  }
  for (const field of root.querySelectorAll<HTMLTextAreaElement>('textarea')) {
    if (field.value.trim() && !field.readOnly && !textSurvivesReload(field)) return true;
  }
  for (const editable of root.querySelectorAll<HTMLElement>('[contenteditable]:not([contenteditable="false"])')) {
    if (editable.textContent?.trim()) return true;
  }
  return false;
}

/** Resolves to 'leaving' once the page goes; anything else means it stayed. */
async function reloadKeepingDrafts(): Promise<unknown> {
  const reloadApp = (window as Window & { __cognisReloadApp?: () => Promise<unknown> }).__cognisReloadApp;
  if (reloadApp) return reloadApp();
  window.location.reload();
  return 'leaving';
}

/** Activate the new build and reload while `stillSafe` holds; true once the page is leaving. */
async function applyAndLeave(stillSafe: () => boolean): Promise<boolean> {
  updateApplying = true;
  const since = pendingSince;
  const worker = waitingUpdateWorker;
  let reload: Promise<unknown> | undefined;
  try {
    await applyUpdate(() => { reload = reloadKeepingDrafts(); }, stillSafe);
    if (reload && await reload === 'leaving') return true;
  } catch { /* The page stayed. */ }
  updateApplying = false;
  // A reload that did not happen is not tried again at once: the next boundary or the person decides.
  if (reload) {
    recordInteraction();
    reloadStayed = true;
  }
  if (reload || (worker && !waitingUpdateWorker)) {
    // The new worker is in charge while this page still runs the old build: the update still waits.
    activatedElsewhere = true;
    pendingSince = since;
    setWaitingUpdateWorker(null);
  }
  return false;
}

/**
 * Apply the pending update because the person asked for it, whatever is open. `unsaved`: text only this
 * page has would be lost and `anyway` was not given. `failed`: the page stayed and still runs the old build.
 */
export async function applyUpdateNow(anyway = false): Promise<'leaving' | 'unsaved' | 'failed'> {
  // Asked again right before the reload: the new worker takes a moment, and typing goes on.
  const safe = () => anyway || !updateWouldLoseInput();
  if (!safe()) return 'unsaved';
  if (updateApplying) return 'failed';
  // Nothing can be typed from the tap on: what would be lost is what the person was asked about.
  const root = document.documentElement;
  root.inert = true;
  try {
    if (await applyAndLeave(safe)) return 'leaving';
  } finally {
    root.inert = false;
  }
  return safe() ? 'failed' : 'unsaved';
}

function atUpdateBoundary(boundary: UpdateBoundary): boolean {
  if (typeof document === 'undefined' || document.visibilityState !== 'visible') return false;
  const now = Date.now();
  if (boundary === 'window' && now > boundaryOpenUntil) return false;
  if (boundary === 'dashboard-idle'
    && (window.location.pathname !== '/' || now - lastInteractionAt < DASHBOARD_IDLE_MS || reloadStayed || document.querySelector(OPEN_WINDOW_SELECTOR))) return false;
  return !updateApplyBlocked();
}

function applyPendingUpdateIfSafe(boundary: UpdateBoundary): void {
  if (updateApplying || !get(updatePending) || !atUpdateBoundary(boundary)) return;
  // Activation and the reload are each re-checked: input during the async steps leaves the update pending.
  // While the reload is under way (its draft flush is async) no second one starts.
  void applyAndLeave(() => atUpdateBoundary(boundary));
}

function openUpdateBoundary(): void {
  boundaryOpenUntil = Date.now() + BOUNDARY_WINDOW_MS;
  applyPendingUpdateIfSafe('window');
}

function recordInteraction(): void {
  lastInteractionAt = Date.now();
  boundaryOpenUntil = 0;
}

if (typeof window !== 'undefined') {
  for (const type of ['pointerdown', 'keydown', 'wheel', 'touchstart', 'input']) {
    window.addEventListener(type, () => { recordInteraction(); reloadStayed = false; }, { capture: true, passive: true });
  }
  window.addEventListener('input', (event) => {
    const field = event.target;
    if (field instanceof HTMLInputElement && /^(?:text|url|email|tel|number|password)$/.test(field.type)) typedFields.add(field);
  }, { capture: true, passive: true });
}

if (typeof window !== 'undefined') {
  window.addEventListener('beforeinstallprompt', (event) => {
    if (!installPromptEligiblePath(window.location.pathname) || isInstallPromptDismissed()) {
      deferredPrompt = null;
      installPromptAvailable.set(false);
      return;
    }
    event.preventDefault();
    deferredPrompt = event as BeforeInstallPromptEvent;
    installPromptAvailable.set(true);
  });

  window.addEventListener('appinstalled', () => {
    deferredPrompt = null;
    installPromptAvailable.set(false);
  });
}

/**
 * Trigger the stashed install prompt. Returns the outcome or null if unavailable.
 */
export async function promptInstall(): Promise<'accepted' | 'dismissed' | null> {
  if (!deferredPrompt) return null;
  try {
    await deferredPrompt.prompt();
    const choice = await deferredPrompt.userChoice;
    deferredPrompt = null;
    installPromptAvailable.set(false);
    if (choice.outcome === 'dismissed') {
      dismissInstallPromptForNow();
    }
    return choice.outcome;
  } catch {
    return null;
  }
}

// --- Display mode (standalone vs browser) ---------------------------------

export function detectDisplayMode(): 'standalone' | 'browser' {
  if (typeof window === 'undefined') return 'browser';
  const mq = window.matchMedia?.('(display-mode: standalone)');
  // iOS Safari exposes navigator.standalone instead of display-mode media query.
  const iosStandalone = (window.navigator as Navigator & { standalone?: boolean }).standalone === true;
  if (mq?.matches || iosStandalone) return 'standalone';
  return 'browser';
}

export const displayMode = readable<'standalone' | 'browser'>(detectDisplayMode(), (set) => {
  if (typeof window === 'undefined') return;
  const mq = window.matchMedia?.('(display-mode: standalone)');
  const update = () => set(detectDisplayMode());
  mq?.addEventListener?.('change', update);
  return () => mq?.removeEventListener?.('change', update);
});

// --- iOS detection --------------------------------------------------------

export function isIosSafari(): boolean {
  if (typeof navigator === 'undefined') return false;
  const ua = navigator.userAgent || '';
  const platform = navigator.platform || '';
  const maxTouchPoints = navigator.maxTouchPoints || 0;
  const isIos = (/iPad|iPhone|iPod/.test(ua) || (platform === 'MacIntel' && maxTouchPoints > 1))
    && (typeof window === 'undefined' || !('MSStream' in window));
  const isSafari = /Safari/i.test(ua) && !/CriOS|FxiOS|EdgiOS|OPiOS/i.test(ua);
  return isIos && isSafari;
}

export function isIosStandalonePwa(): boolean {
  if (typeof window === 'undefined' || typeof navigator === 'undefined') return false;
  return isIosSafari() && (window.navigator as Navigator & { standalone?: boolean }).standalone === true;
}

export function canAttemptPwaAuxiliaryWindow(): boolean {
  return typeof window !== 'undefined' && !isIosStandalonePwa();
}

// --- Service worker registration ------------------------------------------

/**
 * Service worker registration.
 *
 * A new worker installs and waits; this page marks the update pending and
 * applies it at a boundary. Page load is a cold start, so an update that is
 * already waiting, or found by the load's update check, applies before the
 * first input.
 */
export async function registerServiceWorker(): Promise<void> {
  if (typeof window === 'undefined') return;
  if (!('serviceWorker' in navigator)) return;

  try {
    observeServiceWorkerControllerChange();
    observeServiceWorkerMessages();
    const registration = await navigator.serviceWorker.register('/service-worker.js', {
      type: 'module',
      scope: '/'
    });
    installServiceWorkerUpdateTriggers(registration);
    observeServiceWorkerRegistration(registration);
    checkForServiceWorkerUpdate(registration, true);
  } catch (error) {
    // Service worker registration failures are non-fatal.
    console.warn('[pwa] Service worker registration failed', error);
  }
}

// An installed PWA is resumed from the background far more often than it is
// relaunched, so checking only at page load left phones on old builds for
// days. Check again when the app returns to the foreground and periodically.
const UPDATE_CHECK_MIN_INTERVAL_MS = 60_000;
const UPDATE_CHECK_PERIOD_MS = 30 * 60_000;
let lastUpdateCheckAt = 0;
let updateTriggersInstalled = false;

function checkForServiceWorkerUpdate(registration: ServiceWorkerRegistration, force = false): void {
  const now = Date.now();
  if (!force && now - lastUpdateCheckAt < UPDATE_CHECK_MIN_INTERVAL_MS) return;
  if (typeof navigator !== 'undefined' && navigator.onLine === false) return;
  lastUpdateCheckAt = now;
  void registration.update().catch(() => {
    // Update checks are best-effort; the next trigger retries.
  });
}

function installServiceWorkerUpdateTriggers(registration: ServiceWorkerRegistration): void {
  if (updateTriggersInstalled || typeof document === 'undefined') return;
  updateTriggersInstalled = true;
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState !== 'visible') {
      hiddenAt ??= Date.now();
      return;
    }
    const hiddenFor = hiddenAt === null ? 0 : Date.now() - hiddenAt;
    hiddenAt = null;
    recordInteraction();
    if (hiddenFor > LONG_HIDDEN_MS) openUpdateBoundary();
    checkForServiceWorkerUpdate(registration);
    refreshUpdateOffer();
  });
  window.addEventListener('online', () => checkForServiceWorkerUpdate(registration));
  window.setInterval(() => {
    if (document.visibilityState === 'visible') checkForServiceWorkerUpdate(registration);
  }, UPDATE_CHECK_PERIOD_MS);
  window.setInterval(() => {
    applyPendingUpdateIfSafe('dashboard-idle');
    refreshUpdateOffer();
  }, IDLE_CHECK_PERIOD_MS);
}

/**
 * Activate the waiting worker and reload into the new build. `stillSafe` is checked before the
 * irreversible activation and again before the reload. Without a confirmed takeover the page
 * keeps running and the update stays pending for the next boundary.
 */
async function applyUpdate(reloadPage: () => void, stillSafe: () => boolean): Promise<boolean> {
  let registration: ServiceWorkerRegistration | null = null;
  if ('serviceWorker' in navigator) {
    try {
      registration = await navigator.serviceWorker.getRegistration?.() ?? null;
    } catch {
      registration = null;
    }
  }

  const worker = registration?.waiting ?? await resolveCurrentWaitingUpdateWorker();

  if ('serviceWorker' in navigator && worker && navigator.serviceWorker.controller) {
    const targetVersion = await serviceWorkerVersion(worker);
    if (!stillSafe()) return false;
    const activation = waitForControllerChange(targetVersion);
    try {
      worker.postMessage({ type: 'SKIP_WAITING' });
    } catch {
      // Fall through to activation timeout handling below.
    }

    // Never unregister the service worker to force an update: that also
    // destroys the device's Web Push subscription.
    if (!await activation) return false;
  } else if (!activatedElsewhere) {
    return false;
  }

  if (!stillSafe()) return false;
  reloadPage();
  return true;
}
