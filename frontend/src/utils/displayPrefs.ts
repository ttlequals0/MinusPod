// Display preferences for dates, times and the first day of the week. They are global settings kept in the
// DB; this module-level store caches the last known values in localStorage so the first render after a
// reload already uses them, and is overwritten when the settings query resolves (see useSyncDisplayPrefs).

import { useSyncExternalStore } from 'react';

export const DATE_FORMATS = ['auto', 'mdy', 'dmy', 'iso'] as const;
export const TIME_FORMATS = ['auto', '12h', '24h'] as const;
export const WEEK_STARTS = ['auto', 'sunday', 'monday', 'saturday', 'friday'] as const;

export type DateFormatPref = (typeof DATE_FORMATS)[number];
export type TimeFormatPref = (typeof TIME_FORMATS)[number];
export type WeekStartPref = (typeof WEEK_STARTS)[number];

export interface DisplayPrefs {
  dateFormat: DateFormatPref;
  timeFormat: TimeFormatPref;
  weekStart: WeekStartPref;
}

export const DEFAULT_DISPLAY_PREFS: DisplayPrefs = { dateFormat: 'auto', timeFormat: 'auto', weekStart: 'auto' };

const STORAGE_KEY = 'minuspod.displayPrefs';

function pick<T extends string>(allowed: readonly T[], value: unknown, fallback: T): T {
  return typeof value === 'string' && (allowed as readonly string[]).includes(value) ? (value as T) : fallback;
}

// Coerces anything (a settings payload, a stored blob) to valid prefs; unknown values fall back to auto.
export function normalizeDisplayPrefs(raw: unknown): DisplayPrefs {
  const r = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
  return {
    dateFormat: pick(DATE_FORMATS, r.dateFormat, 'auto'),
    timeFormat: pick(TIME_FORMATS, r.timeFormat, 'auto'),
    weekStart: pick(WEEK_STARTS, r.weekStart, 'auto'),
  };
}

function load(): DisplayPrefs {
  try {
    const stored = localStorage.getItem(STORAGE_KEY);
    return stored ? normalizeDisplayPrefs(JSON.parse(stored)) : DEFAULT_DISPLAY_PREFS;
  } catch {
    return DEFAULT_DISPLAY_PREFS;
  }
}

let current: DisplayPrefs = load();
const listeners = new Set<() => void>();

export function getDisplayPrefs(): DisplayPrefs {
  return current;
}

function persist(prefs: DisplayPrefs): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(prefs));
  } catch {
    // Storage may be unavailable (private mode, quota); the in-memory value still applies.
  }
}

function samePrefs(a: DisplayPrefs, b: DisplayPrefs): boolean {
  return a.dateFormat === b.dateFormat && a.timeFormat === b.timeFormat && a.weekStart === b.weekStart;
}

function emit(): void {
  listeners.forEach((l) => l());
}

// True when this browser already holds a cached copy of the prefs (written by an earlier visit or save).
export function hasCachedDisplayPrefs(): boolean {
  try {
    return localStorage.getItem(STORAGE_KEY) !== null;
  } catch {
    return false;
  }
}

// A local change, such as the Settings selects: updates the store and the cache.
export function setDisplayPrefs(next: Partial<DisplayPrefs>): void {
  const merged = normalizeDisplayPrefs({ ...current, ...next });
  if (samePrefs(merged, current)) return;
  current = merged;
  persist(merged);
  emit();
}

// Server-originated sync state. `epoch` goes up when a sync changes prefs that pages may already have
// rendered with (a cached copy was in use), so the layout can remount them once. `synced` flips on the
// first sync of this session.
interface SyncState { synced: boolean; epoch: number }
let syncState: SyncState = { synced: false, epoch: 0 };

export function getDisplayPrefsSync(): SyncState {
  return syncState;
}

// Applies the prefs the server holds. Always writes the cache, so a browser whose prefs are all automatic
// is still recognised as cached on the next visit.
export function applyServerDisplayPrefs(next: DisplayPrefs): void {
  const hadCache = hasCachedDisplayPrefs();
  const changed = !samePrefs(next, current);
  current = next;
  persist(next);
  syncState = { synced: true, epoch: changed && hadCache ? syncState.epoch + 1 : syncState.epoch };
  emit();
}

// For tests: forget that a sync happened in this session.
export function resetDisplayPrefsSync(): void {
  syncState = { synced: false, epoch: 0 };
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

// Re-renders the calling component when a preference changes; read the values through the format helpers.
export function useDisplayPrefs(): DisplayPrefs {
  return useSyncExternalStore(subscribe, getDisplayPrefs, getDisplayPrefs);
}

// The sync state, for the layout that gates and re-keys the routes.
export function useDisplayPrefsSync(): SyncState {
  return useSyncExternalStore(subscribe, getDisplayPrefsSync, getDisplayPrefsSync);
}

// Day of week, 0 = Sunday .. 6 = Saturday.
const EXPLICIT_WEEK_START: Record<Exclude<WeekStartPref, 'auto'>, number> = {
  sunday: 0, monday: 1, saturday: 6, friday: 5,
};

interface WeekInfoLike { firstDay?: number }
type LocaleWithWeekInfo = Intl.Locale & { getWeekInfo?: () => WeekInfoLike; weekInfo?: WeekInfoLike };

// First day of the week as 0-6 (0 = Sunday). 'auto' asks the browser locale (firstDay is 1-7 with 7 = Sunday)
// and falls back to Sunday where the data is unavailable (e.g. Firefox) or anything throws.
export function resolveWeekStart(pref: WeekStartPref = getDisplayPrefs().weekStart): number {
  if (pref !== 'auto') return EXPLICIT_WEEK_START[pref] ?? 0;
  try {
    const tag = (typeof navigator !== 'undefined' && (navigator.languages?.[0] ?? navigator.language)) || undefined;
    if (!tag) return 0;
    const locale = new Intl.Locale(tag) as LocaleWithWeekInfo;
    const info = typeof locale.getWeekInfo === 'function' ? locale.getWeekInfo() : locale.weekInfo;
    const first = info?.firstDay;
    if (typeof first !== 'number' || !Number.isInteger(first) || first < 1 || first > 7) return 0;
    return first % 7;
  } catch {
    return 0;
  }
}

// Rotates 7 per-weekday entries (dayIndex 0 = Sunday) so the week starts on `start`.
export function rotateWeek<T extends { dayIndex: number }>(days: readonly T[], start: number): T[] {
  return [...days].sort((a, b) => ((a.dayIndex - start + 7) % 7) - ((b.dayIndex - start + 7) % 7));
}
