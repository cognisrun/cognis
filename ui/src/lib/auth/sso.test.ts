import { afterEach, describe, expect, it, vi } from 'vitest';

const host = vi.hoisted(() => ({ native: false, apiBase: '' }));
vi.mock('$lib/native/host', () => ({ isNativeHost: () => host.native }));
vi.mock('$lib/config', () => ({
  getApiBaseUrl: () => host.apiBase,
  apiUrl: (path: string) => (host.apiBase ? `${host.apiBase}${path}` : path)
}));

import { loadSsoMethod, safeReturnPath, ssoErrorMessage, ssoLoginUrl } from './sso';

const method = { display_name: 'Example ID', login_url: '/api/auth/oidc/login' };

function methods(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

afterEach(() => {
  vi.restoreAllMocks();
  host.native = false;
  host.apiBase = '';
});

describe('safeReturnPath', () => {
  it.each([
    ['/', '/'],
    ['/chat/abc?tab=files#top', '/chat/abc?tab=files#top'],
    ['/a/b//c', '/a/b//c']
  ])('keeps a path on this site: %s', (raw, expected) => {
    expect(safeReturnPath(raw)).toBe(expected);
  });

  it.each([
    [null], [undefined], [''], ['chat'], ['https://evil.example/'], ['//evil.example/'], ['/\\evil.example/'],
    ['/chat\\..'], ['/chat\nSet-Cookie: x'], ['/chat\u007f'], ['javascript:alert(1)'], [`/${'a'.repeat(1024)}`]
  ])('sends anything else to the start page: %j', (raw) => {
    expect(safeReturnPath(raw)).toBe('/');
  });
});

describe('loadSsoMethod', () => {
  it('returns the provider the server offers', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(methods({ password: true, sso: method }));
    expect(await loadSsoMethod()).toEqual(method);
    expect(String(fetchMock.mock.calls[0][0])).toBe('/api/auth/methods');
  });

  it.each([
    ['no provider', methods({ password: true, sso: null })],
    ['an older server', methods({ detail: 'Not Found' }, 404)],
    ['a sign-in outside this server', methods({ password: true, sso: { ...method, login_url: 'https://evil.example/login' } })],
    ['a protocol-relative sign-in', methods({ password: true, sso: { ...method, login_url: '//evil.example/login' } })],
    ['a malformed answer', methods({ sso: { login_url: '/api/auth/oidc/login' } })]
  ])('offers nothing for %s', async (_name, response) => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(response);
    expect(await loadSsoMethod()).toBeNull();
  });

  it('offers nothing when the server cannot be reached', async () => {
    vi.spyOn(globalThis, 'fetch').mockRejectedValueOnce(new TypeError('Failed to fetch'));
    expect(await loadSsoMethod()).toBeNull();
  });

  it('is not asked in the Mac app or for an API on another origin', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(methods({ password: true, sso: method }));
    host.native = true;
    expect(await loadSsoMethod()).toBeNull();
    host.native = false;
    host.apiBase = 'https://api.example.com';
    expect(await loadSsoMethod()).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();

    host.apiBase = window.location.origin;
    expect(await loadSsoMethod()).toEqual(method);
  });
});

describe('ssoLoginUrl', () => {
  it('starts the sign-in on this server and carries a safe return path', () => {
    expect(ssoLoginUrl(method, '/chat/abc?tab=files')).toBe('/api/auth/oidc/login?returnTo=%2Fchat%2Fabc%3Ftab%3Dfiles');
    expect(ssoLoginUrl(method, '//evil.example/')).toBe('/api/auth/oidc/login?returnTo=%2F');
  });
});

describe('ssoErrorMessage', () => {
  it('has nothing to say without a code', () => {
    expect(ssoErrorMessage(null)).toBeNull();
    expect(ssoErrorMessage('')).toBeNull();
  });

  it.each([
    'unavailable', 'provider_denied', 'expired', 'email_missing', 'email_unverified', 'not_provisioned',
    'account_disabled', 'identity_conflict', 'rate_limited'
  ])('explains %s in its own words', (code) => {
    const message = ssoErrorMessage(code);
    expect(message).toBeTruthy();
    expect(message).not.toBe(ssoErrorMessage('something-else'));
  });

  it('never shows text taken from the address', () => {
    for (const code of ['constructor', '__proto__', 'toString', '<script>alert(1)</script>']) {
      expect(ssoErrorMessage(code)).toBe('Single sign-on failed. Try again.');
    }
  });
});
