import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../api/client';
import {
  DEFAULT_UI_PREFS, applyServerUiPrefs, getUiPrefs, getUiPrefsWriteVersion, hasCachedUiPrefs,
  isUiPrefsHydrated, normalizeUiPrefs, onUiPrefsPutSuccess, readLegacyUiPrefs,
  reloadUiPrefsFromStorage, setUiPref, uploadUiPrefs,
} from './uiPrefs';

const { mockPut } = vi.hoisted(() => ({ mockPut: vi.fn() }));
vi.mock('../api/preferences', () => ({ putUiPreferences: (...a: unknown[]) => mockPut(...a) }));

const CACHE = 'minuspod.prefs';
const flush = () => new Promise((r) => setTimeout(r, 0));

function deferred() {
  let resolve!: (v: unknown) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

beforeEach(() => {
  mockPut.mockReset().mockResolvedValue({ preferences: {} });
  localStorage.clear();
  reloadUiPrefsFromStorage();
});
afterEach(() => { localStorage.clear(); reloadUiPrefsFromStorage(); });

describe('normalizeUiPrefs', () => {
  it('fills defaults and drops invalid values', () => {
    expect(normalizeUiPrefs(undefined)).toEqual(DEFAULT_UI_PREFS);
    const out = normalizeUiPrefs({
      theme: 'dark', playbackRate: 3, transcriptContext: '1', dashboardEpisodesPerPodcast: 11,
      themeId: '', whatsNewSeenVersion: 'x'.repeat(41), adInboxPlayWhileDragging: 'true', dashboardView: 'episodes',
    });
    expect(out).toEqual({ ...DEFAULT_UI_PREFS, theme: 'dark', dashboardView: 'episodes' });
  });
});

describe('loading', () => {
  it('reads the cache', () => {
    localStorage.setItem(CACHE, JSON.stringify({ theme: 'light', playbackRate: 1.5 }));
    reloadUiPrefsFromStorage();
    expect(getUiPrefs()).toEqual({ ...DEFAULT_UI_PREFS, theme: 'light', playbackRate: 1.5 });
    expect(hasCachedUiPrefs()).toBe(true);
  });

  it('falls back to the legacy keys while there is no cache', () => {
    localStorage.setItem('theme', 'dark');
    localStorage.setItem('minuspod.transcript.view', 'lines');
    localStorage.setItem('minuspod.transcript.context', '3');
    localStorage.setItem('minuspod.adInbox.playWhileDragging', '1');
    localStorage.setItem('minuspod.playbackRate', '1.25');
    localStorage.setItem('ad-editor-review-mode', JSON.stringify('original'));
    localStorage.setItem('whatsNewSeenVersion', JSON.stringify('2.1.0'));
    localStorage.setItem('dashboardViewMode', 'list');
    localStorage.setItem('dashboardEpisodesPerPodcast', '99');
    reloadUiPrefsFromStorage();
    expect(getUiPrefs()).toEqual({
      ...DEFAULT_UI_PREFS, theme: 'dark', transcriptView: 'lines', transcriptContext: 3,
      adInboxPlayWhileDragging: true, playbackRate: 1.25, adEditorReviewMode: 'original',
      whatsNewSeenVersion: '2.1.0', dashboardViewMode: 'list',
    });
    expect(hasCachedUiPrefs()).toBe(false);
  });

  it('treats a corrupt cache as defaults', () => {
    localStorage.setItem(CACHE, '{nope');
    reloadUiPrefsFromStorage();
    expect(getUiPrefs()).toEqual(DEFAULT_UI_PREFS);
  });

  it('reads only valid legacy values', () => {
    localStorage.setItem('minuspod.adInbox.playWhileDragging', '0');
    localStorage.setItem('themeId', 'slate');
    localStorage.setItem('dashboardSortBy', 'bogus');
    expect(readLegacyUiPrefs()).toEqual({ adInboxPlayWhileDragging: false, themeId: 'slate' });
  });
});

describe('setUiPref', () => {
  it('updates the store and cache at once, then sends only the changed key', async () => {
    setUiPref('theme', 'dark');
    expect(getUiPrefs().theme).toBe('dark');
    expect(JSON.parse(localStorage.getItem(CACHE)!).theme).toBe('dark');
    await flush();
    expect(mockPut).toHaveBeenCalledTimes(1);
    expect(mockPut).toHaveBeenCalledWith({ theme: 'dark' });
  });

  it('ignores invalid values and no-op changes', async () => {
    setUiPref('playbackRate', 7);
    setUiPref('theme', 'system');
    await flush();
    expect(mockPut).not.toHaveBeenCalled();
    expect(getUiPrefs()).toEqual(DEFAULT_UI_PREFS);
  });

  it('keeps one write in flight and merges later changes into the next', async () => {
    const first = deferred();
    mockPut.mockReturnValueOnce(first.promise);
    setUiPref('theme', 'dark');
    setUiPref('playbackRate', 1.5);
    setUiPref('playbackRate', 2);
    setUiPref('transcriptView', 'lines');
    await flush();
    expect(mockPut).toHaveBeenCalledTimes(1);
    first.resolve({ preferences: {} });
    await flush();
    expect(mockPut).toHaveBeenCalledTimes(2);
    expect(mockPut).toHaveBeenLastCalledWith({ playbackRate: 2, transcriptView: 'lines' });
  });

  it('rolls a key back to the confirmed value when the server refuses it', async () => {
    applyServerUiPrefs({ ...DEFAULT_UI_PREFS, theme: 'light' });
    mockPut.mockRejectedValueOnce(new ApiError('theme must be one of', 400));
    setUiPref('theme', 'dark');
    expect(getUiPrefs().theme).toBe('dark');
    await flush();
    expect(getUiPrefs().theme).toBe('light');
    expect(JSON.parse(localStorage.getItem(CACHE)!).theme).toBe('light');
  });

  it('does not roll back a key changed again while its write was refused', async () => {
    const first = deferred();
    mockPut.mockReturnValueOnce(first.promise);
    setUiPref('theme', 'dark');
    await flush();
    setUiPref('theme', 'light');
    first.reject(new ApiError('refused', 400));
    await flush();
    expect(getUiPrefs().theme).toBe('light');
  });

  it.each([
    ['a missing route', new ApiError('Not found', 404)],
    ['no session', new ApiError('Authentication required', 401)],
    ['a server error', new ApiError('boom', 500)],
    ['a network error', new TypeError('Failed to fetch')],
  ])('fails soft on %s: the choice stays applied and nothing throws', async (_name, err) => {
    mockPut.mockRejectedValueOnce(err);
    setUiPref('theme', 'dark');
    await flush();
    expect(getUiPrefs().theme).toBe('dark');
    expect(JSON.parse(localStorage.getItem(CACHE)!).theme).toBe('dark');
  });
});

describe('server values', () => {
  it('applies the server values and writes the cache', () => {
    applyServerUiPrefs({ ...DEFAULT_UI_PREFS, theme: 'dark' });
    expect(getUiPrefs().theme).toBe('dark');
    expect(hasCachedUiPrefs()).toBe(true);
  });

  it('keeps a local value that is still being written', async () => {
    const first = deferred();
    mockPut.mockReturnValueOnce(first.promise);
    setUiPref('theme', 'dark');
    await flush();
    applyServerUiPrefs({ ...DEFAULT_UI_PREFS, theme: 'light', playbackRate: 1.5 });
    expect(getUiPrefs()).toMatchObject({ theme: 'dark', playbackRate: 1.5 });
    first.resolve({ preferences: {} });
  });

  it('uploadUiPrefs reports whether the write succeeded', async () => {
    await expect(uploadUiPrefs({ theme: 'dark' })).resolves.toBe(true);
    mockPut.mockRejectedValueOnce(new ApiError('Not found', 404));
    await expect(uploadUiPrefs({ theme: 'light' })).resolves.toBe(false);
  });

  it('preserves keys written after a GET started even when their PUT already finished', async () => {
    const fetchedAt = getUiPrefsWriteVersion();
    setUiPref('theme', 'dark');
    await flush();
    applyServerUiPrefs({ ...DEFAULT_UI_PREFS, theme: 'light', playbackRate: 1.5 }, fetchedAt);
    expect(getUiPrefs()).toMatchObject({ theme: 'dark', playbackRate: 1.5 });
  });

  it('does not mark the cache server-synced on local writes before hydration', async () => {
    expect(isUiPrefsHydrated()).toBe(false);
    setUiPref('theme', 'dark');
    await flush();
    expect(hasCachedUiPrefs()).toBe(false);
    expect(isUiPrefsHydrated()).toBe(false);
    applyServerUiPrefs({ ...DEFAULT_UI_PREFS, theme: 'dark' });
    expect(hasCachedUiPrefs()).toBe(true);
    expect(isUiPrefsHydrated()).toBe(true);
  });

  it('notifies subscribers when a PUT succeeds', async () => {
    const listener = vi.fn();
    const unsub = onUiPrefsPutSuccess(listener);
    setUiPref('theme', 'dark');
    await flush();
    expect(listener).toHaveBeenCalledWith(expect.objectContaining({ theme: 'dark' }), { theme: 'dark' });
    unsub();
  });
});
