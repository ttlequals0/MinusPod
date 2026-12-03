/** CommunityPatternsSection.tsx: the retired-sync notice, the matching switch and the purge control. */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import CommunityPatternsSection from './CommunityPatternsSection';
import type { CommunitySyncSettings } from '../../api/community';

const mockGet = vi.fn();
const mockUpdate = vi.fn();
const mockPurge = vi.fn();

vi.mock('../../api/community', () => ({
  getCommunitySyncSettings: (...args: unknown[]) => mockGet(...args),
  updateCommunitySyncSettings: (...args: unknown[]) => mockUpdate(...args),
  purgeAllCommunityPatterns: (...args: unknown[]) => mockPurge(...args),
  getCommunitySnapshots: () => Promise.resolve({ snapshots: [] }),
  restoreCommunitySnapshot: vi.fn(),
}));

function makeSettings(overrides: Partial<CommunitySyncSettings> = {}): CommunitySyncSettings {
  return {
    consent: null,
    consentPromptMoved: false,
    enabled: false,
    serverUrl: 'https://pattern.example.com',
    frequency: 'daily',
    nextSyncAt: null,
    lastRun: null,
    lastSuccessAt: null,
    lastChanged: null,
    lastError: null,
    lastSummary: null,
    cursor: 0,
    categories: [],
    categoryBreakdown: {},
    instanceIdSet: false,
    publicSubmitterId: null,
    cryptoReady: true,
    serverContract: null,
    writesPaused: null,
    communityPatternsMatchingEnabled: true,
    communitySnapshotsKeep: 3,
    ...overrides,
  };
}

function makeClient() {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false, staleTime: 0 },
      mutations: { retry: false },
    },
  });
}

function renderSection() {
  return render(
    <QueryClientProvider client={makeClient()}>
      <CommunityPatternsSection />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mockGet.mockResolvedValue(makeSettings());
  mockUpdate.mockResolvedValue(makeSettings());
});

describe('CommunityPatternsSection', () => {
  it('replaces the sync controls with the retired notice', async () => {
    renderSection();
    expect(await screen.findByText(
      'Syncing from the community pattern set has ended. AdSieve sync comes in a later release. Patterns already here keep working.',
    )).toBeDefined();
    expect(screen.queryByRole('button', { name: /sync now/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /^save$/i })).toBeNull();
    expect(screen.queryByText('Categories to sync')).toBeNull();
    expect(screen.queryByText(/Last sync/)).toBeNull();
  });
});

describe('CommunityPatternsSection matching switch', () => {
  it('saves the kill switch on its own, without the draft Save', async () => {
    mockUpdate.mockResolvedValue(makeSettings({ communityPatternsMatchingEnabled: false }));
    const user = userEvent.setup();
    renderSection();
    const toggle = await screen.findByRole('switch', { name: 'Use AdSieve patterns to find ads' });
    expect(toggle.getAttribute('aria-checked')).toBe('true');
    await user.click(toggle);
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ communityPatternsMatchingEnabled: false }));
  });

  it('shows the help text', async () => {
    renderSection();
    expect(await screen.findByText(/When off, AdSieve patterns stay but are not matched/)).toBeDefined();
  });
});

describe('CommunityPatternsSection loading placeholder', () => {
  it('shows row skeletons instead of a Loading line while the query is pending', async () => {
    mockGet.mockReturnValueOnce(new Promise(() => {}));
    renderSection();
    expect(await screen.findByTestId('skeleton-rows')).toBeTruthy();
    expect(screen.queryByText('Loading...')).toBeNull();
  });

  it('drops the skeletons once the settings land', async () => {
    mockGet.mockResolvedValue(makeSettings());
    renderSection();
    await screen.findByText(/Syncing from the community pattern set has ended/);
    expect(screen.queryByTestId('skeleton-rows')).toBeNull();
  });
});
