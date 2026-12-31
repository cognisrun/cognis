const POLICY = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'; form-action 'none'";

/**
 * A page of another instance for a frame with an empty `sandbox`. The policy comes first, so it holds
 * for everything after it. WebKit opens connections for `<link rel="preconnect">` whatever the policy
 * says, so there are no links in the page: `<link` is the only way to write one without scripts.
 */
export function foreignHtml(html: string): string {
  return `<!doctype html><meta http-equiv="Content-Security-Policy" content="${POLICY}"><meta name="referrer" content="no-referrer">${html.replace(/<(?=link)/gi, '<x-')}`;
}
