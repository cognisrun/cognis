import { fireEvent, render, screen, within } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HERO_INTERVAL_MS, listingAction } from '$lib/store';
import { storeFixtures } from '$lib/store.fixtures';
import { packagesSource } from '$lib/packages.fixtures';
import StoreHero from './StoreHero.svelte';

const { showcase } = storeFixtures(packagesSource());
const actionOf = (listing: Parameters<typeof listingAction>[0]) => listingAction(listing, { configurations: [] });
const slides = () => showcase().slice(0, 2);

function reducedMotion(reduce: boolean): void {
  window.matchMedia = ((query: string) => ({
    matches: reduce && query.includes('prefers-reduced-motion'), media: query, onchange: null,
    addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {}, dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
}

const shown = () => screen.getByTestId('store-hero').getAttribute('data-package');

describe('store hero', () => {
  beforeEach(() => { vi.useFakeTimers(); reducedMotion(false); });
  afterEach(() => { vi.useRealTimers(); });

  it('shows the first slide with its banner, name, tagline, Get and See details', () => {
    render(StoreHero, { slides: slides(), actionOf });
    const hero = screen.getByTestId('store-hero');
    expect(hero).toHaveTextContent('New on Cognis Store');
    expect(within(hero).getByRole('heading', { name: 'Car service book' })).toBeInTheDocument();
    expect(hero).toHaveTextContent('Services, inspections and costs for every car you own.');
    expect(within(hero).getByTestId('store-hero-action')).toHaveTextContent('Get');
    expect(within(hero).getByTestId('store-hero-action')).toHaveAttribute('href', '/store/acme.car-service-book');
    expect(within(hero).getByTestId('store-hero-details')).toHaveAttribute('href', '/store/acme.car-service-book');
    expect(hero.querySelector('img')).toHaveAttribute('src', '/api/v1/store/media/store/acme.car-service-book/1.0.0/banner.webp');
  });

  it('only leads to the product page: an app the person already set up gets no Open', () => {
    const open = () => ({ kind: 'open' as const, label: 'Open', href: '/apps/pcfg_car' });
    render(StoreHero, { slides: slides(), actionOf: open });
    expect(screen.queryByTestId('store-hero-action')).not.toBeInTheDocument();
    expect(screen.getByTestId('store-hero-details')).toHaveAttribute('href', '/store/acme.car-service-book');
  });

  it('stops for good when someone asks for less motion while the store is open', async () => {
    let listener: (() => void) | null = null;
    let reduce = false;
    window.matchMedia = ((query: string) => ({
      get matches() { return reduce && query.includes('prefers-reduced-motion'); }, media: query, onchange: null,
      addEventListener(_: string, callback: () => void) { listener = callback; }, removeEventListener() {},
      addListener() {}, removeListener() {}, dispatchEvent: () => false,
    })) as unknown as typeof window.matchMedia;
    render(StoreHero, { slides: slides(), actionOf });
    expect(screen.getByRole('button', { name: 'Pause the slides' })).toBeInTheDocument();
    reduce = true;
    (listener as unknown as () => void)();
    await vi.advanceTimersByTimeAsync(HERO_INTERVAL_MS * 3);
    expect(shown()).toBe('acme.car-service-book');
    expect(screen.getByRole('button', { name: 'Play the slides' })).toBeInTheDocument();
  });

  it('advances on its own and wraps around', async () => {
    render(StoreHero, { slides: slides(), actionOf });
    expect(shown()).toBe('acme.car-service-book');
    await vi.advanceTimersByTimeAsync(HERO_INTERVAL_MS);
    expect(shown()).toBe('acme.coffee-brewer');
    await vi.advanceTimersByTimeAsync(HERO_INTERVAL_MS);
    expect(shown()).toBe('acme.car-service-book');
  });

  it('stays on a slide while pointed at or focused, and moves on again afterwards', async () => {
    render(StoreHero, { slides: slides(), actionOf });
    const carousel = screen.getByTestId('store-hero-carousel');
    await fireEvent.mouseEnter(carousel);
    await vi.advanceTimersByTimeAsync(HERO_INTERVAL_MS * 3);
    expect(shown()).toBe('acme.car-service-book');
    await fireEvent.mouseLeave(carousel);
    screen.getByTestId('store-hero-details').focus();
    await vi.advanceTimersByTimeAsync(HERO_INTERVAL_MS * 3);
    expect(shown()).toBe('acme.car-service-book');
    screen.getByTestId('store-hero-details').blur();
    await vi.advanceTimersByTimeAsync(HERO_INTERVAL_MS);
    expect(shown()).toBe('acme.coffee-brewer');
  });

  it('does not move by itself for someone who asked for less motion', async () => {
    reducedMotion(true);
    render(StoreHero, { slides: slides(), actionOf });
    await vi.advanceTimersByTimeAsync(HERO_INTERVAL_MS * 3);
    expect(shown()).toBe('acme.car-service-book');
    expect(screen.getByRole('button', { name: 'Play the slides' })).toBeInTheDocument();
  });

  it('switches slides with the app chips and the arrow keys, and Pause stops it', async () => {
    render(StoreHero, { slides: slides(), actionOf });
    const tabs = screen.getAllByRole('tab');
    expect(tabs.map((tab) => tab.textContent?.trim())).toEqual(['Car service book', 'Coffee brewer']);
    expect(tabs[0]).toHaveAttribute('aria-selected', 'true');
    await fireEvent.click(tabs[1]);
    expect(shown()).toBe('acme.coffee-brewer');
    await fireEvent.keyDown(tabs[1], { key: 'ArrowRight' });
    expect(shown()).toBe('acme.car-service-book');
    expect(document.activeElement).toBe(tabs[0]);
    await fireEvent.keyDown(tabs[0], { key: 'End' });
    expect(shown()).toBe('acme.coffee-brewer');
    tabs[1].blur();
    await fireEvent.click(screen.getByRole('button', { name: 'Pause the slides' }));
    screen.getByRole('button', { name: 'Play the slides' }).blur();
    await vi.advanceTimersByTimeAsync(HERO_INTERVAL_MS * 2);
    expect(shown()).toBe('acme.coffee-brewer');
  });

  it('shows the icon on a neutral colour when a listing has no banner, and no chips for one slide', () => {
    render(StoreHero, { slides: [showcase()[2]], actionOf });
    const hero = screen.getByTestId('store-hero');
    expect(hero.querySelector('img[src$="banner.webp"]')).toBeNull();
    expect(hero).toHaveStyle({ '--art-bg': 'rgb(58 70 84)' });
    expect(hero).toHaveAttribute('data-ink', 'light');
    expect(screen.queryByRole('tab')).not.toBeInTheDocument();
  });
});
