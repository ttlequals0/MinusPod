import { describe, expect, it, vi, beforeEach } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import UpdateBanner from './UpdateBanner';
import { getUiPrefs, markUiPrefsHydrated, reloadUiPrefsFromStorage } from '../utils/uiPrefs';

const mockGetStatus = vi.fn();
const mockGetSettings = vi.fn();

vi.mock('../api/preferences', () => ({ putUiPreferences: () => Promise.resolve({ preferences: {} }) }));
vi.mock('../api/updates', () => ({
  getUpdateStatus: () => mockGetStatus(),
  getUpdateCheckSettings: () => mockGetSettings(),
}));

const AVAILABLE = {
  current: { version: '2.74.0' },
  stable: { version: '2.75.0', releaseDate: '2026-07-24', url: 'https://example.invalid', notes: '' },
  edge: null,
  channel: 'stable',
  updateAvailable: true,
};

function renderBanner() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <UpdateBanner />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  reloadUiPrefsFromStorage();
  markUiPrefsHydrated();
  mockGetSettings.mockResolvedValue({ enabled: true, channel: 'stable' });
});

describe('UpdateBanner', () => {
  it('renders nothing when up to date', async () => {
    mockGetStatus.mockResolvedValue({ ...AVAILABLE, updateAvailable: false });
    const { container } = renderBanner();
    await new Promise((r) => setTimeout(r, 0));
    expect(container.textContent).toBe('');
  });

  it('shows the banner when an update is available', async () => {
    mockGetStatus.mockResolvedValue(AVAILABLE);
    renderBanner();
    expect(await screen.findByText(/2\.75\.0 is available/i)).toBeTruthy();
  });

  it('offers the Mac download next to the release notes when the status carries it', async () => {
    const dmg = 'https://github.com/example/minuspod/releases/download/v2.75.0/MinusPod-2.75.0-arm64.dmg';
    mockGetStatus.mockResolvedValue({ ...AVAILABLE, macDownloadUrl: dmg });
    renderBanner();
    const link = await screen.findByRole('link', { name: 'Download update' });
    expect(link.getAttribute('href')).toBe(dmg);
    expect(link.hasAttribute('title')).toBe(false);
    expect(screen.getByText(/Quit MinusPod, then drag the new app into Applications/)).toBeTruthy();
    expect(screen.getByRole('link', { name: 'release notes' })).toBeTruthy();
  });

  it('has no download link without a Mac download', async () => {
    mockGetStatus.mockResolvedValue(AVAILABLE);
    renderBanner();
    await screen.findByText(/2\.75\.0 is available/i);
    expect(screen.queryByRole('link', { name: 'Download update' })).toBeNull();
  });

  it('dismiss hides it and persists per version', async () => {
    mockGetStatus.mockResolvedValue(AVAILABLE);
    renderBanner();
    await userEvent.click(await screen.findByRole('button', { name: /dismiss/i }));
    expect(screen.queryByText(/2\.75\.0 is available/i)).toBeNull();
    expect(getUiPrefs().updateBannerDismissedVersion).toBe('2.75.0');
  });

  it('does not query when the daily check is disabled', async () => {
    mockGetSettings.mockResolvedValue({ enabled: false, channel: 'stable' });
    renderBanner();
    await new Promise((r) => setTimeout(r, 0));
    expect(mockGetStatus).not.toHaveBeenCalled();
  });

  it('stays hidden until server preferences hydrate', async () => {
    localStorage.clear();
    reloadUiPrefsFromStorage();
    mockGetStatus.mockResolvedValue(AVAILABLE);
    renderBanner();
    await new Promise((r) => setTimeout(r, 10));
    expect(screen.queryByText(/2\.75\.0 is available/i)).toBeNull();
    act(() => markUiPrefsHydrated());
    expect(await screen.findByText(/2\.75\.0 is available/i)).toBeTruthy();
  });
});
