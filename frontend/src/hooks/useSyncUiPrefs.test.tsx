import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { useSyncUiPrefs } from './useSyncUiPrefs';
import { DEFAULT_UI_PREFS, getUiPrefs, isUiPrefsHydrated, reloadUiPrefsFromStorage, setUiPref } from '../utils/uiPrefs';

const { mockGet, mockPut } = vi.hoisted(() => ({ mockGet: vi.fn(), mockPut: vi.fn() }));
vi.mock('../api/preferences', () => ({
  getUiPreferences: (...a: unknown[]) => mockGet(...a),
  putUiPreferences: (...a: unknown[]) => mockPut(...a),
}));

const CACHE = 'minuspod.prefs';

function wrapper({ children }: { children: ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
}

function setLegacy() {
  localStorage.setItem('theme', 'dark');
  localStorage.setItem('minuspod.playbackRate', '1.5');
  localStorage.setItem('minuspod.adInbox.playWhileDragging', '1');
  localStorage.setItem('dashboardSortBy', 'recent');
}

const legacyKeys = ['theme', 'minuspod.playbackRate', 'minuspod.adInbox.playWhileDragging', 'dashboardSortBy'];

beforeEach(() => {
  mockGet.mockReset();
  mockPut.mockReset().mockResolvedValue({ preferences: {} });
  localStorage.clear();
  reloadUiPrefsFromStorage();
});
afterEach(() => { localStorage.clear(); reloadUiPrefsFromStorage(); });

describe('useSyncUiPrefs', () => {
  it('applies the server values and writes the cache', async () => {
    localStorage.setItem(CACHE, JSON.stringify(DEFAULT_UI_PREFS));
    reloadUiPrefsFromStorage();
    mockGet.mockResolvedValue({ preferences: { theme: 'light', playbackRate: 2 } });
    renderHook(() => useSyncUiPrefs(true), { wrapper });
    await waitFor(() => expect(getUiPrefs()).toMatchObject({ theme: 'light', playbackRate: 2 }));
    expect(JSON.parse(localStorage.getItem(CACHE)!).playbackRate).toBe(2);
    expect(mockPut).not.toHaveBeenCalled();
  });

  it('uploads legacy values that differ from defaults when the server holds only defaults, then removes the legacy keys', async () => {
    setLegacy();
    reloadUiPrefsFromStorage();
    mockGet.mockResolvedValue({ preferences: { ...DEFAULT_UI_PREFS } });
    renderHook(() => useSyncUiPrefs(true), { wrapper });
    await waitFor(() => expect(localStorage.getItem(CACHE)).not.toBeNull());
    expect(mockPut).toHaveBeenCalledTimes(1);
    expect(mockPut).toHaveBeenCalledWith({ theme: 'dark', playbackRate: 1.5, adInboxPlayWhileDragging: true });
    expect(getUiPrefs()).toMatchObject({ theme: 'dark', playbackRate: 1.5, adInboxPlayWhileDragging: true });
    for (const k of legacyKeys) expect(localStorage.getItem(k)).toBeNull();
  });

  it('lets the server win and uploads nothing when it holds a non-default value', async () => {
    setLegacy();
    reloadUiPrefsFromStorage();
    mockGet.mockResolvedValue({ preferences: { ...DEFAULT_UI_PREFS, themeId: 'nord' } });
    renderHook(() => useSyncUiPrefs(true), { wrapper });
    await waitFor(() => expect(localStorage.getItem(CACHE)).not.toBeNull());
    expect(mockPut).not.toHaveBeenCalled();
    expect(getUiPrefs()).toEqual({ ...DEFAULT_UI_PREFS, themeId: 'nord' });
    for (const k of legacyKeys) expect(localStorage.getItem(k)).toBeNull();
  });

  it('uploads nothing and still clears the keys when there are no legacy values', async () => {
    localStorage.setItem('dashboardSortBy', 'recent');
    reloadUiPrefsFromStorage();
    mockGet.mockResolvedValue({ preferences: {} });
    renderHook(() => useSyncUiPrefs(true), { wrapper });
    await waitFor(() => expect(localStorage.getItem(CACHE)).not.toBeNull());
    expect(mockPut).not.toHaveBeenCalled();
    expect(localStorage.getItem('dashboardSortBy')).toBeNull();
  });

  it('keeps the legacy keys and writes no cache when the upload fails', async () => {
    setLegacy();
    reloadUiPrefsFromStorage();
    mockGet.mockResolvedValue({ preferences: { ...DEFAULT_UI_PREFS } });
    mockPut.mockRejectedValue(new Error('down'));
    renderHook(() => useSyncUiPrefs(true), { wrapper });
    await waitFor(() => expect(mockPut).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 10));
    expect(localStorage.getItem(CACHE)).toBeNull();
    expect(localStorage.getItem('theme')).toBe('dark');
    expect(getUiPrefs().theme).toBe('dark');
  });

  it('does not migrate a browser that already has a cache', async () => {
    setLegacy();
    localStorage.setItem(CACHE, JSON.stringify(DEFAULT_UI_PREFS));
    reloadUiPrefsFromStorage();
    mockGet.mockResolvedValue({ preferences: { ...DEFAULT_UI_PREFS } });
    renderHook(() => useSyncUiPrefs(true), { wrapper });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 10));
    expect(mockPut).not.toHaveBeenCalled();
  });

  it('leaves the cached and default values alone when the call fails', async () => {
    localStorage.setItem(CACHE, JSON.stringify({ ...DEFAULT_UI_PREFS, theme: 'dark' }));
    reloadUiPrefsFromStorage();
    mockGet.mockRejectedValue(new Error('404'));
    renderHook(() => useSyncUiPrefs(true), { wrapper });
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    expect(getUiPrefs().theme).toBe('dark');
  });

  it('does nothing while disabled', () => {
    renderHook(() => useSyncUiPrefs(false), { wrapper });
    expect(mockGet).not.toHaveBeenCalled();
  });

  it('still runs legacy migration after an unauthenticated theme toggle', async () => {
    setLegacy();
    reloadUiPrefsFromStorage();
    setUiPref('theme', 'light');
    mockPut.mockClear();
    mockGet.mockResolvedValue({ preferences: { ...DEFAULT_UI_PREFS } });
    renderHook(() => useSyncUiPrefs(true), { wrapper });
    await waitFor(() => expect(mockPut).toHaveBeenCalled());
    expect(mockPut).toHaveBeenCalledWith(expect.objectContaining({ playbackRate: 1.5, adInboxPlayWhileDragging: true }));
  });

  it('marks prefs hydrated when the initial GET fails', async () => {
    expect(isUiPrefsHydrated()).toBe(false);
    mockGet.mockRejectedValue(new Error('500'));
    renderHook(() => useSyncUiPrefs(true), { wrapper });
    await waitFor(() => expect(isUiPrefsHydrated()).toBe(true));
  });

  it('keeps the React Query cache in sync with local PUT writes', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrap = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={qc}>{children}</QueryClientProvider>
    );
    localStorage.setItem(CACHE, JSON.stringify(DEFAULT_UI_PREFS));
    reloadUiPrefsFromStorage();
    mockGet.mockResolvedValue({ preferences: { ...DEFAULT_UI_PREFS } });
    renderHook(() => useSyncUiPrefs(true), { wrapper: wrap });
    await waitFor(() => expect(qc.getQueryData(['ui-preferences'])).toBeDefined());
    setUiPref('theme', 'dark');
    await waitFor(() => expect(qc.getQueryData(['ui-preferences'])).toEqual({
      preferences: expect.objectContaining({ theme: 'dark' }),
    }));
  });

  it('keeps a local write made during a refetch when the stale response arrives later', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrap = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={qc}>{children}</QueryClientProvider>
    );
    localStorage.setItem(CACHE, JSON.stringify(DEFAULT_UI_PREFS));
    reloadUiPrefsFromStorage();
    mockGet.mockResolvedValueOnce({ preferences: { ...DEFAULT_UI_PREFS } });
    renderHook(() => useSyncUiPrefs(true), { wrapper: wrap });
    await waitFor(() => expect(qc.getQueryData(['ui-preferences'])).toBeDefined());
    let release!: (v: unknown) => void;
    mockGet.mockReturnValueOnce(new Promise((r) => { release = r; }));
    const refetch = qc.refetchQueries({ queryKey: ['ui-preferences'] });
    await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(2));
    setUiPref('theme', 'dark');
    await waitFor(() => expect(mockPut).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 10));
    release({ preferences: { ...DEFAULT_UI_PREFS, theme: 'light', playbackRate: 2 } });
    await refetch;
    await waitFor(() => expect(getUiPrefs().playbackRate).toBe(2));
    expect(getUiPrefs().theme).toBe('dark');
  });
});
