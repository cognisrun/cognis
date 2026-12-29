import { afterEach, describe, expect, it } from 'vitest';
import { claimStatusBar, setStatusBarDefault } from './status-bar';

const meta = () => document.querySelector<HTMLMetaElement>('meta[name="theme-color"]')?.content;
const strip = () => document.querySelector<HTMLElement>('[data-status-bar-colour]');

afterEach(() => {
  document.head.innerHTML = '';
  document.body.innerHTML = '';
});

describe('status bar colour', () => {
  it('shows the theme colour, a page claim while it is held, and the theme colour again after the release', () => {
    setStatusBarDefault('rgb(233, 238, 244)');
    expect(meta()).toBe('rgb(233, 238, 244)');

    const app = claimStatusBar();
    app.set('rgb(90, 10, 60)');
    expect(meta()).toBe('rgb(90, 10, 60)');
    expect(strip()?.style.backgroundColor).toBe('rgb(90, 10, 60)');

    app.release();
    expect(meta()).toBe('rgb(233, 238, 244)');
    expect(strip()?.style.backgroundColor, 'the strip stays, so iOS samples the theme colour again').toBe('rgb(233, 238, 244)');
  });

  it('follows a theme change made while a page holds its colour once that page goes', () => {
    setStatusBarDefault('rgb(233, 238, 244)');
    const app = claimStatusBar();
    app.set('rgb(90, 10, 60)');
    setStatusBarDefault('rgb(24, 25, 26)');
    expect(meta()).toBe('rgb(90, 10, 60)');
    app.release();
    expect(meta()).toBe('rgb(24, 25, 26)');
  });

  it('puts the colour back on the screen when the installed app returns from the background', () => {
    setStatusBarDefault('rgb(233, 238, 244)');
    strip()?.remove();
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content', 'rgb(1, 2, 3)');
    window.dispatchEvent(new Event('pageshow'));
    expect(meta()).toBe('rgb(233, 238, 244)');
    expect(strip()?.style.backgroundColor).toBe('rgb(233, 238, 244)');
  });
});
