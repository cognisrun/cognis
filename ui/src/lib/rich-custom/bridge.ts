/**
 * Viewer end of the custom block bridge: one connection per mounted frame.
 *
 * The frame is the platform shell; the block runs in the shell's nested frame and
 * reaches the viewer only through the shell's relay. Only messages whose source is
 * the shell's window, whose origin is the sandbox's opaque `null`, and which parse
 * under the protocol are handled.
 * The connection never forwards credentials or URLs; it sends the block's own
 * source, platform library code, declared data and params, declared action
 * metadata, declared asset names and bytes, theme tokens and replies.
 */
import archivoUrl from '../components/rich/fonts/archivo.woff2?url';
import { CUSTOM_CHANNEL, parseFrameMessage } from './protocol';

export interface CustomFrameState {
  data: Record<string, unknown>;
  params: Record<string, unknown>;
  status: string;
  error: string | null;
  can_act: boolean;
}
export interface CustomFrameTheme { mode: 'light' | 'dark'; tokens: Record<string, string>; series: string[] }
export interface CustomFrameRun {
  status: 'submitted' | 'running' | 'completed' | 'failed'; run_id: string | null; error: string | null;
  /** Set when a one-click request was answered by an earlier identical run. */
  joined?: 'in_flight' | 'debounced' | 'unchanged';
}
export interface CustomFrameHost {
  source: string;
  libraries: string[];
  /** Declared asset names; their bytes load only on request. */
  assets: string[];
  /** Each requested declared name → its bytes, or a readable reason it is unavailable. */
  asset(names: string[]): Promise<Record<string, Blob | string>>;
  actions: Record<string, unknown>;
  state(): CustomFrameState;
  theme(): CustomFrameTheme;
  resize(height: number): void;
  setParams(params: Record<string, unknown>): Promise<void>;
  /** `activated` is the viewer's transient user activation when the request arrived. */
  runAction(name: string, inputs: Record<string, unknown>, activated: boolean,
    progress: (run: CustomFrameRun) => void): Promise<CustomFrameRun>;
  /** Open a declared external link in a new tab; `activated` as for `runAction`. */
  openLink(url: string, activated: boolean): void;
  /** Whether this viewer can keep the screen awake; the view reads it as `cognis.canKeepAwake`. */
  canKeepAwake: boolean;
  /**
   * Keep the screen awake for this view, or stop. `activated` as for `openLink`; turning it
   * off needs no gesture. Resolves whether the screen is kept awake for this view now.
   */
  keepAwake(on: boolean, activated: boolean): Promise<boolean>;
  /** The person pressed the window switcher's keys inside the view, or with `held` false released Ctrl. */
  switchWindow(back: boolean, held: boolean): void;
  error(message: string): void;
  /** The block tried to navigate; the shell refused it and removed the block. */
  navigated(): void;
}
export interface CustomFrameConnection { active(value: boolean): void; update(): void; theme(): void; dispose(): void }

const MESSAGES_PER_SECOND = 60;

function reason(error: unknown): string {
  return error instanceof Error && error.message ? error.message.slice(0, 300) : 'The request was rejected.';
}

let archivo: Promise<ArrayBuffer | null> | null = null;
/**
 * The bundled Archivo, the same file the document loads. A sandboxed view has no network font, so the
 * viewer hands it the bytes; a view without them keeps the system sans.
 */
function archivoBytes(): Promise<ArrayBuffer | null> {
  archivo ??= fetch(archivoUrl)
    .then(response => (response.ok ? response.arrayBuffer() : null))
    .catch(() => null)
    .then(bytes => {
      // A failed fetch is not remembered: a later view tries again.
      if (bytes === null) archivo = null;
      return bytes;
    });
  return archivo;
}

export function connectCustomFrame(frame: HTMLIFrameElement, host: CustomFrameHost): CustomFrameConnection {
  const instance = crypto.randomUUID();
  let started = false, disposed = false, windowStart = 0, received = 0;
  let active = true;
  // Whether the view's last keep-awake request turned it on.
  let awake = false;
  let sentState = '', sentTheme = '';
  // What the host hands over (state, params, actions, run results) can hold reactive proxies,
  // which postMessage cannot structured-clone: post a plain JSON copy. Asset and font bytes
  // are Blobs and never reactive, so they go through as they are.
  const plain = <T>(value: T): T => JSON.parse(JSON.stringify(value));
  const post = (message: Record<string, unknown>) => {
    if (!disposed && started) frame.contentWindow?.postMessage({ channel: CUSTOM_CHANNEL, instance, ...message }, '*');
  };
  const reply = (request: number, ok: boolean, value: unknown) =>
    post({ type: 'reply', request, ok, ...(ok ? { result: value ?? null } : { error: value }) });
  const receive = (event: MessageEvent) => {
    if (disposed || !frame.contentWindow || event.source !== frame.contentWindow || event.origin !== 'null') return;
    const now = performance.now();
    if (now - windowStart > 1000) { windowStart = now; received = 0; }
    // No burst of other messages may keep the screen wake lock held once the view is done
    // with it: the shell's notice that it removed the view (the first one closes it) and the
    // stop that follows a start always pass. Further stops count, as starts do.
    const data = event.data as { type?: unknown; on?: unknown } | null;
    const release = typeof data === 'object' && data !== null
      && (data.type === 'navigated' || (awake && data.type === 'keep_awake' && data.on === false));
    if (!release && ++received > MESSAGES_PER_SECOND) return;
    const message = parseFrameMessage(event.data, started ? instance : null);
    if (!message) return;
    if (!active && message.type !== 'navigated' && message.type !== 'ready') return;
    if (message.type === 'keep_awake') awake = message.on;
    switch (message.type) {
      case 'ready': {
        started = true;
        sentState = JSON.stringify(host.state()); sentTheme = JSON.stringify(host.theme());
        post({
          type: 'init', source: host.source, libraries: host.libraries, assets: host.assets, actions: plain(host.actions),
          state: JSON.parse(sentState), theme: JSON.parse(sentTheme), keep_awake: host.canKeepAwake,
        });
        if (!active) post({ type: 'suspend' });
        // The view renders at once; Archivo follows when its bytes are in, and the view repaints with it.
        void archivoBytes().then(bytes => { if (bytes) post({ type: 'fonts', fonts: [{ family: 'Archivo', bytes }] }); });
        return;
      }
      case 'assets':
        host.asset(message.names).then(result => reply(message.request, true, result), error => reply(message.request, false, reason(error)));
        return;
      case 'resize': host.resize(message.height); return;
      case 'switch_window':
        // Only for a key press inside the view, as for open_link: a view must not move the focus on its own. The
        // release follows once the switcher has already taken the focus, and can only end what the press began.
        if (!message.held || (message.activated && document.activeElement === frame)) host.switchWindow(message.back, message.held);
        return;
      case 'error': host.error(message.message); return;
      case 'navigated': host.navigated(); return;
      case 'set_params':
        host.setParams(message.params).then(() => reply(message.request, true, null), error => reply(message.request, false, reason(error)));
        return;
      case 'open_link': {
        // As for run_action, and the host consumes it. The shell's own activation proves the
        // gesture happened inside the view, not in the viewer (e.g. a Tab into the frame).
        const activated = message.activated && (navigator.userActivation?.isActive ?? false)
          && document.activeElement === frame;
        try {
          host.openLink(message.url, activated);
          reply(message.request, true, null);
        } catch (error) {
          reply(message.request, false, reason(error));
        }
        return;
      }
      case 'keep_awake': {
        // As for open_link; focus stays in the view, so the view's own controls keep
        // working. A repeated request only confirms the same state.
        const activated = message.activated && (navigator.userActivation?.isActive ?? false)
          && document.activeElement === frame;
        host.keepAwake(message.on, activated)
          .then(held => reply(message.request, true, held), error => reply(message.request, false, reason(error)));
        return;
      }
      case 'run_action': {
        // Read activation now; it is transient. A click elsewhere in the viewer also
        // activates the page, so the gesture must have moved focus into this frame
        // (a cross-origin frame cannot take focus on its own). The host moves focus
        // out before the next message, so one gesture starts at most one run. As for
        // open_link, the shell's activation proves the gesture was inside the view, not a
        // key press in the viewer that tabbed into the frame.
        const activated = message.activated === true && (navigator.userActivation?.isActive ?? false)
          && document.activeElement === frame;
        host.runAction(message.name, message.inputs, activated, run => post({ type: 'action', run: plain({ request: message.request, ...run }) }))
          .then(run => reply(message.request, true, plain(run)), error => reply(message.request, false, reason(error)));
      }
    }
  };
  // A cross-origin frame can still reach `top.opener`; sever it so block code has no
  // window outside Cognis to post to. A cross-origin top cannot be severed, but the
  // shell's frame-ancestors 'self' already refuses to load under one.
  try { if (window.top?.opener) window.top.opener = null; } catch { /* cross-origin top */ }
  window.addEventListener('message', receive);
  return {
    active(value) {
      if (value === active) return;
      active = value;
      if (!active && awake) {
        awake = false;
        void host.keepAwake(false, false);
      }
      post({ type: active ? 'resume' : 'suspend' });
    },
    update() {
      if (!active) return;
      const state = JSON.stringify(host.state());
      if (state === sentState) return;
      sentState = state;
      post({ type: 'state', state: JSON.parse(state) });
    },
    theme() {
      const theme = JSON.stringify(host.theme());
      if (theme === sentTheme) return;
      sentTheme = theme;
      post({ type: 'theme', theme: JSON.parse(theme) });
    },
    dispose() {
      disposed = true;
      window.removeEventListener('message', receive);
    },
  };
}
