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
const UNSYNCED_KEY = 'minuspod.prefs.unsynced';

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
    return localStorage.getItem(CACHE_KEY) !== null && localStorage.getItem(UNSYNCED_KEY) === null;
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
let serverSynced = hasCachedUiPrefs();
let prefsHydrated = IS_DEMO || serverSynced;
let localVersion = 0;
const keyWriteVersion: Partial<Record<UiPrefKey, number>> = {};
let pending: Partial<UiPrefs> = {};
let inFlight: Partial<UiPrefs> = {};
let draining: Promise<boolean> | null = null;
const listeners = new Set<() => void>();
type PutSuccessListener = (confirmedPrefs: UiPrefs, batch: Partial<UiPrefs>) => void;
const putSuccessListeners = new Set<PutSuccessListener>();

export function getUiPrefs(): UiPrefs {
  return current;
}

export function getUiPrefsWriteVersion(key?: UiPrefKey): number {
  return key ? (keyWriteVersion[key] ?? 0) : localVersion;
}

export function isUiPrefsHydrated(): boolean {
  return prefsHydrated;
}

export function markUiPrefsHydrated(): void {
  if (prefsHydrated) return;
  prefsHydrated = true;
  emit();
}

export function onUiPrefsPutSuccess(listener: PutSuccessListener): () => void {
  putSuccessListeners.add(listener);
  return () => { putSuccessListeners.delete(listener); };
}

function emit(): void {
  listeners.forEach((l) => l());
}

function persist(): void {
  try {
    localStorage.setItem(CACHE_KEY, JSON.stringify(current));
    if (serverSynced || IS_DEMO) {
      localStorage.removeItem(UNSYNCED_KEY);
    } else {
      localStorage.setItem(UNSYNCED_KEY, '1');
    }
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
        putSuccessListeners.forEach((l) => l(confirmed, batch));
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
  localVersion += 1;
  keyWriteVersion[key] = localVersion;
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

// Applies server prefs while preserving keys written locally after the fetch started.
export function applyServerUiPrefs(server: UiPrefs, fetchedAtVersion?: number): void {
  const nextConfirmed: Record<string, unknown> = { ...confirmed };
  const next: Record<string, unknown> = {};
  for (const k of KEYS) {
    const writtenAt = keyWriteVersion[k] ?? 0;
    const writtenSinceFetch = fetchedAtVersion !== undefined && writtenAt > fetchedAtVersion;
    if (!writtenSinceFetch) nextConfirmed[k] = server[k];
    if (!(k in pending) && !(k in inFlight) && !writtenSinceFetch) next[k] = server[k];
  }
  confirmed = nextConfirmed as unknown as UiPrefs;
  const wasSynced = serverSynced;
  const wasHydrated = prefsHydrated;
  serverSynced = true;
  prefsHydrated = true;
  // An unchanged store still writes the cache once, so a first sync leaves one behind.
  if (KEYS.every((k) => !(k in next) || next[k] === current[k]) && wasSynced && hasCachedUiPrefs()) {
    if (!wasHydrated) emit();
    return;
  }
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

export function useUiPrefsHydrated(): boolean {
  return useSyncExternalStore(subscribe, () => prefsHydrated, () => prefsHydrated);
}

// For tests: drop queued writes and reload the store from storage.
export function reloadUiPrefsFromStorage(): void {
  pending = {};
  inFlight = {};
  localVersion = 0;
  for (const k of KEYS) delete keyWriteVersion[k];
  serverSynced = hasCachedUiPrefs();
  prefsHydrated = IS_DEMO || serverSynced;
  current = load();
  confirmed = current;
  emit();
}
