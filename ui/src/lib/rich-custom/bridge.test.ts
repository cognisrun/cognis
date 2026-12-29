import { afterEach, describe, expect, it, vi } from 'vitest';
import { connectCustomFrame, type CustomFrameHost } from './bridge';
import { CUSTOM_CHANNEL } from './protocol';

function setup(overrides: Partial<CustomFrameHost> = {}) {
  const frame = document.createElement('iframe');
  document.body.append(frame);
  const posted: Record<string, unknown>[] = [];
  const frameWindow = frame.contentWindow!;
  // Like the browser, which structured-clones what it posts: a reactive proxy throws here.
  vi.spyOn(frameWindow, 'postMessage').mockImplementation(message => { posted.push(structuredClone(message) as Record<string, unknown>); });
  const host: CustomFrameHost = {
    source: '<p>view</p>', libraries: [], assets: [], asset: vi.fn(async () => ({})), actions: {},
    state: () => ({ data: { total: 1 }, params: { process: 'All' }, status: 'fresh', error: null, can_act: true }),
    theme: () => ({ mode: 'dark', tokens: { '--cognis-text': 'rgb(1, 2, 3)' }, series: [] }),
    resize: vi.fn(), setParams: vi.fn(async () => {}), error: vi.fn(), navigated: vi.fn(), openLink: vi.fn(), switchWindow: vi.fn(),
    runAction: vi.fn(async () => ({ status: 'running' as const, run_id: 'run_1', error: null })),
    canKeepAwake: false, keepAwake: vi.fn(async () => false),
    ...overrides,
  };
  const connection = connectCustomFrame(frame, host);
  const send = (data: unknown, source: MessageEventSource | null = frameWindow, origin = 'null') =>
    window.dispatchEvent(new MessageEvent('message', { data, source, origin }));
  return { frame, host, posted, connection, send };
}

async function started() {
  const context = setup();
  context.send({ channel: CUSTOM_CHANNEL, type: 'ready' });
  const init = context.posted[0];
  return { ...context, instance: init.instance as string, init };
}

afterEach(() => { document.body.replaceChildren(); vi.restoreAllMocks(); });

describe('custom frame bridge', () => {
  it('suspends inactive views and only accepts requests again on resume', async () => {
    const { connection, send, host, posted, instance } = await started();
    const resize = { channel: CUSTOM_CHANNEL, instance, type: 'resize', height: 290 };
    connection.active(false);
    expect(posted.at(-1)?.type).toBe('suspend');
    send(resize);
    expect(host.resize).not.toHaveBeenCalled();
    connection.active(true);
    expect(posted.at(-1)?.type).toBe('resume');
    send(resize);
    expect(host.resize).toHaveBeenCalledWith(290);
    connection.dispose();
  });
  it('answers ready with the declared source, state and theme only', async () => {
    const { init } = await started();
    expect(init).toMatchObject({
      channel: CUSTOM_CHANNEL, type: 'init', source: '<p>view</p>', libraries: [], actions: {},
      state: { data: { total: 1 }, params: { process: 'All' }, status: 'fresh', error: null, can_act: true },
      theme: { mode: 'dark', tokens: { '--cognis-text': 'rgb(1, 2, 3)' } },
    });
    expect(JSON.stringify(init)).not.toMatch(/bearer|cookie|https?:|\/api\/|art_/i);
  });

  it('delivers state, params and actions that are reactive proxies', async () => {
    // What a runes parent hands down: nested proxies, which structuredClone rejects.
    const proxied = <T extends object>(value: T): T => new Proxy(value, {});
    const state = {
      data: proxied({ garden_hide: proxied(['done']) }), params: proxied({ hide: proxied(['done']) }),
      status: 'fresh', error: null, can_act: true,
    };
    const { connection, send, posted } = setup({
      state: () => proxied(state),
      actions: proxied({ log: proxied({ label: 'Log', inputs: proxied({}) }) }),
      theme: () => proxied({ mode: 'light' as const, tokens: proxied({ '--cognis-text': 'rgb(1, 2, 3)' }), series: proxied(['#111']) }),
    });
    send({ channel: CUSTOM_CHANNEL, type: 'ready' });
    expect(posted[0]).toMatchObject({
      type: 'init', actions: { log: { label: 'Log' } },
      state: { data: { garden_hide: ['done'] }, params: { hide: ['done'] } }, theme: { series: ['#111'] },
    });
    state.data.garden_hide.push('later');
    connection.update();
    expect(posted.at(-1)).toMatchObject({ type: 'state', state: { data: { garden_hide: ['done', 'later'] } } });
    connection.dispose();
  });

  it('sends Archivo after init, and a failed font fetch is retried by the next view', async () => {
    const bytes = new Uint8Array([1, 2, 3]).buffer;
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({ ok: false })
      .mockResolvedValue({ ok: true, arrayBuffer: async () => bytes });
    vi.stubGlobal('fetch', fetchMock);
    vi.resetModules();
    const fresh = await import('./bridge');
    const open = () => {
      const frame = document.createElement('iframe');
      document.body.append(frame);
      const posted: Record<string, unknown>[] = [];
      vi.spyOn(frame.contentWindow!, 'postMessage').mockImplementation(message => { posted.push(message as Record<string, unknown>); });
      const host = {
        source: '<p>view</p>', libraries: [], assets: [], asset: vi.fn(async () => ({})), actions: {},
        state: () => ({ data: null, params: {}, status: 'fresh', error: null, can_act: false }),
        theme: () => ({ mode: 'light' as const, tokens: {}, series: [] }),
        resize: vi.fn(), setParams: vi.fn(async () => {}), error: vi.fn(), navigated: vi.fn(), openLink: vi.fn(), switchWindow: vi.fn(),
        runAction: vi.fn(), canKeepAwake: false, keepAwake: vi.fn(async () => false),
      } as unknown as CustomFrameHost;
      fresh.connectCustomFrame(frame, host);
      window.dispatchEvent(new MessageEvent('message', { data: { channel: CUSTOM_CHANNEL, type: 'ready' }, source: frame.contentWindow, origin: 'null' }));
      return posted;
    };

    const first = open();
    expect(first[0]).toMatchObject({ type: 'init' });
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    await new Promise(resolve => setTimeout(resolve, 0));
    expect(first.some(message => message.type === 'fonts')).toBe(false);

    const second = open();
    expect(second[0]).toMatchObject({ type: 'init' });
    await vi.waitFor(() => expect(second.find(message => message.type === 'fonts')).toMatchObject({
      fonts: [{ family: 'Archivo', bytes }],
    }));
    vi.unstubAllGlobals();
  });

  it('ignores messages from other windows, real origins and before ready', async () => {
    const { host, posted, send } = setup();
    send({ channel: CUSTOM_CHANNEL, type: 'ready' }, window);
    send({ channel: CUSTOM_CHANNEL, type: 'ready' }, null);
    send({ channel: CUSTOM_CHANNEL, type: 'ready' }, undefined as never, 'https://evil.example');
    expect(posted).toEqual([]);
    send({ channel: CUSTOM_CHANNEL, instance: 'guess', type: 'resize', height: 500 });
    expect(host.resize).not.toHaveBeenCalled();
  });

  it('routes valid requests and replies with their outcome', async () => {
    const setParams = vi.fn(async () => { throw new Error('Value for process is outside its declared type or bounds.'); });
    const context = setup({ setParams });
    context.send({ channel: CUSTOM_CHANNEL, type: 'ready' });
    const instance = context.posted[0].instance as string;
    context.send({ channel: CUSTOM_CHANNEL, instance, type: 'resize', height: 512 });
    expect(context.host.resize).toHaveBeenCalledWith(512);
    context.send({ channel: CUSTOM_CHANNEL, instance, type: 'set_params', request: 3, params: { process: 'Mars' } });
    await vi.waitFor(() => expect(context.posted.at(-1)).toMatchObject({
      type: 'reply', request: 3, ok: false, error: 'Value for process is outside its declared type or bounds.',
    }));
    context.send({ channel: CUSTOM_CHANNEL, instance, type: 'run_action', request: 4, name: 'log', inputs: { grams: 18 }, activated: true });
    await vi.waitFor(() => expect(context.posted.at(-1)).toMatchObject({
      type: 'reply', request: 4, ok: true, result: { status: 'running', run_id: 'run_1' },
    }));
    // jsdom has no user activation: the viewer must report the request as not activated.
    expect(context.host.runAction).toHaveBeenCalledWith('log', { grams: 18 }, false, expect.any(Function));
  });

  it('drops malformed and oversized messages and floods beyond its rate', async () => {
    const { host, instance, send } = await started();
    send({ channel: CUSTOM_CHANNEL, instance, type: 'resize', height: 1, extra: true });
    send({ channel: CUSTOM_CHANNEL, instance, type: 'set_params', request: 1, params: { notes: 'x'.repeat(70_000) } });
    expect(host.resize).not.toHaveBeenCalled();
    expect(host.setParams).not.toHaveBeenCalled();
    send({ channel: CUSTOM_CHANNEL, instance, type: 'keep_awake', request: 8, on: true, activated: true });
    for (let index = 0; index < 100; index++) send({ channel: CUSTOM_CHANNEL, instance, type: 'resize', height: 100 + index });
    expect((host.resize as ReturnType<typeof vi.fn>).mock.calls.length).toBeLessThan(60);
    // The stop after a start, and the shell's notice that it removed the view, still get
    // through, so a busy view cannot keep the lock held. Repeated stops and starts do not.
    send({ channel: CUSTOM_CHANNEL, instance, type: 'keep_awake', request: 9, on: false, activated: false });
    send({ channel: CUSTOM_CHANNEL, instance, type: 'keep_awake', request: 10, on: false, activated: false });
    send({ channel: CUSTOM_CHANNEL, instance, type: 'keep_awake', request: 11, on: true, activated: true });
    expect((host.keepAwake as ReturnType<typeof vi.fn>).mock.calls).toEqual([[true, false], [false, false]]);
    send({ channel: CUSTOM_CHANNEL, instance, type: 'navigated' });
    expect(host.navigated).toHaveBeenCalled();
  });

  it('passes link requests with their activation and replies with the outcome', async () => {
    const openLink = vi.fn((url: string, activated: boolean) => {
      if (!activated) throw new Error('Open links from a click or key press inside the view.');
    });
    const context = setup({ openLink });
    context.send({ channel: CUSTOM_CHANNEL, type: 'ready' });
    const instance = context.posted[0].instance as string;
    context.send({ channel: CUSTOM_CHANNEL, instance, type: 'open_link', request: 7, url: 'https://kofio.cz/', activated: true });
    // jsdom has no user activation, so the request arrives without a gesture.
    expect(openLink).toHaveBeenCalledWith('https://kofio.cz/', false);
    expect(context.posted.at(-1)).toMatchObject({
      type: 'reply', request: 7, ok: false, error: 'Open links from a click or key press inside the view.',
    });
  });

  it('passes the window switcher keys only from the view that has the focus, and always their release', async () => {
    const { frame, host, send, instance } = await started();
    const keys = (held: boolean) => send({ channel: CUSTOM_CHANNEL, instance, type: 'switch_window', back: true, held, activated: true });
    keys(true);
    expect(host.switchWindow).not.toHaveBeenCalled();
    frame.tabIndex = 0;
    frame.focus();
    keys(true);
    expect(host.switchWindow).toHaveBeenLastCalledWith(true, true);
    frame.blur();
    keys(false);
    expect(host.switchWindow).toHaveBeenLastCalledWith(true, false);
  });

  it('passes keep-awake requests with a gesture inside the view and tells the view whether it can', async () => {
    const keepAwake = vi.fn(async (on: boolean, activated: boolean) => {
      if (on && !activated) throw new Error('Keep the screen awake from a click or key press inside the view.');
      return on;
    });
    const context = setup({ keepAwake, canKeepAwake: true });
    context.send({ channel: CUSTOM_CHANNEL, type: 'ready' });
    const init = context.posted[0];
    expect(init.keep_awake).toBe(true);
    const instance = init.instance as string;
    // The block claims a gesture, but the viewer has none: refused.
    context.send({ channel: CUSTOM_CHANNEL, instance, type: 'keep_awake', request: 1, on: true, activated: true });
    await vi.waitFor(() => expect(context.posted.at(-1)).toMatchObject({
      type: 'reply', request: 1, ok: false, error: 'Keep the screen awake from a click or key press inside the view.',
    }));
    Object.defineProperty(navigator, 'userActivation', { value: { isActive: true }, configurable: true });
    try {
      context.frame.focus();
      // The shell saw no gesture inside the view (one in the viewer): still not activated.
      context.send({ channel: CUSTOM_CHANNEL, instance, type: 'keep_awake', request: 2, on: true, activated: false });
      await vi.waitFor(() => expect(context.posted.at(-1)).toMatchObject({ type: 'reply', request: 2, ok: false }));
      context.send({ channel: CUSTOM_CHANNEL, instance, type: 'keep_awake', request: 3, on: true, activated: true });
      await vi.waitFor(() => expect(context.posted.at(-1)).toMatchObject({ type: 'reply', request: 3, ok: true, result: true }));
    } finally {
      delete (navigator as unknown as Record<string, unknown>).userActivation;
    }
    // Turning it off needs no gesture.
    context.send({ channel: CUSTOM_CHANNEL, instance, type: 'keep_awake', request: 4, on: false, activated: false });
    await vi.waitFor(() => expect(context.posted.at(-1)).toMatchObject({ type: 'reply', request: 4, ok: true, result: false }));
    expect(keepAwake.mock.calls).toEqual([[true, false], [true, false], [true, true], [false, false]]);
  });

  it('pushes only changed state and stops after dispose', async () => {
    let total = 1;
    const context = setup({
      state: () => ({ data: { total }, params: {}, status: 'fresh', error: null, can_act: false }),
    });
    context.send({ channel: CUSTOM_CHANNEL, type: 'ready' });
    context.connection.update();
    expect(context.posted).toHaveLength(1);
    total = 2;
    context.connection.update();
    expect(context.posted.at(-1)).toMatchObject({ type: 'state', state: { data: { total: 2 } } });
    context.connection.dispose();
    total = 3;
    context.connection.update();
    expect(context.posted).toHaveLength(2);
  });
});
