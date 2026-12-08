import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { useSyncDisplayPrefs } from './useSyncDisplayPrefs';
import { getDisplayPrefs, resetDisplayPrefsSync, setDisplayPrefs } from '../utils/displayPrefs';

const { mockGetSettings } = vi.hoisted(() => ({ mockGetSettings: vi.fn() }));
vi.mock('../api/settings', () => ({ getSettings: (...a: unknown[]) => mockGetSettings(...a) }));

function makeWrapper(qc: QueryClient) {
  return ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
}

function wrapper({ children }: { children: ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
}

describe('useSyncDisplayPrefs', () => {
  afterEach(() => {
    localStorage.clear();
    resetDisplayPrefsSync();
    setDisplayPrefs({ dateFormat: 'auto', timeFormat: 'auto', weekStart: 'auto' });
    localStorage.clear();
  });

  it('copies the settings into the display prefs once they resolve', async () => {
    mockGetSettings.mockResolvedValue({
      dateFormat: { value: 'dmy', isDefault: false },
      timeFormat: { value: '24h', isDefault: false },
      weekStart: { value: 'monday', isDefault: false },
    });
    renderHook(() => useSyncDisplayPrefs(), { wrapper });
    await waitFor(() => expect(getDisplayPrefs()).toEqual({ dateFormat: 'dmy', timeFormat: '24h', weekStart: 'monday' }));
  });

  it('falls back to automatic when the server sends nothing for them', async () => {
    setDisplayPrefs({ dateFormat: 'iso' });
    mockGetSettings.mockResolvedValue({});
    renderHook(() => useSyncDisplayPrefs(), { wrapper });
    await waitFor(() => expect(getDisplayPrefs().dateFormat).toBe('auto'));
  });

  it('is not ready until the first sync when nothing is cached, then stays at epoch 0', async () => {
    localStorage.clear();
    mockGetSettings.mockResolvedValue({ dateFormat: { value: 'iso', isDefault: false } });
    const { result } = renderHook(() => useSyncDisplayPrefs(), { wrapper });
    expect(result.current.ready).toBe(false);
    await waitFor(() => expect(result.current.ready).toBe(true));
    expect(result.current.epoch).toBe(0);
    expect(getDisplayPrefs().dateFormat).toBe('iso');
  });

  it('caches automatic prefs too, so the next visit is not held', async () => {
    localStorage.clear();
    mockGetSettings.mockResolvedValue({});
    const { result } = renderHook(() => useSyncDisplayPrefs(), { wrapper });
    await waitFor(() => expect(result.current.ready).toBe(true));
    expect(localStorage.getItem('minuspod.displayPrefs')).not.toBeNull();
  });

  it('is ready at once with cached prefs and bumps the epoch only when the server differs', async () => {
    setDisplayPrefs({ dateFormat: 'dmy' });
    mockGetSettings.mockResolvedValue({ dateFormat: { value: 'dmy', isDefault: false } });
    const same = renderHook(() => useSyncDisplayPrefs(), { wrapper });
    expect(same.result.current.ready).toBe(true);
    await waitFor(() => expect(mockGetSettings).toHaveBeenCalled());
    await waitFor(() => expect(same.result.current.epoch).toBe(0));

    resetDisplayPrefsSync();
    mockGetSettings.mockResolvedValue({ dateFormat: { value: 'iso', isDefault: false } });
    const differs = renderHook(() => useSyncDisplayPrefs(), { wrapper });
    await waitFor(() => expect(differs.result.current.epoch).toBe(1));
    expect(getDisplayPrefs().dateFormat).toBe('iso');
  });

  it('does not hold the pages when the settings call fails', async () => {
    localStorage.clear();
    mockGetSettings.mockRejectedValue(new Error('boom'));
    const { result } = renderHook(() => useSyncDisplayPrefs(), { wrapper });
    await waitFor(() => expect(result.current.ready).toBe(true));
  });

  it('stays ready when a second observer refetches the failed settings query', async () => {
    localStorage.clear();
    mockGetSettings.mockReset();
    mockGetSettings.mockRejectedValueOnce(new Error('boom')).mockReturnValue(new Promise(() => {}));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const seen: boolean[] = [];
    const { result } = renderHook(() => {
      const sync = useSyncDisplayPrefs();
      seen.push(sync.ready);
      // The page's own observer of the same query, mounted once the gate opens.
      useQuery({ queryKey: ['settings'], queryFn: mockGetSettings, enabled: sync.ready });
      return sync;
    }, { wrapper: makeWrapper(qc) });
    await waitFor(() => expect(result.current.ready).toBe(true));
    const opened = seen.indexOf(true);
    await waitFor(() => expect(mockGetSettings.mock.calls.length).toBeGreaterThan(1));
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
    expect(seen.slice(opened).every(Boolean)).toBe(true);
  });

  it('opens the gate after a bounded wait when settings never respond', async () => {
    vi.useFakeTimers();
    try {
      localStorage.clear();
      mockGetSettings.mockReturnValue(new Promise(() => {}));
      const { result } = renderHook(() => useSyncDisplayPrefs(), { wrapper });
      expect(result.current.ready).toBe(false);
      await act(async () => { await vi.advanceTimersByTimeAsync(2900); });
      expect(result.current.ready).toBe(false);
      await act(async () => { await vi.advanceTimersByTimeAsync(200); });
      expect(result.current.ready).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it('stays ready when it becomes enabled with nothing cached and settings pending', () => {
    localStorage.clear();
    mockGetSettings.mockReset().mockReturnValue(new Promise(() => {}));
    const { result, rerender } = renderHook(({ on }) => useSyncDisplayPrefs(on), { wrapper, initialProps: { on: false } });
    expect(result.current.ready).toBe(true);
    rerender({ on: true });
    expect(result.current.ready).toBe(true);
  });

  it('is ready and idle when disabled', () => {
    localStorage.clear();
    mockGetSettings.mockReset();
    const { result } = renderHook(() => useSyncDisplayPrefs(false), { wrapper });
    expect(result.current.ready).toBe(true);
    expect(mockGetSettings).not.toHaveBeenCalled();
  });
});
