import { describe, expect, it } from 'vitest';
import { parseWhen } from './parse-when';
import { resolveSnooze } from './snooze';
import { shortWhen } from './clock';

// Wednesday 16 December 2026, 14:37 in Prague (UTC+1).
const NOW = Date.parse('2026-12-16T13:37:00Z');
const ZONE = 'Europe/Prague';
const at = (text: string, now = NOW) => {
  const parsed = parseWhen(text, { now, zone: ZONE, morning: 9 * 60, evening: 19 * 60 });
  return { title: parsed.title, at: parsed.at === null ? null : new Date(parsed.at).toISOString(), timeGiven: parsed.timeGiven };
};

describe('parseWhen', () => {
  it.each([
    ['Zavolat instalatérovi zítra v 9', 'Zavolat instalatérovi', '2026-12-17T08:00:00.000Z', true],
    ['Koupit dárek v pátek', 'Koupit dárek', '2026-12-18T08:00:00.000Z', false],
    ['Zavolat mámě za hodinu', 'Zavolat mámě', '2026-12-16T14:37:00.000Z', true],
    ['Napsat Petře za 20 minut', 'Napsat Petře', '2026-12-16T13:57:00.000Z', true],
    ['Servis auta 18. 12. ve 14:30', 'Servis auta', '2026-12-18T13:30:00.000Z', true],
    ['Faktura 5.1.', 'Faktura', '2027-01-05T08:00:00.000Z', false],
    ['Revize příští týden', 'Revize', '2026-12-21T08:00:00.000Z', false],
    ['Vynést koš dnes večer', 'Vynést koš', '2026-12-16T18:00:00.000Z', true],
    ['Zalít kytky ráno', 'Zalít kytky', '2026-12-17T08:00:00.000Z', true],
    ['Pozítří odpoledne zubař', 'zubař', '2026-12-18T14:00:00.000Z', true],
    ['Porada v 9.30', 'Porada', '2026-12-17T08:30:00.000Z', true],
    ['Porada v 16', 'Porada', '2026-12-16T15:00:00.000Z', true],
    ['Zálohy ve středu', 'Zálohy', '2026-12-23T08:00:00.000Z', false],
    ['Za 3 dny v 10 objednat', 'objednat', '2026-12-19T09:00:00.000Z', true],
    ['Call Sam tomorrow at 9pm', 'Call Sam', '2026-12-17T20:00:00.000Z', true],
    ['Review on Monday', 'Review', '2026-12-21T08:00:00.000Z', false],
    ['Ship it in 2 hours', 'Ship it', '2026-12-16T15:37:00.000Z', true],
    ['Pay rent 12/31 at 10:15', 'Pay rent', '2026-12-31T09:15:00.000Z', true],
    ['Lunch at noon', 'Lunch', '2026-12-17T11:00:00.000Z', true],
    ['Buy milk', 'Buy milk', null, false],
    ['Projekt v 2027', 'Projekt v 2027', null, false],
    ['Schůzka 31. 2.', 'Schůzka 31. 2.', null, false],
  ])('%s', (text, title, iso, timeGiven) => {
    expect(at(text)).toEqual({ title, at: iso, timeGiven });
  });

  it('keeps a second date in the title', () => {
    expect(at('zítra přesunout schůzku z pátku na pondělí').title).toBe('přesunout schůzku z pátku na pondělí');
  });

  it('crosses a daylight saving change on the wall clock', () => {
    // Saturday 27 March 2027 in Prague; Monday 29 March is already summer time.
    const now = Date.parse('2027-03-27T10:00:00Z');
    expect(at('Report v pondělí v 9', now).at).toBe('2027-03-29T07:00:00.000Z');
  });
});

describe('resolveSnooze', () => {
  const clocks = { morning: 8 * 60 + 30, evening: 19 * 60 };
  const iso = (preset: 'hour' | 'evening' | 'morning' | 'next_week', now = NOW) => new Date(resolveSnooze(preset, now, ZONE, clocks).at).toISOString();

  it('resolves every preset in the document zone', () => {
    expect(iso('hour')).toBe('2026-12-16T14:40:00.000Z');
    expect(iso('evening')).toBe('2026-12-16T18:00:00.000Z');
    expect(iso('morning')).toBe('2026-12-17T07:30:00.000Z');
    expect(iso('next_week')).toBe('2026-12-21T07:30:00.000Z');
  });

  it('moves a passed evening and an early morning to the right day', () => {
    const late = Date.parse('2026-12-16T21:00:00Z');
    expect(iso('evening', late)).toBe('2026-12-17T18:00:00.000Z');
    const dawn = Date.parse('2026-12-17T04:00:00Z');
    expect(resolveSnooze('morning', dawn, ZONE, clocks)).toMatchObject({ at: Date.parse('2026-12-17T07:30:00Z'), tomorrow: false });
    // On a Monday, next week is the Monday after.
    expect(iso('next_week', Date.parse('2026-12-21T09:00:00Z'))).toBe('2026-12-28T07:30:00.000Z');
  });

  it('reads the resolved times the way the menu shows them', () => {
    expect(shortWhen(resolveSnooze('hour', NOW, ZONE, clocks).at, NOW, ZONE, 'cs')).toBe('15:40');
    expect(shortWhen(resolveSnooze('morning', NOW, ZONE, clocks).at, NOW, ZONE, 'cs')).toBe('čt 8:30');
    expect(shortWhen(resolveSnooze('next_week', NOW, ZONE, clocks).at, NOW, ZONE, 'en')).toBe('Mon 8:30');
  });
});
