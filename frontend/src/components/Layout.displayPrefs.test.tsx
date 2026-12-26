import { useEffect } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import Layout from './Layout';
import { formatDate } from '../utils/format';
import { resetDisplayPrefsSync, setDisplayPrefs } from '../utils/displayPrefs';

const { mockGetSettings } = vi.hoisted(() => ({ mockGetSettings: vi.fn() }));
vi.mock('../api/settings', () => ({
  getSettings: (...a: unknown[]) => mockGetSettings(...a),
  getHealth: () => new Promise(() => {}),
  getChangelog: () => new Promise(() => {}),
}));
vi.mock('../api/preferences', () => ({ getUiPreferences: () => new Promise(() => {}), putUiPreferences: vi.fn() }));
vi.mock('../context/ThemeContext', () => ({ useTheme: () => ({ theme: 'light', toggleTheme: vi.fn() }) }));
vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({ isPasswordSet: false, isAuthenticated: true, logout: vi.fn() }),
}));
vi.mock('./UpdateBanner', () => ({ default: () => null }));
vi.mock('./AdSieveConsentDialog', () => ({ default: () => null }));

const STORAGE_KEY = 'minuspod.displayPrefs';
let mounts = 0;

// A page that formats a date while it renders and does not subscribe to the prefs store, like most pages.
function Page() {
  useEffect(() => { mounts += 1; }, []);
  return <p data-testid="page">{formatDate('2026-12-07T12:00:00Z')}</p>;
}

function settingsWith(dateFormat: string) {
  return { dateFormat: { value: dateFormat, isDefault: false } };
}

function renderLayout() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/']}>
        <Routes><Route element={<Layout />}><Route path="/" element={<Page />} /></Route></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return client;
}

describe('Layout display prefs gate', () => {
  beforeEach(() => {
    mounts = 0;
    localStorage.clear();
    resetDisplayPrefsSync();
    setDisplayPrefs({ dateFormat: 'auto', timeFormat: 'auto', weekStart: 'auto' });
    localStorage.clear();
    mockGetSettings.mockReset();
  });
  afterEach(() => {
    localStorage.clear();
    setDisplayPrefs({ dateFormat: 'auto', timeFormat: 'auto', weekStart: 'auto' });
  });

  it('holds the route behind the loading skeleton until the first sync when nothing is cached', async () => {
    let release!: (value: unknown) => void;
    mockGetSettings.mockReturnValue(new Promise((resolve) => { release = resolve; }));
    renderLayout();
    expect(screen.queryByTestId('page')).toBeNull();
    expect(screen.getByTestId('skeleton-rows')).toBeTruthy();
    await act(async () => { release(settingsWith('iso')); });
    const page = await screen.findByTestId('page');
    expect(page.textContent).toBe('2026-12-07');
    expect(mounts).toBe(1);
    expect(mockGetSettings).toHaveBeenCalledTimes(1);
  });

  it('shows the route at once when prefs are cached, and remounts it once when the server differs', async () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ dateFormat: 'dmy', timeFormat: 'auto', weekStart: 'auto' }));
    resetDisplayPrefsSync();
    setDisplayPrefs({ dateFormat: 'dmy' });
    let release!: (value: unknown) => void;
    mockGetSettings.mockReturnValue(new Promise((resolve) => { release = resolve; }));
    renderLayout();
    expect(screen.getByTestId('page').textContent).toBe('07/12/2026');
    expect(mounts).toBe(1);
    await act(async () => { release(settingsWith('iso')); });
    await waitFor(() => expect(screen.getByTestId('page').textContent).toBe('2026-12-07'));
    expect(mounts).toBe(2);
  });

  it('does not remount the route when the server agrees with the cache', async () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ dateFormat: 'iso', timeFormat: 'auto', weekStart: 'auto' }));
    setDisplayPrefs({ dateFormat: 'iso' });
    mockGetSettings.mockResolvedValue(settingsWith('iso'));
    renderLayout();
    await waitFor(() => expect(mockGetSettings).toHaveBeenCalled());
    await act(async () => { await Promise.resolve(); });
    expect(mounts).toBe(1);
  });

  it('does not keep the route hidden when the settings call fails', async () => {
    mockGetSettings.mockRejectedValue(new Error('boom'));
    renderLayout();
    expect(await screen.findByTestId('page')).toBeTruthy();
  });
});
