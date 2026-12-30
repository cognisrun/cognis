import { fetchWithTimeout } from '$lib/api/fetch';
import { apiUrl, getApiBaseUrl } from '$lib/config';
import { isNativeHost } from '$lib/native/host';
import type { AuthMethodsResponse, SsoMethod } from '$lib/types/api';

const METHODS_TIMEOUT_MS = 5_000;
const MAX_RETURN_PATH_LENGTH = 1024;

/**
 * A path on this site to continue at after sign-in; anything else becomes `/`. Nothing a browser could
 * read as another host passes (`//host`, `/\host`). The server applies the same rule (`safe_return_path`).
 */
export function safeReturnPath(raw: string | null | undefined): string {
  if (!raw || raw.length > MAX_RETURN_PATH_LENGTH) return '/';
  if (!raw.startsWith('/') || raw.startsWith('//') || raw.includes('\\')) return '/';
  for (let index = 0; index < raw.length; index++) {
    const code = raw.charCodeAt(index);
    if (code < 0x20 || code === 0x7f) return '/';
  }
  return raw;
}

/**
 * Single sign-on leaves for the provider and returns to this origin's login page. That works only where
 * the API shares the page's origin, and not in the Mac app, whose web view never leaves Cognis.
 */
function ssoPossibleHere(): boolean {
  if (typeof window === 'undefined' || isNativeHost()) return false;
  const base = getApiBaseUrl();
  if (!base) return true;
  try {
    return new URL(base, window.location.origin).origin === window.location.origin;
  } catch {
    return false;
  }
}

/** The single sign-on method of this server, or null when there is none or the server cannot say. */
export async function loadSsoMethod(): Promise<SsoMethod | null> {
  if (!ssoPossibleHere()) return null;
  try {
    const response = await fetchWithTimeout(apiUrl('/api/auth/methods'), { credentials: 'include' }, {
      timeoutMs: METHODS_TIMEOUT_MS
    });
    if (!response.ok) return null;
    const sso = ((await response.json()) as Partial<AuthMethodsResponse>).sso;
    if (!sso || typeof sso.display_name !== 'string' || typeof sso.login_url !== 'string') return null;
    // The sign-in starts on this server only.
    if (safeReturnPath(sso.login_url) !== sso.login_url) return null;
    return { display_name: sso.display_name, login_url: sso.login_url };
  } catch {
    return null;
  }
}

/** Where the browser goes to start a single sign-on that ends at `returnTo`. */
export function ssoLoginUrl(method: SsoMethod, returnTo: string): string {
  return `${apiUrl(method.login_url)}?returnTo=${encodeURIComponent(safeReturnPath(returnTo))}`;
}

const SSO_ERRORS: Record<string, string> = {
  unavailable: 'Single sign-on is not available right now. Try again in a moment.',
  provider_denied: 'The sign-in was cancelled or refused by the provider.',
  expired: 'The sign-in took too long or was started elsewhere. Try again.',
  email_missing: 'The provider did not share your email address, so Cognis cannot find your account.',
  email_unverified: 'Your email address is not verified at the provider.',
  not_provisioned: 'There is no Cognis account for you yet. Ask an administrator for access.',
  account_disabled: 'This Cognis account is disabled. Ask an administrator.',
  identity_conflict: 'This account is linked to another single sign-on identity. Ask an administrator to remove the link.',
  rate_limited: 'Too many sign-in attempts. Wait a minute and try again.'
};

/** What to tell the person for the `sso_error` code the server returned to the login page. */
export function ssoErrorMessage(code: string | null | undefined): string | null {
  if (!code) return null;
  // The code comes from the address: only own keys are messages.
  return Object.hasOwn(SSO_ERRORS, code) ? SSO_ERRORS[code] : 'Single sign-on failed. Try again.';
}
