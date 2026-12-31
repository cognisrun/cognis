import { get } from 'svelte/store';
import { auth } from '$lib/stores/auth';
import { wsClient, wsState } from '$lib/ws/client';
import { isNativeHost, isNativeRoute, nativeConfiguration, nativeComposerFocus, postNative, receiveNativeVisibility } from './host';
import { installResidentNotifications } from './notifications';
import { receiveNotificationStatus } from './notification-status';
import { installAgentCatalogue, nativeAgents, nativeAgentsReady } from './catalogue';
import { receiveNativeSignIn } from '$lib/auth/sso';


/** One shell/runtime and one web-owned pin collection per native profile. */
export function installNativeRuntime(navigate: (path: string) => Promise<unknown>): () => void {
  if (!isNativeHost()) return () => {};
  const residentOwner = !nativeConfiguration()?.surface || nativeConfiguration()?.surface === 'main';
  const stopCatalogue = residentOwner ? installAgentCatalogue() : () => {};
  const notifications = residentOwner ? installResidentNotifications(navigate) : { review() {}, act() {}, stop() {} };
  let alive = true;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let owner: string | null | undefined;
  let epoch = 0;
  let lastAppearance = '';
  // The app colour the last appearance painted, and the colour the title bar has now.
  let appColour = '';
  let lastTop = '';
  // The root attributes the chrome colours were last read under. Reading them computes the whole page's style
  // (WebKit also lays it out), and the observer runs it on every root attribute write, so unchanged inputs skip
  // the read there. A snapshot reads again.
  let readInputs = '';
  const appearance = (fresh = false) => {
    const root = document.documentElement;
    const inputs = [root.className, root.dataset.themeFamily, root.dataset.resolvedTheme, root.getAttribute('style')].join('\n');
    if (!fresh && inputs === readInputs) return;
    const style = getComputedStyle(root);
    const background = style.getPropertyValue('--app-chrome-bg').trim();
    if (/^#[0-9a-f]{6}$/i.test(background)) {
      readInputs = inputs;
      const theme = style.colorScheme.includes('dark') ? 'dark' : 'light';
      const key = document.documentElement.dataset.themeFamily + theme + background;
      if (lastAppearance !== key) {
        lastAppearance = key;
        appColour = lastTop = background.toLowerCase();
        postNative('appearance', { theme, background });
      }
    }
    // The title bar takes the colour an open app band paints at its top edge (reader-chrome.ts), else the app colour.
    const band = style.getPropertyValue('--app-top-chrome-bg').trim().toLowerCase();
    const top = /^#[0-9a-f]{6}$/.test(band) ? band : appColour;
    if (top && lastTop !== top) {
      lastTop = top;
      postNative('top-chrome', { background: top });
    }
  };
  const publish = () => {
    timer = null;
    if (!alive) return;
    const state = get(auth);
    const email = state.status === 'authenticated' ? state.user?.email ?? null : null;
    if (owner !== email) { owner = email; epoch++; }
    postNative('snapshot', {
      epoch, authenticated: Boolean(email), connection: get(wsState).status,
      agents: email ? get(nativeAgents).map((agent) => ({
        agentId: agent.agent_id, name: (agent.display_name || agent.name).replace(/[\u0000-\u001f\u007f]/g, '').slice(0, 80)
      })) : [],
      agentsReady: Boolean(email) && get(nativeAgentsReady),
    });
    appearance(true);
  };
  const schedule = () => {
    if (timer === null) timer = setTimeout(publish, 0);
  };
  const stops = [
    auth.subscribe((state) => {
      const email = state.status === 'authenticated' ? state.user?.email ?? null : null;
      if (owner !== email) {
        owner = email; epoch++;
        // Do not coalesce away a logout/account transition before clearing native panels.
        postNative('snapshot', { epoch, authenticated: false, connection: 'idle', agents: [], agentsReady: false });
      }
      schedule();
    }), wsState.subscribe(schedule), nativeAgents.subscribe(schedule), nativeAgentsReady.subscribe(schedule)
  ];
  window.__cognisNativeReceive = (value: unknown) => {
    if (!value || typeof value !== 'object') return;
    const command = value as Record<string, unknown>;
    if (command.version !== 1 || command.generation !== nativeConfiguration()?.generation) return;
    if (command.type === 'visibility' && typeof command.visible === 'boolean'
      && typeof command.focused === 'boolean') {
      receiveNativeVisibility(command.visible, command.focused);
    } else if (command.type === 'focus-composer' && nativeConfiguration()?.surface === 'pinned'
      && typeof command.agentId === 'string' && /^[A-Za-z0-9_-]{1,160}$/.test(command.agentId)
      && typeof command.request === 'string' && /^[0-9a-f-]{36}$/i.test(command.request)) {
      nativeComposerFocus.set({ agentId: command.agentId, request: command.request });
    } else if (command.type === 'notification-review') {
      notifications.review(command);
    } else if (command.type === 'notification-action') {
      void notifications.act(command);
    } else if (command.type === 'notification-status') {
      receiveNotificationStatus(command);
    } else if (command.type === 'resume') {
      if (get(auth).status === 'authenticated' && !get(auth).offline) wsClient.reconnectNow();
    } else if (command.type === 'navigate' && isNativeRoute(command.path)) {
      void navigate(command.path);
    } else if (command.type === 'sign-in-result') {
      receiveNativeSignIn(command);
    }
  };
  const escape = (event: KeyboardEvent) => {
    if (event.key === 'Escape' && !event.defaultPrevented
      && !document.querySelector('dialog[open], [role="dialog"][aria-modal="true"]')
      && (window.location.pathname === '/native-pinned' || window.location.search.includes('window=1'))) {
      postNative('dismiss', {});
    }
  };
  window.addEventListener('keydown', escape);
  const themeObserver = new MutationObserver(() => appearance());
  themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['class', 'style', 'data-resolved-theme', 'data-theme-family'] });
  publish();
  return () => {
    alive = false;
    nativeComposerFocus.set(null);
    notifications.stop();
    stopCatalogue();
    stops.forEach((stop) => stop());
    if (timer !== null) clearTimeout(timer);
    delete window.__cognisNativeReceive;
    window.removeEventListener('keydown', escape);
    themeObserver.disconnect();
  };
}
