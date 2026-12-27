import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { useWhatsNew } from './useWhatsNew';
import { getUiPrefs, markUiPrefsHydrated, reloadUiPrefsFromStorage, setUiPref } from '../utils/uiPrefs';

const mockStatus = vi.fn();
const mockSettings = vi.fn();
const mockChangelog = vi.fn();

vi.mock('../api/preferences', () => ({ putUiPreferences: () => Promise.resolve({ preferences: {} }) }));
vi.mock('../api/settings', () => ({
  getHealth: () => mockStatus(),
  getSettings: () => mockSettings(),
  getChangelog: (p: unknown) => mockChangelog(p),
}));

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

beforeEach(() => {
  localStorage.clear();
  reloadUiPrefsFromStorage();
  markUiPrefsHydrated();
  vi.clearAllMocks();
  mockStatus.mockResolvedValue({ version: '2.101.17' });
  mockSettings.mockResolvedValue({ whatsNewOnUpgrade: { value: true, isDefault: true } });
  mockChangelog.mockResolvedValue({
    current: '2.101.17',
    sections: [{ version: '2.101.17', date: '2026-11-04', body: '- x' }],
  });
});

describe('useWhatsNew', () => {
  it('opens when the seen version differs, then stores the current version on close', async () => {
    setUiPref('whatsNewSeenVersion', '2.101.14');
    const { result } = renderHook(() => useWhatsNew(true), { wrapper });
    await waitFor(() => expect(result.current.open).toBe(true));
    expect(mockChangelog).toHaveBeenCalledWith({ since: '2.101.14' });
    expect(getUiPrefs().whatsNewSeenVersion).toBe('2.101.14');
    act(() => result.current.close());
    expect(getUiPrefs().whatsNewSeenVersion).toBe('2.101.17');
    expect(result.current.open).toBe(false);
  });

  it('shows only the newest section on a fresh browser', async () => {
    const { result } = renderHook(() => useWhatsNew(true), { wrapper });
    await waitFor(() => expect(result.current.open).toBe(true));
    expect(mockChangelog).toHaveBeenCalledWith({ limit: 1 });
    expect(getUiPrefs().whatsNewSeenVersion).toBe('');
    act(() => result.current.close());
    expect(getUiPrefs().whatsNewSeenVersion).toBe('2.101.17');
  });

  it('stays silent on a fresh browser when the newest section is older than the app', async () => {
    mockChangelog.mockResolvedValue({
      current: '2.101.17',
      sections: [{ version: '2.101.16', date: '2026-11-03', body: '- x' }],
    });
    const { result } = renderHook(() => useWhatsNew(true), { wrapper });
    await waitFor(() => expect(getUiPrefs().whatsNewSeenVersion).toBe('2.101.17'));
    expect(result.current.open).toBe(false);
  });

  it('records the version without fetching the changelog on a fresh browser that opted out', async () => {
    mockSettings.mockResolvedValue({ whatsNewOnUpgrade: { value: false, isDefault: false } });
    const { result } = renderHook(() => useWhatsNew(true), { wrapper });
    await waitFor(() => expect(getUiPrefs().whatsNewSeenVersion).toBe('2.101.17'));
    expect(result.current.open).toBe(false);
    expect(mockChangelog).not.toHaveBeenCalled();
  });

  it('stays closed and records the version when the setting is off', async () => {
    setUiPref('whatsNewSeenVersion', '2.101.14');
    mockSettings.mockResolvedValue({ whatsNewOnUpgrade: { value: false, isDefault: false } });
    const { result } = renderHook(() => useWhatsNew(true), { wrapper });
    await waitFor(() => expect(getUiPrefs().whatsNewSeenVersion).toBe('2.101.17'));
    expect(result.current.open).toBe(false);
    expect(mockChangelog).not.toHaveBeenCalled();
  });

  it('does nothing when the version is unchanged or the user is signed out', async () => {
    setUiPref('whatsNewSeenVersion', '2.101.17');
    const same = renderHook(() => useWhatsNew(true), { wrapper });
    await waitFor(() => expect(mockStatus).toHaveBeenCalled());
    expect(same.result.current.open).toBe(false);
    expect(mockChangelog).not.toHaveBeenCalled();
    expect(mockSettings).not.toHaveBeenCalled();

    setUiPref('whatsNewSeenVersion', '2.101.14');
    renderHook(() => useWhatsNew(false), { wrapper });
    expect(mockStatus).toHaveBeenCalledTimes(1);
  });

  it('waits until server preferences hydrate before opening or recording seen version', async () => {
    localStorage.clear();
    reloadUiPrefsFromStorage();
    const { result } = renderHook(() => useWhatsNew(true), { wrapper });
    await new Promise((r) => setTimeout(r, 10));
    expect(result.current.open).toBe(false);
    expect(mockStatus).not.toHaveBeenCalled();
    act(() => markUiPrefsHydrated());
    await waitFor(() => expect(result.current.open).toBe(true));
  });
});
