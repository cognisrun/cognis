import { describe, expect, it } from 'vitest';
import { externalLinkLabel, isExternalUrl } from './external-link';

const ORIGIN = 'https://cognis.example.org';

describe('isExternalUrl', () => {
  it('treats the Cognis origin as internal, absolute or relative', () => {
    expect(isExternalUrl('https://cognis.example.org/d/dlv_0123', ORIGIN)).toBe(false);
    expect(isExternalUrl('/chat/abc', ORIGIN)).toBe(false);
    expect(isExternalUrl('#section', ORIGIN)).toBe(false);
    expect(isExternalUrl('?tab=news', ORIGIN)).toBe(false);
  });

  it('treats another origin as external, including another port, scheme or subdomain', () => {
    expect(isExternalUrl('https://www.bbc.co.uk/news/1', ORIGIN)).toBe(true);
    expect(isExternalUrl('http://cognis.example.org/', ORIGIN)).toBe(true);
    expect(isExternalUrl('https://cognis.example.org:8443/', ORIGIN)).toBe(true);
    expect(isExternalUrl('https://docs.cognis.example.org/', ORIGIN)).toBe(true);
  });

  it('treats mailto and tel as external', () => {
    expect(isExternalUrl('mailto:alice@example.com', ORIGIN)).toBe(true);
    expect(isExternalUrl('tel:+420123456789', ORIGIN)).toBe(true);
  });

  it('ignores empty and unusable values', () => {
    expect(isExternalUrl('', ORIGIN)).toBe(false);
    expect(isExternalUrl(undefined, ORIGIN)).toBe(false);
    expect(isExternalUrl('http://', ORIGIN)).toBe(false);
  });

  it('localises the label', () => {
    expect(externalLinkLabel('cs-CZ')).toBe('(otevře externí web)');
    expect(externalLinkLabel('en')).toBe('(opens external site)');
    expect(externalLinkLabel(true)).toBe('(otevře externí web)');
  });
});
