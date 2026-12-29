import { afterEach, describe, expect, it } from 'vitest';
import { adoptReaderChrome } from './reader-chrome';
import { setStatusBarDefault } from '$lib/theme/status-bar';

const themeColor = () => document.querySelector<HTMLMetaElement>('meta[name="theme-color"]');

function reader(): HTMLElement {
  const surface = document.createElement('div');
  surface.setAttribute('data-app-band', '');
  surface.innerHTML = '<div class="rich-app-band"></div><div data-app-toolbar><div class="document-toolbar"></div></div>';
  document.body.append(surface);
  return surface;
}

afterEach(() => {
  document.head.innerHTML = '';
  document.body.innerHTML = '';
  document.documentElement.removeAttribute('style');
});

describe('adoptReaderChrome', () => {
  it('gives the app its own theme colour back when the last reader closes', () => {
    document.head.innerHTML = '<meta name="theme-color" content="#E9EEF4"><style>:root{--app-chrome-bg:#e9eef4}</style>';
    setStatusBarDefault('#e9eef4');
    const meta = themeColor()!;
    const first = adoptReaderChrome(reader());
    const second = adoptReaderChrome(reader());
    second();
    expect(themeColor()).toBe(meta);
    first();
    expect(themeColor()?.getAttribute('content')).toBe('#e9eef4');
    expect(document.querySelector<HTMLElement>('[data-status-bar-colour]'), 'the strip stays for the theme colour').not.toBeNull();
    expect(document.documentElement.style.getPropertyValue('--app-chrome-bg')).toBe('');
    expect(document.documentElement.style.getPropertyValue('--app-top-chrome-bg'), 'the title bar takes the app colour').toBe('');
  });

  it('gives the title bar a top colour only for an app band', () => {
    const top = () => document.documentElement.style.getPropertyValue('--app-top-chrome-bg');
    const band = adoptReaderChrome(reader());
    expect(top()).not.toBe('');
    const plain = document.createElement('div');
    document.body.append(plain);
    const release = adoptReaderChrome(plain);
    expect(top()).toBe('');
    release();
    expect(top()).not.toBe('');
    band();
    expect(top()).toBe('');
  });

});
