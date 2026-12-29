"""The sandboxed documents that host custom block code.

The shell is static and public: it carries no document data, session or URL.
Its response CSP forces an opaque origin even when the URL is opened directly
and denies every fetch, form, worker and plugin. After the viewer answers
`ready` with `init`, the shell creates one nested `srcdoc` frame, the view
document: the runtime (`window.cognis`) and the pinned libraries in its head, the
block source as its body. The view inherits the shell's CSP, and because it is the shell's
child, the shell's `frame-src 'none'` also refuses every navigation the block
attempts, so it cannot carry data away in a URL. The shell only relays: the
viewer accepts messages from the shell's window alone and validates each one;
the block can neither reach the viewer directly nor navigate the shell.

CSP has no WebRTC directive that Chromium or WebKit enforce, and `connect-src`
does not cover ICE, so no code may run where a peer connection constructor
exists. The shell prefixes every script of the view with `_PROLOGUE`, which
removes WebRTC from its realm or stops, and lists exactly those script texts by
SHA-256 in the view's own policy, so no other script, event handler attribute or
`javascript:` URL runs there. The scripts stay in the markup, so the HTML parser
runs them as before. A frame the view creates (`srcdoc`, `about:blank`,
`javascript:`, `data:` or `blob:`) gets a new opaque origin from the inherited
sandbox, so the view cannot reach into it, and inherits the view's policies, so
only listed scripts run there, each removing WebRTC first. The browser enforces
both; the prologue is the only code involved.
"""

from __future__ import annotations

import hashlib
import json

CUSTOM_FRAME_CHANNEL = "cognis-custom/1"
CUSTOM_FRAME_MAX_HEIGHT = 4000
# Match ui/src/lib/rich-custom/protocol.ts MAX_MESSAGE_CHARS and the bridge's rate.
CUSTOM_FRAME_MAX_MESSAGE_CHARS = 65_536
CUSTOM_FRAME_MAX_MESSAGES_PER_SECOND = 60
CUSTOM_FRAME_CSP = (
    "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; "
    "style-src 'unsafe-inline'; img-src data: blob:; font-src data: blob:; media-src data: blob:; "
    "connect-src 'none'; form-action 'none'; base-uri 'none'; frame-src 'none'; "
    "child-src 'none'; worker-src 'none'; manifest-src 'none'; object-src 'none'; "
    "frame-ancestors 'self'"
)

# First code of every script of the view, in whatever realm and as whichever kind of script
# it runs. It names no binding the script could declare: the script's own top-level `var`,
# `function` or (in a module) any declaration would shadow a global name, but not `this`, an
# object literal or a thrown string. The first classic script of a realm removes WebRTC from
# its global (`this`) and marks the realm on Object.prototype; later scripts see the mark and
# skip it, so globals of their own whose names start with RTC stay theirs. A module has no
# `this`, so it runs only in a marked realm; in the view, the runtime marks it. In a fresh
# realm this is the first code, so the intrinsics it uses are untouched, and the mark can
# only be set by code that runs after WebRTC is gone.
_PROLOGUE = (
    "{ if (({}).__cognisWebRTCRemoved !== true) {"
    " const realm = this, object = ({}).constructor, webrtc = /^(?:webkit|moz)?RTC/;"
    " if (realm === undefined) throw 'WebRTC is not removed in this realm';"
    " for (const name of object.getOwnPropertyNames(realm)) if (webrtc.test(name)) delete realm[name];"
    " if (object.getOwnPropertyNames(realm).some(name => webrtc.test(name))) throw 'WebRTC is still available';"
    " object.defineProperty(object.prototype, '__cognisWebRTCRemoved', { value: true }); } }\n"
)

# The view's runtime. It reads `init` from a JSON data block (no code), so its text is the
# same for every view.
_RUNTIME = (
    _PROLOGUE
    + r"""(() => {
  'use strict';
  const CHANNEL = __CHANNEL__;
  const MAX_HEIGHT = __MAX_HEIGHT__;
  const MAX_LINK_CHARS = 2048;
  const holder = document.getElementById('cognis-init');
  const init = JSON.parse(holder.textContent);
  holder.remove();
  const host = window.parent;
  const events = ['data', 'params', 'status', 'theme', 'action', 'suspend', 'resume'];
  const listeners = Object.fromEntries(events.map(name => [name, new Set()]));
  // Data listeners added while a reload runs; they get the data when it settles, even unchanged.
  const withheld = new Set();
  let state = init.state, theme = init.theme, nextRequest = 0, autoResize = true, reported = -1;
  const actions = init.actions;
  const canKeepAwake = init.keep_awake === true;
  // Names of the declared assets. Their bytes load only when the view asks for one.
  const assetNames = Object.freeze((Array.isArray(init.assets) ? init.assets : [])
    .filter(name => typeof name === 'string' && /^[A-Za-z][A-Za-z0-9_]{0,47}$/.test(name)));
  const requests = new Map();
  const copy = value => value === undefined ? undefined : JSON.parse(JSON.stringify(value));
  const send = (type, body) => host.postMessage(Object.assign({ channel: CHANNEL, type }, body), '*');
  const emit = (name, value) => {
    for (const listener of listeners[name]) {
      try { listener(copy(value)); } catch (error) { setTimeout(() => { throw error; }); }
    }
  };
  // The viewer sees no key pressed in here, so the window switcher's keys are passed on.
  let switching = false;
  window.addEventListener('keydown', event => {
    if (!event.isTrusted || !event.ctrlKey || event.altKey || event.metaKey) return;
    if (event.key !== 'Tab' && event.key !== '`' && event.code !== 'Backquote') return;
    event.preventDefault();
    event.stopImmediatePropagation();
    switching = true;
    send('switch_window', { back: event.shiftKey, held: true });
  }, true);
  window.addEventListener('keyup', event => {
    if (!switching || event.key !== 'Control') return;
    switching = false;
    send('switch_window', { back: false, held: false });
  }, true);
  const themeCss = () => {
    const tokens = Object.entries(theme.tokens || {})
      .filter(([name, value]) => /^--cognis-[a-z0-9-]+$/.test(name) && typeof value === 'string' && !/[;{}<>]/.test(value))
      .map(([name, value]) => name + ':' + value).join(';');
    return ':root{color-scheme:' + (theme.mode === 'dark' ? 'dark' : 'light') + ';' + tokens + '}'
      + 'html{color:var(--cognis-text,CanvasText);'
      + 'font:16px/1.5 var(--cognis-font-sans,system-ui,sans-serif)}body{margin:0}';
  };
  const applyTheme = () => {
    document.documentElement.dataset.theme = theme.mode === 'dark' ? 'dark' : 'light';
    document.getElementById('cognis-theme').textContent = themeCss();
  };
  const measure = () => Math.min(MAX_HEIGHT, Math.ceil(document.documentElement.getBoundingClientRect().height));
  let pendingFrame = 0;
  const report = () => {
    pendingFrame = 0;
    if (!autoResize) return;
    const height = measure();
    if (height !== reported) { reported = height; send('resize', { height }); }
  };
  const request = (type, body) => new Promise((resolve, reject) => {
    const id = ++nextRequest;
    requests.set(id, { resolve, reject });
    send(type, Object.assign({ request: id }, body));
  });
  // asset(name) calls of one task go to the viewer as one request; names are split only to
  // keep each message within the relay's size bound. The viewer and the shell drop messages
  // beyond 60 a second, so asset requests keep to a third of that and batch while they wait.
  const ASSET_CHUNK = 256, ASSET_REQUESTS_PER_SECOND = 20;
  const assetUrls = new Map();
  let assetQueue = null, assetSent = [];
  const flushAssets = () => {
    const now = performance.now();
    assetSent = assetSent.filter(time => now - time < 1000);
    if (assetSent.length >= ASSET_REQUESTS_PER_SECOND) {
      setTimeout(flushAssets, 1000 - (now - assetSent[0]));
      return;
    }
    const chunk = assetQueue.splice(0, ASSET_CHUNK);
    if (!assetQueue.length) assetQueue = null;
    else queueMicrotask(flushAssets);
    assetSent.push(now);
    // The relay drops messages past its rate without telling the view, so an unanswered
    // request is sent again until the viewer replies; it replies once every asset is loaded
    // or failed (a large set on a rate-limited link can take minutes) and loads each asset
    // once however often it is asked.
    const id = ++nextRequest, names = chunk.map(([name]) => name);
    let resend;
    new Promise((resolve, reject) => {
      requests.set(id, { resolve, reject });
      send('assets', { request: id, names });
      resend = setInterval(() => send('assets', { request: id, names }), 5000);
    }).finally(() => clearInterval(resend)).then(result => {
      for (const [name, settle] of chunk) {
        const value = result && Object.prototype.hasOwnProperty.call(result, name) ? result[name] : null;
        if (value instanceof Blob) settle.resolve(URL.createObjectURL(value));
        else settle.reject(new Error(typeof value === 'string' ? value : 'Asset ' + name + ' is unavailable.'));
      }
    }, error => { for (const [, settle] of chunk) settle.reject(error); });
  };
  const asset = name => {
    const key = String(name);
    if (!assetNames.includes(key)) return Promise.reject(new Error('Asset ' + key + ' is not declared for this view.'));
    let pending = assetUrls.get(key);
    if (!pending) {
      pending = new Promise((resolve, reject) => {
        if (!assetQueue) { assetQueue = []; queueMicrotask(flushAssets); }
        assetQueue.push([key, { resolve, reject }]);
      });
      assetUrls.set(key, pending);
      // A failed load is not cached: the next call asks again.
      pending.catch(() => { if (assetUrls.get(key) === pending) assetUrls.delete(key); });
    }
    // Each caller gets its own promise, so a failure it ignores is still an unhandled
    // rejection the host hears about; the cache's own handler must not count as handling it.
    return pending.then(url => url);
  };
  // cognis.zoomable(element, options): finger pinch, double tap, drag and Ctrl/trackpad wheel zoom
  // of one element inside its parent, which clips it. The gestures move only that element and
  // never zoom or scroll the page. With the element at scale 1 one finger still scrolls the page.
  const zoomable = (target, options) => {
    const box = target instanceof Element ? target.parentElement : null;
    if (!box) throw new TypeError('cognis.zoomable(element) needs an element inside a container');
    const settings = Object.assign({ min: 1, max: 4, doubleTap: 2, onChange: null }, options);
    const min = Number(settings.min) > 0 ? Number(settings.min) : 1;
    const max = Math.max(min, Number(settings.max) || 4);
    const tapFactor = settings.doubleTap === false ? 0 : Number(settings.doubleTap) || 2;
    const onChange = typeof settings.onChange === 'function' ? settings.onChange : null;
    const clampScale = value => Math.min(max, Math.max(min, value));
    // shown: the scale currently applied to the element, which its measured size includes.
    let k = clampScale(1), x = 0, y = 0, shown = 1, reported = '';
    // Content larger than the box covers it; smaller content stays inside it.
    const clampAxis = (offset, view, size) => size * k <= view
      ? Math.min(Math.max(offset, 0), view - size * k) : Math.min(0, Math.max(offset, view - size * k));
    // Screen pixels per layout pixel of the container on each axis, for a scaled ancestor.
    const boxScale = () => {
      const rect = box.getBoundingClientRect();
      // A collapsed axis (an ancestor at scale 0 while it animates in) counts as unscaled.
      return [box.offsetWidth && rect.width ? rect.width / box.offsetWidth : 1,
        box.offsetHeight && rect.height ? rect.height / box.offsetHeight : 1];
    };
    // The untransformed border-box size. SVG elements have no offsetWidth: take their drawn
    // size without this helper's scale and the ancestors' scale.
    const layoutSize = () => {
      if (target.offsetWidth !== undefined) return [target.offsetWidth, target.offsetHeight];
      const rect = target.getBoundingClientRect(), [sx, sy] = boxScale();
      return [rect.width / (shown * sx), rect.height / (shown * sy)];
    };
    const apply = () => {
      const [width, height] = layoutSize();
      x = clampAxis(x, box.clientWidth, width);
      y = clampAxis(y, box.clientHeight, height);
      target.style.transformOrigin = '0 0';
      target.style.transform = 'translate(' + x + 'px,' + y + 'px) scale(' + k + ')';
      shown = k;
      // Zoomed in, one finger pans the element; otherwise it scrolls the page as usual.
      box.style.touchAction = k > 1 ? 'none' : 'pan-x pan-y';
      const view = { scale: k, x, y }, key = JSON.stringify(view);
      if (onChange && key !== reported) { reported = key; onChange(view); }
    };
    const local = (clientX, clientY) => {
      const rect = box.getBoundingClientRect(), [sx, sy] = boxScale();
      return [(clientX - rect.left) / sx - box.clientLeft, (clientY - rect.top) / sy - box.clientTop];
    };
    const at = (clientX, clientY) => Number.isFinite(clientX) && Number.isFinite(clientY)
      ? local(clientX, clientY) : [box.clientWidth / 2, box.clientHeight / 2];
    const zoomAt = (scale, px, py) => {
      const next = clampScale(scale);
      x = px - (px - x) * next / k;
      y = py - (py - y) * next / k;
      k = next;
      apply();
    };
    const reset = () => { k = clampScale(1); x = 0; y = 0; apply(); };
    const doubleTapAt = (px, py) => { if (k >= max * 0.98) reset(); else zoomAt(k * tapFactor, px, py); };

    // Touch: the page keeps one-finger scrolling at scale 1; two fingers and any drag while
    // zoomed belong to the element. The touch that ends a pan or pinch never clicks.
    const touches = new Map();
    let gesture = null, lastTap = null, lastTouchEnd = -Infinity;
    const spread = () => {
      const points = [...touches.values()];
      const cx = points.reduce((sum, p) => sum + p[0], 0) / points.length;
      const cy = points.reduce((sum, p) => sum + p[1], 0) / points.length;
      const d = points.length > 1 ? Math.hypot(points[0][0] - points[1][0], points[0][1] - points[1][1]) : 0;
      return { cx, cy, d };
    };
    const rebase = () => Object.assign(gesture, spread(), { k, x, y }, touches.size > 1 ? { multi: true } : {});
    const touchstart = event => {
      for (const touch of event.changedTouches) touches.set(touch.identifier, local(touch.clientX, touch.clientY));
      if (gesture) { rebase(); return; }
      gesture = { moved: false, multi: false };
      rebase();
      gesture.sx = gesture.cx; gesture.sy = gesture.cy;
    };
    const touchmove = event => {
      if (!gesture) return;
      for (const touch of event.changedTouches) {
        if (touches.has(touch.identifier)) touches.set(touch.identifier, local(touch.clientX, touch.clientY));
      }
      const now = spread();
      if (!gesture.moved && touches.size < 2 && Math.hypot(now.cx - gesture.sx, now.cy - gesture.sy) < 8) return;
      gesture.moved = true;
      if ((touches.size < 2 && k <= 1) || !event.cancelable) return;
      event.preventDefault();
      const scale = touches.size > 1 && gesture.d ? clampScale(gesture.k * now.d / gesture.d) : gesture.k;
      // The content point under the gesture's start centroid follows the centroid.
      const tx = (gesture.cx - gesture.x) / gesture.k, ty = (gesture.cy - gesture.y) / gesture.k;
      k = scale; x = now.cx - tx * k; y = now.cy - ty * k;
      apply();
    };
    const touchend = event => {
      for (const touch of event.changedTouches) touches.delete(touch.identifier);
      if (!gesture) return;
      if (touches.size) { rebase(); return; }
      const ended = gesture;
      gesture = null;
      lastTouchEnd = performance.now();
      if (ended.moved || ended.multi) { lastTap = null; if (event.cancelable) event.preventDefault(); return; }
      if (event.type !== 'touchend' || !tapFactor) return;
      if (lastTap && lastTouchEnd - lastTap.time < 350 && Math.hypot(ended.cx - lastTap.x, ended.cy - lastTap.y) < 30) {
        lastTap = null;
        // The second tap zooms instead of clicking.
        if (event.cancelable) event.preventDefault();
        doubleTapAt(ended.cx, ended.cy);
      } else lastTap = { time: lastTouchEnd, x: ended.cx, y: ended.cy };
    };
    // WebKit's own pinch events never zoom the page. A Mac trackpad pinch (no touches) zooms the element.
    let pinch = null;
    const gesturestart = event => {
      event.preventDefault();
      pinch = touches.size ? null : { k, point: at(event.clientX, event.clientY) };
    };
    const gesturechange = event => {
      event.preventDefault();
      if (pinch && Number.isFinite(event.scale)) zoomAt(pinch.k * event.scale, pinch.point[0], pinch.point[1]);
    };
    const gestureend = event => { event.preventDefault(); pinch = null; };

    // Mouse and pen: a drag pans while zoomed, a double click zooms, Ctrl/Cmd wheel and a trackpad
    // pinch (Chromium and Firefox send it as a Ctrl wheel) zoom, a plain wheel pans while zoomed.
    let drag = null, swallowClick = false;
    const pointerdown = event => {
      if (event.pointerType === 'touch' || event.button !== 0) return;
      swallowClick = false;
      drag = { id: event.pointerId, sx: event.clientX, sy: event.clientY, x, y, moved: false };
    };
    const pointermove = event => {
      if (!drag || event.pointerId !== drag.id) return;
      // Released outside the container before the drag captured the pointer.
      if (!(event.buttons & 1)) { drag = null; return; }
      const dx = event.clientX - drag.sx, dy = event.clientY - drag.sy;
      if (k <= 1 || (!drag.moved && Math.hypot(dx, dy) < 5)) return;
      if (!drag.moved) { drag.moved = true; box.setPointerCapture(event.pointerId); }
      const [sx, sy] = boxScale();
      x = drag.x + dx / sx; y = drag.y + dy / sy;
      apply();
    };
    const pointerup = event => {
      if (!drag || event.pointerId !== drag.id) return;
      swallowClick = drag.moved;
      drag = null;
    };
    const click = event => {
      if (!swallowClick) return;
      swallowClick = false;
      event.preventDefault();
      event.stopPropagation();
    };
    const dblclick = event => {
      if (!tapFactor || performance.now() - lastTouchEnd < 800) return;
      event.preventDefault();
      const [px, py] = local(event.clientX, event.clientY);
      doubleTapAt(px, py);
    };
    const wheel = event => {
      if (event.ctrlKey || event.metaKey) {
        event.preventDefault();
        const [px, py] = local(event.clientX, event.clientY);
        zoomAt(k * Math.exp(-event.deltaY * 0.01), px, py);
      } else if (k > 1) {
        event.preventDefault();
        x -= event.deltaX; y -= event.deltaY;
        apply();
      }
    };
    const listeners = [
      ['touchstart', touchstart, { passive: true }], ['touchmove', touchmove, { passive: false }],
      ['touchend', touchend, { passive: false }], ['touchcancel', touchend, { passive: false }],
      ['gesturestart', gesturestart, { passive: false }], ['gesturechange', gesturechange, { passive: false }],
      ['gestureend', gestureend, { passive: false }], ['pointerdown', pointerdown], ['pointermove', pointermove],
      ['pointerup', pointerup], ['pointercancel', pointerup], ['click', click, true], ['dblclick', dblclick],
      ['wheel', wheel, { passive: false }],
    ];
    for (const [type, listener, how] of listeners) box.addEventListener(type, listener, how);
    const resized = new ResizeObserver(() => apply());
    resized.observe(box);
    resized.observe(target);
    apply();
    return Object.freeze({
      get scale() { return k; },
      get x() { return x; },
      get y() { return y; },
      zoomTo(scale, clientX, clientY) { const [px, py] = at(clientX, clientY); zoomAt(Number(scale), px, py); },
      zoomBy(factor, clientX, clientY) { const [px, py] = at(clientX, clientY); zoomAt(k * Number(factor), px, py); },
      panBy(dx, dy) { x += Number(dx) || 0; y += Number(dy) || 0; apply(); },
      reset,
      destroy() {
        for (const [type, listener, how] of listeners) box.removeEventListener(type, listener, how);
        resized.disconnect();
        target.style.transform = '';
        target.style.transformOrigin = '';
        box.style.touchAction = '';
      },
    });
  };
  const setState = next => {
    const dataChanged = JSON.stringify(next.data) !== JSON.stringify(state.data);
    const paramsChanged = JSON.stringify(next.params) !== JSON.stringify(state.params);
    const statusChanged = next.status !== state.status || next.error !== state.error || next.can_act !== state.can_act;
    state = next;
    if (dataChanged) {
      withheld.clear();
      emit('data', state.data);
    } else if (withheld.size && state.status !== 'loading') {
      const due = [...withheld];
      withheld.clear();
      for (const listener of due) {
        if (!listeners.data.has(listener)) continue;
        try { listener(copy(state.data)); } catch (error) { setTimeout(() => { throw error; }); }
      }
    }
    if (paramsChanged) emit('params', state.params);
    if (statusChanged) emit('status', { status: state.status, error: state.error, canAct: state.can_act });
  };
  const api = {
    get data() { return copy(state.data); },
    get params() { return copy(state.params); },
    get status() { return state.status; },
    get error() { return state.error; },
    get canAct() { return state.can_act; },
    get canKeepAwake() { return canKeepAwake; },
    get theme() { return copy(theme); },
    get actions() { return copy(actions); },
    get assets() { return assetNames; },
    asset,
    on(name, listener) {
      if (!listeners[name] || typeof listener !== 'function') throw new TypeError('cognis.on(event, listener): unknown event ' + name);
      listeners[name].add(listener);
      const current = { data: state.data, params: state.params, theme,
        status: { status: state.status, error: state.error, canAct: state.can_act } }[name];
      if (name === 'data' && state.status === 'loading') withheld.add(listener);
      else if (current !== undefined) {
        queueMicrotask(() => { if (listeners[name].has(listener)) listener(copy(current)); });
      }
      return () => { listeners[name].delete(listener); withheld.delete(listener); };
    },
    setParams(values) { return request('set_params', { params: copy(values) }); },
    setParam(name, value) { return api.setParams({ [name]: value }); },
    runAction(name, inputs) { return request('run_action', { name, inputs: copy(inputs || {}) }); },
    openLink(url) {
      const href = String(url);
      if (href.length > MAX_LINK_CHARS) return Promise.reject(new Error('The link is too long.'));
      return request('open_link', { url: href });
    },
    keepAwake(on) { return request('keep_awake', { on: Boolean(on) }); },
    zoomable,
    resize(height) {
      const value = Math.round(Number(height));
      if (!Number.isFinite(value)) throw new TypeError('cognis.resize(height) needs a number');
      autoResize = false;
      send('resize', { height: Math.max(0, Math.min(MAX_HEIGHT, value)) });
    },
  };
  Object.defineProperty(window, 'cognis', { value: Object.freeze(api), enumerable: true });
  applyTheme();
  window.addEventListener('message', event => {
    const message = event.data;
    if (event.source !== host || !message || typeof message !== 'object' || message.channel !== CHANNEL) return;
    if (message.type === 'state') setState(message.state);
    else if (message.type === 'suspend' || message.type === 'resume') emit(message.type, null);
    else if (message.type === 'theme') { theme = message.theme; applyTheme(); emit('theme', theme); }
    else if (message.type === 'action') emit('action', message.run);
    else if (message.type === 'fonts' && typeof message.css === 'string') document.getElementById('cognis-fonts').textContent = message.css;
    else if (message.type === 'reply') {
      const pending = requests.get(message.request);
      if (!pending) return;
      requests.delete(message.request);
      if (message.ok) pending.resolve(message.result ?? null);
      else pending.reject(new Error(String(message.error || 'The request was rejected.')));
    }
  });
  // Failures the view does not handle itself reach the host: uncaught errors, unhandled
  // rejections (e.g. a FontFace that does not load) and loads the sandbox CSP refuses.
  const report_error = message => send('error', { message: String(message).slice(0, 300) });
  window.addEventListener('error', event => report_error(event.message || 'Script error'));
  window.addEventListener('unhandledrejection', event => {
    const reason = event.reason;
    report_error('Unhandled rejection: ' + (reason && reason.message ? reason.message : String(reason)));
  });
  document.addEventListener('securitypolicyviolation', event => {
    report_error('Blocked by the view sandbox (' + event.effectiveDirective + '): ' + String(event.blockedURI).slice(0, 80));
  });
  // A native copy carries the view's rendered colors, so light text on a dark view pastes as
  // invisible text into mail. Selected view text is copied as plain text, before any listener
  // of the view runs, so no view handler can leave the styled copy in place; a view with its
  // own copy writes its data with setData, which replaces this. Editors keep their copy.
  const inEditor = node => {
    const element = node && (node.nodeType === 1 ? node : node.parentElement);
    return !!(element && (element.isContentEditable || element.closest('input,textarea,select')));
  };
  window.addEventListener('copy', event => {
    const selection = document.getSelection();
    if (!event.clipboardData || !selection || selection.isCollapsed) return;
    if (inEditor(event.target) || inEditor(selection.anchorNode) || inEditor(selection.focusNode)) return;
    event.clipboardData.setData('text/plain', selection.toString());
    event.preventDefault();
  }, true);
  document.addEventListener('DOMContentLoaded', () => {
    new ResizeObserver(() => { if (!pendingFrame) pendingFrame = requestAnimationFrame(report); })
      .observe(document.documentElement);
    report();
  });
})();
"""
)

_VIEW_DOCUMENT = r"""
  const RUNTIME = __RUNTIME__;
  const SHA256_K = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
  ];
  // Base64 SHA-256 of the UTF-8 text, as a CSP hash source. crypto.subtle is missing outside
  // secure contexts (a server on plain http) and is asynchronous.
  const sha256 = text => {
    const data = new TextEncoder().encode(text);
    const padded = new Uint8Array((data.length + 72) & ~63);
    padded.set(data);
    padded[data.length] = 0x80;
    const bytes = new DataView(padded.buffer);
    bytes.setUint32(padded.length - 8, Math.floor(data.length / 0x20000000));
    bytes.setUint32(padded.length - 4, data.length << 3);
    const hash = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
    const w = new Uint32Array(64);
    for (let offset = 0; offset < padded.length; offset += 64) {
      for (let i = 0; i < 16; i++) w[i] = bytes.getUint32(offset + i * 4);
      for (let i = 16; i < 64; i++) {
        const x = w[i - 15], y = w[i - 2];
        w[i] = w[i - 16] + w[i - 7] + ((x >>> 7 | x << 25) ^ (x >>> 18 | x << 14) ^ x >>> 3)
          + ((y >>> 17 | y << 15) ^ (y >>> 19 | y << 13) ^ y >>> 10);
      }
      let [a, b, c, d, e, f, g, h] = hash;
      for (let i = 0; i < 64; i++) {
        const t1 = h + ((e >>> 6 | e << 26) ^ (e >>> 11 | e << 21) ^ (e >>> 25 | e << 7))
          + (e & f ^ ~e & g) + SHA256_K[i] + w[i] | 0;
        const t2 = ((a >>> 2 | a << 30) ^ (a >>> 13 | a << 19) ^ (a >>> 22 | a << 10)) + (a & b ^ a & c ^ b & c) | 0;
        h = g; g = f; f = e; e = d + t1 | 0; d = c; c = b; b = a; a = t1 + t2 | 0;
      }
      [a, b, c, d, e, f, g, h].forEach((value, index) => { hash[index] = hash[index] + value | 0; });
    }
    let binary = '';
    for (const word of hash) binary += String.fromCharCode(word >>> 24, word >>> 16 & 255, word >>> 8 & 255, word & 255);
    return btoa(binary);
  };
  const PROLOGUE = __PROLOGUE__;
  // Whether the script's directive prologue makes it strict: string literal statements at its
  // start, around comments, one of them exactly 'use strict'. One linear pass; a form it does
  // not recognise leaves the script sloppy and changes nothing else.
  const LINE_BREAK = /[\n\r\u2028\u2029]/;
  const CONTINUES = /^(?:[([.,?:+\-*/%<>=&|^`]|!=|in\b|instanceof\b)/;
  const isStrict = code => {
    let at = 0, strict = false;
    // Skips whitespace and comments, including a classic script's HTML-like ones (`<!--`, and
    // `-->` first on a line); tells whether a line break was among them.
    const skip = () => {
      let broken = false, lineStart = at === 0;
      while (at < code.length) {
        if (/\s/.test(code[at])) {
          if (LINE_BREAK.test(code[at])) broken = lineStart = true;
          at += 1;
        } else if (code.startsWith('//', at) || code.startsWith('<!--', at) || (lineStart && code.startsWith('-->', at))) {
          while (at < code.length && !LINE_BREAK.test(code[at])) at += 1;
        } else if (code.startsWith('/*', at)) {
          const end = code.indexOf('*/', at + 2);
          const stop = end < 0 ? code.length : end + 2;
          if (LINE_BREAK.test(code.slice(at, stop))) broken = lineStart = true;
          at = stop;
        } else break;
      }
      return broken;
    };
    for (;;) {
      skip();
      const quote = code[at];
      if (quote !== '"' && quote !== "'") return strict;
      let end = at + 1;
      while (end < code.length && code[end] !== quote && !LINE_BREAK.test(code[end])) end += code[end] === '\\' ? 2 : 1;
      if (code[end] !== quote) return strict;
      const literal = code.slice(at + 1, end);
      at = end + 1;
      // The statement ends at `;`, at the end, or at a line break before a token that cannot
      // continue the expression (`++` and `--` never do across one); otherwise the literal is
      // part of an expression.
      const broken = skip(), next = code.slice(at, at + 11);
      if (code[at] === ';') at += 1;
      else if (at < code.length && !(broken && (/^(?:\+\+|--)/.test(next) || !CONTINUES.test(next)))) return strict;
      strict ||= literal === 'use strict';
    }
  };
  // A hashbang comment is valid only as a script's first characters, so it stays first, on a
  // line of its own before the prologue.
  const withPrologue = code => {
    const hashbang = /^#![^\n\r\u2028\u2029]*/.exec(code)?.[0] ?? '', rest = code.slice(hashbang.length);
    return (hashbang && hashbang + '\n') + (isStrict(rest) ? "'use strict';" : '') + PROLOGUE + rest;
  };
  // HTML's script type rules: the scripts a browser runs, not data blocks such as shaders or JSON.
  const JS_TYPES = ['application/ecmascript', 'application/javascript', 'application/x-ecmascript',
    'application/x-javascript', 'text/ecmascript', 'text/javascript', 'text/javascript1.0',
    'text/javascript1.1', 'text/javascript1.2', 'text/javascript1.3', 'text/javascript1.4',
    'text/javascript1.5', 'text/jscript', 'text/livescript', 'text/x-ecmascript', 'text/x-javascript', 'module'];
  const isRunnable = script => {
    const type = script.getAttribute('type'), language = script.getAttribute('language');
    if (type === '' || (type === null && !language)) return true;
    return JS_TYPES.includes((type === null ? 'text/' + language : type)
      .replace(/^[\t\n\f\r ]+|[\t\n\f\r ]+$/g, '').toLowerCase());
  };
  // An element's start tag with its attributes: in the view's body the parser merges them into
  // its own html and body elements, as it did when the source was the body itself.
  const startTag = element => element.attributes.length
    ? element.cloneNode(false).outerHTML.replace(/<\/[^>]*>$/, '') : '';
  // The view document for `init` (state, theme, actions, assets, keep_awake, libraries, source).
  // The source is parsed as the view's body and serialized again with the prologue in front of
  // each script; the parser here runs without scripting, but a noscript's content serializes to
  // the text the view's parser makes of it. The view's parser runs the scripts as before, over
  // normalized markup: content the parser moves (e.g. out of a table) is already in place when
  // an earlier script runs. The policy lists the runtime and those scripts.
  const viewDocument = init => {
    const libraries = Array.from(init.libraries, code => withPrologue(String(code)).replace(/<\/script/gi, '<\\/script'));
    const scripts = [RUNTIME, ...libraries];
    const view = new DOMParser().parseFromString('<!doctype html><html><head></head><body>' + init.source, 'text/html');
    for (const script of view.body.querySelectorAll('script')) {
      if (isRunnable(script) && !script.closest('noscript')) scripts.push(script.textContent = withPrologue(script.textContent));
    }
    const hashes = Array.from(new Set(scripts.map(sha256)), hash => "'sha256-" + hash + "'");
    const data = JSON.stringify({ state: init.state, theme: init.theme, actions: init.actions, assets: init.assets,
      keep_awake: init.keep_awake }).replace(/</g, '\\u003c');
    const script = code => '<script>' + code + '</scr' + 'ipt>';
    return '<!doctype html><html><head><meta charset="utf-8">'
      + '<meta http-equiv="Content-Security-Policy" content="script-src ' + hashes.join(' ') + " 'unsafe-eval'\">"
      + '<meta name="viewport" content="width=device-width, initial-scale=1"><style id="cognis-theme"></style>'
      + '<style id="cognis-fonts"></style><script type="application/json" id="cognis-init">' + data + '</scr' + 'ipt>'
      + script(RUNTIME) + libraries.map(script).join('') + '</head><body>'
      + startTag(view.documentElement) + startTag(view.body) + view.body.innerHTML;
  };
"""

_SHELL = r"""
(() => {
  'use strict';
  const CHANNEL = '__CHANNEL__';
  const MAX_CHARS = __MAX_CHARS__;
  const MAX_MESSAGES = __MAX_MESSAGES__;
  __VIEW_DOCUMENT__
  const host = window.parent;
  if (host === window) return;
  let instance = null, inner = null, loads = 0, loaded = false, fontsCss = null;
  // A browser paints an opaque canvas behind an iframe whose color-scheme differs from its
  // document's. Every iframe in the chain therefore matches its document: the viewer's iframe and
  // this shell are both pinned to `light` (an unset or `normal` scheme resolves from the host page's
  // meta tag and the OS, so the two disagree), and the nested frame follows the block's own
  // theme mode, which the block declares for itself.
  const scheme = theme => theme && theme.mode === 'dark' ? 'dark' : 'light';
  // The viewer sends its bundled Archivo as bytes after `init`; the view gets it as a data: font, the
  // only kind its sandbox allows, so custom views match the document's type without any network font.
  // Only this shell builds the CSS, so the view never receives font markup from anywhere else.
  const toBase64 = bytes => {
    let text = '';
    for (let at = 0; at < bytes.length; at += 8192) text += String.fromCharCode.apply(null, bytes.subarray(at, at + 8192));
    return btoa(text);
  };
  const fontCss = fonts => (Array.isArray(fonts) ? fonts : [])
    .filter(font => font && font.family === 'Archivo' && font.bytes instanceof ArrayBuffer && font.bytes.byteLength <= 65536)
    .map(font => '@font-face{font-family:Archivo;font-style:normal;font-weight:400 600;src:url(data:font/woff2;base64,'
      + toBase64(new Uint8Array(font.bytes)) + ') format("woff2")}').join('');
  // The view listens only once its scripts have run (the first load): a message posted earlier is lost.
  const deliverFonts = () => {
    if (!loaded || fontsCss === null || !inner) return;
    inner.contentWindow.postMessage({ channel: CHANNEL, type: 'fonts', css: fontsCss }, '*');
    fontsCss = null;
  };
  const start = message => {
    instance = message.instance;
    inner = document.createElement('iframe');
    inner.style.colorScheme = scheme(message.theme);
    inner.setAttribute('sandbox', 'allow-scripts');
    inner.setAttribute('title', 'Custom view');
    inner.srcdoc = viewDocument({ state: message.state, theme: message.theme, actions: message.actions,
      assets: message.assets, keep_awake: message.keep_awake === true, libraries: message.libraries,
      source: message.source });
    // The srcdoc loads once; another load is a refused navigation's error page.
    inner.addEventListener('load', () => {
      if (++loads < 2) { loaded = true; deliverFonts(); return; }
      inner.remove();
      inner = null;
      host.postMessage({ channel: CHANNEL, instance, type: 'navigated' }, '*');
    });
    document.body.append(inner);
  };
  // Bound what block code can make the viewer clone and queue; the viewer validates again.
  // Only plain JSON passes, unchanged: no Date, Map or other value is coerced into a string.
  // awake: whether the view's last relayed keep-awake request turned it on.
  let windowStart = 0, relayed = 0, awake = false;
  const plain = (value, depth, budget) => {
    if (++budget.nodes > 10000 || budget.chars > MAX_CHARS || depth > 16) return false;
    if (value === null || typeof value === 'boolean') return true;
    if (typeof value === 'string') return (budget.chars += value.length) <= MAX_CHARS;
    if (typeof value === 'number') return Number.isFinite(value);
    if (Array.isArray(value)) {
      // every() skips holes and side properties; only dense, index-only arrays pass.
      if (value.length > 10000) return false;
      const keys = Object.keys(value);
      if (keys.length !== value.length || !keys.every((key, index) => key === String(index))) return false;
      return value.every(item => plain(item, depth + 1, budget));
    }
    if (typeof value !== 'object' || Object.getPrototypeOf(value) !== Object.prototype) return false;
    return Object.keys(value).every(key => (budget.chars += key.length) <= MAX_CHARS && plain(value[key], depth + 1, budget));
  };
  // Exactly what cognis.keepAwake sends, so the viewer accepts every one counted here.
  const keepAwake = message => Object.getPrototypeOf(message) === Object.prototype
    && Object.keys(message).sort().join(',') === 'channel,on,request,type' && message.type === 'keep_awake'
    && typeof message.on === 'boolean' && Number.isSafeInteger(message.request) && message.request > 0;
  const relay = message => {
    const now = performance.now();
    if (now - windowStart > 1000) { windowStart = now; relayed = 0; }
    // The stop that follows a start always passes, so a burst of other messages (a timer's
    // last render, its errors) never keeps the screen wake lock held. Further stops count.
    const request = keepAwake(message);
    if (!(request && awake && !message.on) && ++relayed > MAX_MESSAGES) return;
    if (Object.getPrototypeOf(message) !== Object.prototype || !plain(message, 0, { nodes: 0, chars: 0 })) return;
    if (request) awake = message.on;
    // Proven plain JSON: its encoding is exact and bounded, so the envelope limit is too.
    const envelope = Object.assign({}, message, { channel: CHANNEL, instance });
    // A gesture inside the view activates this shell (activation reaches ancestors), one in
    // the viewer does not (it never reaches descendants), so the viewer learns where the
    // gesture happened. The block cannot set this field: it is always overwritten here.
    if (['open_link', 'run_action', 'keep_awake', 'switch_window'].includes(message.type)) envelope.activated = navigator.userActivation?.isActive === true;
    if (JSON.stringify(envelope).length > MAX_CHARS) return;
    host.postMessage(envelope, '*');
  };
  window.addEventListener('message', event => {
    const message = event.data;
    if (!message || typeof message !== 'object' || message.channel !== CHANNEL) return;
    if (inner && event.source === inner.contentWindow) {
      relay(message);
    } else if (event.source === host && message.type === 'init' && instance === null) {
      start(message);
    } else if (event.source === host && inner && message.instance === instance && message.type === 'fonts') {
      fontsCss = fontCss(message.fonts);
      deliverFonts();
    } else if (event.source === host && inner && message.instance === instance) {
      const forward = Object.assign({}, message);
      delete forward.instance;
      if (message.type === 'theme') inner.style.colorScheme = scheme(message.theme);
      inner.contentWindow.postMessage(forward, '*');
    }
  });
  host.postMessage({ channel: CHANNEL, type: 'ready' }, '*');
})();
"""


def _js_string(value: str) -> str:
    """A JSON string literal that cannot end an inline script or open a comment there."""
    return json.dumps(value).replace("<", "\\u003c")


_RUNTIME = _RUNTIME.replace("__CHANNEL__", _js_string(CUSTOM_FRAME_CHANNEL)).replace(
    "__MAX_HEIGHT__", str(CUSTOM_FRAME_MAX_HEIGHT)
)
# The browser hashes the runtime as the view's parser reads it; inside a script, `</script`
# would end it early and a carriage return would become a line feed.
if "</script" in _RUNTIME.lower() or "\r" in _RUNTIME or not _RUNTIME.isascii():
    raise RuntimeError("The custom view runtime must be plain ASCII script text")

# Builds the view document; the shell runs it, and so does the agent preview's stand-in host.
CUSTOM_VIEW_DOCUMENT_SCRIPT = _VIEW_DOCUMENT.replace("__PROLOGUE__", _js_string(_PROLOGUE)).replace(
    "__RUNTIME__", _js_string(_RUNTIME)
)

CUSTOM_FRAME_HTML = (
    '<!doctype html><html><head><meta charset="utf-8"><title>Custom view</title><style>'
    "html{color-scheme:light}html,body{margin:0;height:100%;overflow:hidden;background:transparent}"
    "iframe{display:block;width:100%;height:100%;border:0}</style></head><body><script>"
    + _SHELL.replace("__CHANNEL__", CUSTOM_FRAME_CHANNEL)
    .replace("__MAX_CHARS__", str(CUSTOM_FRAME_MAX_MESSAGE_CHARS))
    .replace("__MAX_MESSAGES__", str(CUSTOM_FRAME_MAX_MESSAGES_PER_SECOND))
    .replace("__VIEW_DOCUMENT__", CUSTOM_VIEW_DOCUMENT_SCRIPT)
    + "</script></body></html>"
)
CUSTOM_FRAME_ETAG = '"' + hashlib.sha256(CUSTOM_FRAME_HTML.encode()).hexdigest()[:32] + '"'
