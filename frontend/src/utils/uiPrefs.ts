// UI preferences kept on the server (GET/PUT /settings/preferences). The store loads from a localStorage
// cache at import so the first paint needs no request, and writes optimistically (see useSyncUiPrefs).

import { useCallback, useSyncExternalStore } from 'react';
import { ApiError } from '../api/client';
import { putUiPreferences } from '../api/preferences';
import { IS_DEMO } from '../demo/flag';

export interface UiPrefs {
  theme: 'light' | 'dark' | 'system';
  themeId: string;
  playbackRate: number;
  transcriptView: 'paragraphs' | 'lines';
  transcriptContext: 0 | 1 | 3;
  adInboxPlayWhileDragging: boolean;
  adEditorReviewMode: 'processed' | 'original';
  dashboardViewMode: 'grid' | 'list';
  dashboardView: 'podcasts' | 'episodes';
  dashboardEpisodesPerPodcast: number;
  dashboardSortBy: 'recent' | 'title';
  updateBannerDismissedVersion: string;
  whatsNewSeenVersion: string;
  patternServerHoldDismissed: string;
}

export type UiPrefKey = keyof UiPrefs;

const oneOf = (...allowed: unknown[]) => (v: unknown) => allowed.includes(v);
const text = (max: number, min = 0) => (v: unknown) => typeof v === 'string' && v.length >= min && v.length <= max;

export const PLAYBACK_RATES = [0.8, 1, 1.25, 1.5, 1.75, 2] as const;

// Default, validity check and the pre-server localStorage key for each preference.
const SPEC: { [K in UiPrefKey]: { fallback: UiPrefs[K]; valid: (v: unknown) => boolean; legacy: string } } = {
  theme: { fallback: 'system', valid: oneOf('light', 'dark', 'system'), legacy: 'theme' },
  themeId: { fallback: 'ayu', valid: text(40, 1), legacy: 'themeId' },
  playbackRate: { fallback: 1, valid: oneOf(...PLAYBACK_RATES), legacy: 'minuspod.playbackRate' },
  transcriptView: { fallback: 'paragraphs', valid: oneOf('paragraphs', 'lines'), legacy: 'minuspod.transcript.view' },
  transcriptContext: { fallback: 0, valid: oneOf(0, 1, 3), legacy: 'minuspod.transcript.context' },
  adInboxPlayWhileDragging: {
    fallback: false, valid: (v) => typeof v === 'boolean', legacy: 'minuspod.adInbox.playWhileDragging',
  },
  adEditorReviewMode: { fallback: 'processed', valid: oneOf('processed', 'original'), legacy: 'ad-editor-review-mode' },
  dashboardViewMode: { fallback: 'grid', valid: oneOf('grid', 'list'), legacy: 'dashboardViewMode' },
  dashboardView: { fallback: 'podcasts', valid: oneOf('podcasts', 'episodes'), legacy: 'dashboardView' },
  dashboardEpisodesPerPodcast: {
    fallback: 3, valid: (v) => typeof v === 'number' && Number.isInteger(v) && v >= 1 && v <= 10,
    legacy: 'dashboardEpisodesPerPodcast',
  },
  dashboardSortBy: { fallback: 'recent', valid: oneOf('recent', 'title'), legacy: 'dashboardSortBy' },
  updateBannerDismissedVersion: { fallback: '', valid: text(40), legacy: 'update-banner-dismissed' },
  whatsNewSeenVersion: { fallback: '', valid: text(40), legacy: 'whatsNewSeenVersion' },
  patternServerHoldDismissed: { fallback: '', valid: text(64), legacy: 'patternServerHoldDismissed' },
};

const KEYS = Object.keys(SPEC) as UiPrefKey[];

export const DEFAULT_UI_PREFS = Object.fromEntries(KEYS.map((k) => [k, SPEC[k].fallback])) as unknown as UiPrefs;

const CACHE_KEY = 'minuspod.prefs';

// Coerces anything (a server payload, a cached blob) to valid prefs; invalid or missing values take the default.
export function normalizeUiPrefs(raw: unknown): UiPrefs {
  const r = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
  const out: Record<string, unknown> = {};
  for (const k of KEYS) out[k] = SPEC[k].valid(r[k]) ? r[k] : SPEC[k].fallback;
  return out as unknown as UiPrefs;
}

function readJson(key: string): unknown {
  try {
    const stored = localStorage.getItem(key);
    return stored === null ? undefined : JSON.parse(stored);
  } catch {
    return undefined;
  }
}

// Valid values from the per-preference keys older versions wrote; absent or invalid keys are left out.
export function readLegacyUiPrefs(): Partial<UiPrefs> {
  const out: Record<string, unknown> = {};
  for (const k of KEYS) {
    let raw: string | null = null;
    try { raw = localStorage.getItem(SPEC[k].legacy); } catch { /* storage unavailable */ }
    if (raw === null) continue;
    let parsed: unknown = raw;
    try { parsed = JSON.parse(raw); } catch { /* raw string */ }
    const found = [parsed, raw, raw === '1' ? true : raw === '0' ? false : undefined].find(SPEC[k].valid);
    if (found !== undefined) out[k] = found;
  }
  return out as Partial<UiPrefs>;
}

export function clearLegacyUiPrefs(): void {
  try {
    for (const k of KEYS) localStorage.removeItem(SPEC[k].legacy);
  } catch { /* storage unavailable */ }
}

export function hasCachedUiPrefs(): boolean {
  try {
    return localStorage.getItem(CACHE_KEY) !== null;
  } catch {
    return false;
  }
}

// The cache when there is one; until the first sync has run, the legacy keys stand in for it.
function load(): UiPrefs {
  const cached = readJson(CACHE_KEY);
  return normalizeUiPrefs(cached !== undefined ? cached : readLegacyUiPrefs());
}

let current: UiPrefs = load();
// Last values the server is known to hold; a refused write falls back to these.
let confirmed: UiPrefs = current;
let pending: Partial<UiPrefs> = {};
let inFlight: Partial<UiPrefs> = {};
let draining: Promise<boolean> | null = null;
const listeners = new Set<() => void>();

export function getUiPrefs(): UiPrefs {
  return current;
}

function emit(): void {
  listeners.forEach((l) => l());
}

function persist(): void {
  try {
    localStorage.setItem(CACHE_KEY, JSON.stringify(current));
  } catch {
    // Storage may be unavailable; the in-memory value still applies.
  }
}

function setCurrent(next: Partial<UiPrefs>): void {
  current = { ...current, ...next };
  persist();
  emit();
}

// One PUT in flight at a time; changes made meanwhile go out together in the next one. Resolves false when any failed.
function drain(): Promise<boolean> {
  if (draining) return draining;
  draining = (async () => {
    let ok = true;
    while (Object.keys(pending).length > 0) {
      const batch = pending;
      pending = {};
      inFlight = batch;
      try {
        await putUiPreferences(batch);
        confirmed = { ...confirmed, ...batch };
      } catch (err) {
        ok = false;
        // Only a refusal rolls back; a missing route, no session or no network leaves the choice applied locally.
        if (err instanceof ApiError && err.status === 400) {
          const back: Record<string, unknown> = {};
          for (const k of Object.keys(batch) as UiPrefKey[]) {
            if (!(k in pending) && current[k] === batch[k]) back[k] = confirmed[k];
          }
          setCurrent(back as Partial<UiPrefs>);
        }
      }
      inFlight = {};
    }
    draining = null;
    return ok;
  })();
  return draining;
}

export function setUiPref<K extends UiPrefKey>(key: K, value: UiPrefs[K]): void {
  if (!SPEC[key].valid(value) || current[key] === value) return;
  setCurrent({ [key]: value } as Partial<UiPrefs>);
  if (IS_DEMO) return;
  pending = { ...pending, [key]: value };
  void drain();
}

// Sends values to the server through the same queue; true when every write succeeded.
export function uploadUiPrefs(changes: Partial<UiPrefs>): Promise<boolean> {
  pending = { ...pending, ...changes };
  return drain();
}

// Takes the values the server holds. Keys with a write queued or in flight keep their local value.
export function applyServerUiPrefs(server: UiPrefs): void {
  confirmed = server;
  const next: Record<string, unknown> = {};
  for (const k of KEYS) if (!(k in pending) && !(k in inFlight)) next[k] = server[k];
  // An unchanged store still writes the cache once, so a first sync leaves one behind.
  if (KEYS.every((k) => !(k in next) || next[k] === current[k]) && hasCachedUiPrefs()) return;
  setCurrent(next as Partial<UiPrefs>);
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export function useUiPref<K extends UiPrefKey>(key: K): [UiPrefs[K], (value: UiPrefs[K]) => void] {
  const value = useSyncExternalStore(subscribe, () => current[key], () => current[key]);
  const set = useCallback((next: UiPrefs[K]) => setUiPref(key, next), [key]);
  return [value, set];
}

// For tests: drop queued writes and reload the store from storage.
export function reloadUiPrefsFromStorage(): void {
  pending = {};
  inFlight = {};
  current = load();
  confirmed = current;
  emit();
}
