import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  getDisplayPrefs, normalizeDisplayPrefs, resolveWeekStart, rotateWeek, setDisplayPrefs,
} from './displayPrefs';

function stubLocale(locale: object | (new (tag: string) => unknown), language = 'en-GB') {
  vi.stubGlobal('Intl', { ...Intl, Locale: locale });
  vi.stubGlobal('navigator', { languages: [language], language });
}

afterEach(() => {
  vi.unstubAllGlobals();
  setDisplayPrefs({ dateFormat: 'auto', timeFormat: 'auto', weekStart: 'auto' });
});

describe('resolveWeekStart', () => {
  it.each([
    ['sunday', 0], ['monday', 1], ['saturday', 6], ['friday', 5],
  ] as const)('maps %s directly', (pref, expected) => {
    expect(resolveWeekStart(pref)).toBe(expected);
  });

  it('reads getWeekInfo() for auto, mapping 7 to Sunday', () => {
    class L { constructor(public tag: string) {} getWeekInfo() { return { firstDay: this.tag === 'en-US' ? 7 : 1 }; } }
    stubLocale(L, 'en-US');
    expect(resolveWeekStart('auto')).toBe(0);
    stubLocale(L, 'sv-SE');
    expect(resolveWeekStart('auto')).toBe(1);
  });

  it('falls back to the older weekInfo getter', () => {
    class L { weekInfo = { firstDay: 6 }; }
    stubLocale(L);
    expect(resolveWeekStart('auto')).toBe(6);
  });

  it('uses Sunday when neither is available', () => {
    stubLocale(class {});
    expect(resolveWeekStart('auto')).toBe(0);
  });

  it('uses Sunday when the locale throws or reports nonsense', () => {
    stubLocale(class { constructor() { throw new RangeError('bad tag'); } });
    expect(resolveWeekStart('auto')).toBe(0);
    stubLocale(class { getWeekInfo() { return { firstDay: 12 }; } });
    expect(resolveWeekStart('auto')).toBe(0);
  });

  it('defaults to the stored preference', () => {
    setDisplayPrefs({ weekStart: 'friday' });
    expect(resolveWeekStart()).toBe(5);
  });
});

describe('rotateWeek', () => {
  const week = [0, 1, 2, 3, 4, 5, 6].map((dayIndex) => ({ dayIndex }));
  it('puts the chosen day first and keeps the rest in order', () => {
    expect(rotateWeek(week, 1).map((d) => d.dayIndex)).toEqual([1, 2, 3, 4, 5, 6, 0]);
    expect(rotateWeek(week, 5).map((d) => d.dayIndex)).toEqual([5, 6, 0, 1, 2, 3, 4]);
    expect(rotateWeek(week, 0).map((d) => d.dayIndex)).toEqual([0, 1, 2, 3, 4, 5, 6]);
  });
  it('does not mutate its input', () => {
    rotateWeek(week, 3);
    expect(week[0].dayIndex).toBe(0);
  });
});

describe('display prefs store', () => {
  it('normalizes unknown values to auto', () => {
    expect(normalizeDisplayPrefs({ dateFormat: 'xx', timeFormat: 5, weekStart: 'monday' }))
      .toEqual({ dateFormat: 'auto', timeFormat: 'auto', weekStart: 'monday' });
    expect(normalizeDisplayPrefs(null)).toEqual({ dateFormat: 'auto', timeFormat: 'auto', weekStart: 'auto' });
  });

  it('caches the values in localStorage', () => {
    setDisplayPrefs({ dateFormat: 'iso', timeFormat: '24h' });
    expect(getDisplayPrefs()).toMatchObject({ dateFormat: 'iso', timeFormat: '24h' });
    expect(JSON.parse(localStorage.getItem('minuspod.displayPrefs') ?? '{}')).toMatchObject({ dateFormat: 'iso', timeFormat: '24h' });
  });
});
