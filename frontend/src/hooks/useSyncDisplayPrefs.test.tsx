import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { useSyncDisplayPrefs } from './useSyncDisplayPrefs';
import { getDisplayPrefs, resetDisplayPrefsSync, setDisplayPrefs } from '../utils/displayPrefs';

const { mockGetSettings } = vi.hoisted(() => ({ mockGetSettings: vi.fn() }));
vi.mock('../api/settings', () => ({ getSettings: (...a: unknown[]) => mockGetSettings(...a) }));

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

  it('is ready and idle when disabled', () => {
    localStorage.clear();
    mockGetSettings.mockReset();
    const { result } = renderHook(() => useSyncDisplayPrefs(false), { wrapper });
    expect(result.current.ready).toBe(true);
    expect(mockGetSettings).not.toHaveBeenCalled();
  });
});
