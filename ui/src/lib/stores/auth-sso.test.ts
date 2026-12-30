import { afterEach, describe, expect, it, vi } from 'vitest';
import 'fake-indexeddb/auto';
import { IDBFactory } from 'fake-indexeddb';

vi.mock('$app/environment', () => ({ browser: true }));

const jsonHeaders = { 'Content-Type': 'application/json' };
const ada = { email: 'ada@example.com', name: 'Ada', role: 'user', has_password: false };
const grace = { email: 'grace@example.com', name: 'Grace', role: 'user', has_password: true };
const INCOMPLETE = 'Single sign-on did not complete. Try again.';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: jsonHeaders });
}

function session(user: typeof ada): Response {
  return json({ status: 'authenticated', user, expires_at: '2099-01-01T00:00:00Z' });
}

/** The page as the browser loads it after the provider's redirect: new scripts, the same stored profile. */
async function loadPage() {
  vi.resetModules();
  const [{ auth }, { documentCoordination }] = await Promise.all([
    import('./auth'), import('$lib/document-coordination')
  ]);
  return { auth, documentCoordination };
}

function requested(fetchMock: { mock: { calls: unknown[][] } }): string[] {
  return fetchMock.mock.calls.map(([url]) => String(url).split('/').at(-1) ?? '');
}

describe('single sign-on completion', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    globalThis.indexedDB = new IDBFactory();
    localStorage.clear();
  });

  it('signs in after an explicit sign-out, which a session check alone never does', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch');
    const before = await loadPage();
    fetchMock.mockResolvedValueOnce(session(ada)).mockResolvedValueOnce(json({ ok: true }));
    await before.auth.login(ada.email, 'password');
    await before.auth.logout();
    expect(requested(fetchMock)).toEqual(['login', 'logout']);

    // The provider's redirect created a session, but this profile still holds the sign-out.
    const { auth, documentCoordination } = await loadPage();
    await auth.bootstrap();
    expect(auth.getSnapshot().status).toBe('anonymous');
    expect(fetchMock).toHaveBeenCalledTimes(2);

    fetchMock.mockResolvedValueOnce(json(ada));
    await auth.completeSso();
    expect(auth.getSnapshot()).toMatchObject({ status: 'authenticated', user: ada, offline: false });
    expect(requested(fetchMock).at(-1)).toBe('me');
    // The account is this profile's again: its requests go out.
    await documentCoordination().capture().validate();
  });

  it('stays signed out when the server has no session', async () => {
    const { auth, documentCoordination } = await loadPage();
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(json({}, 401));

    await expect(auth.completeSso()).rejects.toThrow(INCOMPLETE);

    expect(auth.getSnapshot()).toMatchObject({ status: 'anonymous', user: null, error: INCOMPLETE });
    expect(() => documentCoordination().capture()).toThrow();
  });

  it('reports an unreachable server and stays signed out', async () => {
    const { auth } = await loadPage();
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(json({}, 503));

    await expect(auth.completeSso()).rejects.toThrow('The server is temporarily unavailable.');

    expect(auth.getSnapshot()).toMatchObject({ status: 'anonymous', user: null });
  });

  it('replaces another account this profile showed', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch');
    const before = await loadPage();
    fetchMock.mockResolvedValueOnce(session(grace));
    await before.auth.login(grace.email, 'password');

    // The person signed in at the provider as someone else: the server's session is Ada's now.
    const { auth, documentCoordination } = await loadPage();
    fetchMock.mockResolvedValueOnce(json(ada));
    await auth.bootstrap();
    expect(auth.getSnapshot()).toMatchObject({ status: 'anonymous', user: null });

    fetchMock.mockResolvedValueOnce(json(ada));
    await auth.completeSso();
    expect(auth.getSnapshot()).toMatchObject({ status: 'authenticated', user: ada });
    expect(documentCoordination().capture().owner).toContain(ada.email);
  });
});
