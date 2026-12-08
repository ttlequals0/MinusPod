/**
 * The account-switch preflight asks the server only about values the operator typed, never the empty form a
 * Settings mount sees before it hydrates from cached settings.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import Settings from './Settings';
import type { Settings as SettingsShape, SettingValue } from '../api/types';
import AccountSwitchPreflight from './settings/AccountSwitchPreflight';
import { ACCOUNT_PREFLIGHT_DEBOUNCE_MS } from './settings/accountSwitch';

vi.mock('react-router', () => ({
  useLocation: () => ({ hash: '', pathname: '/settings', search: '' }),
}));

vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    isPasswordSet: true,
    logout: vi.fn(),
    refreshStatus: vi.fn(),
  }),
}));

vi.mock('./settings/SystemStatusSection', () => ({ default: () => null }));
vi.mock('./settings/StorageRetentionSection', () => ({ default: () => null }));
vi.mock('./settings/DataManagementSection', () => ({ default: () => null }));
vi.mock('./settings/DatabaseStatsSection', () => ({ default: () => null }));
vi.mock('./settings/NotificationsSection', () => ({ default: () => null }));
vi.mock('./settings/AuthenticatedFeedsSection', () => ({ default: () => null }));
vi.mock('./settings/SecuritySection', () => ({ default: () => null }));
vi.mock('./settings/ProcessingQueueSection', () => ({ default: () => null }));
vi.mock('./settings/AppearanceSection', () => ({ default: () => null }));
vi.mock('./settings/PodcastIndexSection', () => ({ default: () => null }));
vi.mock('./settings/LLMProviderSection', () => ({
  default: (props: {
    onBaseUrlChange: (url: string) => void;
    onSecondaryProviderBaseUrlChange: (url: string) => void;
    primaryAccountChanged: boolean;
    secondaryAccountChanged: boolean;
    primaryPending: Record<string, string>;
    secondaryPending: Record<string, string>;
  }) => (
    <div>
      <button onClick={() => props.onBaseUrlChange(NEW_PRIMARY)}>edit-primary-endpoint</button>
      <button onClick={() => props.onSecondaryProviderBaseUrlChange(NEW_SECONDARY)}>edit-secondary-endpoint</button>
      <AccountSwitchPreflight slot="primary" changed={props.primaryAccountChanged} pending={props.primaryPending}
        action="requeue" onActionChange={() => {}} />
      <AccountSwitchPreflight slot="secondary" changed={props.secondaryAccountChanged} pending={props.secondaryPending}
        action="requeue" onActionChange={() => {}} />
    </div>
  ),
}));
vi.mock('./settings/AIModelsSection', () => ({ default: () => null }));
vi.mock('./settings/AdReviewerSection', () => ({ default: () => null }));
vi.mock('./settings/StageTunablesSection', () => ({ default: () => null }));
vi.mock('./settings/TranscriptionSection', () => ({ default: () => null }));
vi.mock('./settings/AudioSection', () => ({ default: () => null }));
vi.mock('./settings/CoverArtSection', () => ({ default: () => null }));
vi.mock('./settings/AdDetectionSection', () => ({ default: () => null }));
vi.mock('./settings/GlobalDefaultsSection', () => ({ default: () => null }));
vi.mock('./settings/SegmentActionsSection', () => ({ default: () => null }));
vi.mock('./settings/Podcasting20Section', () => ({ default: () => null }));
vi.mock('./settings/AudioCueDetectionSection', () => ({ default: () => null }));
vi.mock('./settings/PositionalPriorSection', () => ({ default: () => null }));
vi.mock('./settings/PatternCleanupSection', () => ({ default: () => null }));
vi.mock('./settings/CommunityPatternsSection', () => ({ default: () => null }));
vi.mock('./settings/DatabaseBackupSection', () => ({ default: () => null }));
vi.mock('./settings/QueueControlSection', () => ({ default: () => null }));
vi.mock('./settings/TranscriptNormalizationSection', () => ({ default: () => null }));

const NEW_PRIMARY = 'https://new.example/v1';
const NEW_SECONDARY = 'https://secondary-new.example/v1';

const mockGetSettings = vi.fn();
const mockGetAffectedRuns = vi.fn();
const mockUpdateSettings = vi.fn().mockResolvedValue({ message: 'ok' });

vi.mock('../api/settings', () => ({
  getSettings: (...a: unknown[]) => mockGetSettings(...a),
  updateSettings: (...a: unknown[]) => mockUpdateSettings(...a),
  resetSettings: vi.fn(),
  resetPrompts: vi.fn(),
  generateSbUserId: vi.fn(),
  getSbUserId: vi.fn(),
  resetPrompt: vi.fn(),
  getModels: vi.fn().mockResolvedValue([]),
  modelsQueryOptionsFor: (provider: string, slot: string) => ({
    queryKey: ['models', provider, slot],
    queryFn: () => Promise.resolve([]),
  }),
  getWhisperModels: vi.fn().mockResolvedValue([]),
  getWhisperCapacity: vi.fn().mockResolvedValue({
    enabled: false, backend: 'openai-api', active: false, inactiveReason: 'disabled',
    capacity: 1, inFlight: 0, transcribingEpisodes: 0,
    maxEpisodes: { configured: 1, effective: 1 },
    chunkWorkers: { configured: 4, effective: 4 },
    worstCaseInFlight: 4, exceedsCapacity: false,
    health: { available: false },
  }),
  getSystemStatus: vi.fn().mockResolvedValue({}),
  runCleanup: vi.fn(),
  getProcessingEpisodes: vi.fn().mockResolvedValue([]),
  cancelProcessing: vi.fn(),
  setQueuePriority: vi.fn(),
  getOfflineQueueSettings: vi.fn().mockResolvedValue({
    enabled: false, ttlHours: 48, deferredCount: 0,
  }),
  updateOfflineQueueSettings: vi.fn(),
  getRateLimitHoldSettings: vi.fn().mockResolvedValue({
    enabled: false, holdUntil: null, llmUsageUrl: '', rateLimitProbeMinutes: 5,
  }),
  updateRateLimitHoldSettings: vi.fn(),
  refreshModels: vi.fn(),
  getRetention: vi.fn().mockResolvedValue({ retentionDays: 30, originalRetentionDays: 30, enabled: true }),
  updateRetention: vi.fn(),
  getProcessingTimeouts: vi.fn().mockResolvedValue({
    softTimeoutSeconds: 3600,
    hardTimeoutSeconds: 7200,
    defaults: { softTimeoutSeconds: 3600, hardTimeoutSeconds: 7200 },
    limits: { softMin: 60, hardMax: 86400 },
  }),
  updateProcessingTimeouts: vi.fn(),
  getAudioSettings: vi.fn().mockResolvedValue({ keepOriginalAudio: true }),
  updateAudioSettings: vi.fn(),
}));

vi.mock('../api/community', () => ({
  getReviewerSettings: vi.fn().mockResolvedValue({
    updatePatternsFromReviewerAdjustments: true, minTrimThreshold: 20, parallelAds: 4, parallelAdsDefault: 4,
  }),
  updateReviewerSettings: vi.fn(),
}));

vi.mock('../api/providers', () => ({
  getAffectedRuns: (...a: unknown[]) => mockGetAffectedRuns(...a),
  listProviders: vi.fn().mockResolvedValue({}),
  updateProvider: vi.fn(),
  clearProvider: vi.fn(),
  testProvider: vi.fn(),
  testWhisperConnection: vi.fn(),
  testLlmConnection: vi.fn(),
  testSecondaryProviderConnection: vi.fn(),
  testPodcastIndex: vi.fn(),
}));

vi.mock('../api/feeds', () => ({
  refreshAllArtwork: vi.fn(),
  feedsQueryOptions: { queryKey: ['feeds'], queryFn: vi.fn().mockResolvedValue({ feeds: [] }) },
}));

function sv(value: string, isDefault: boolean): SettingValue {
  return { value, isDefault };
}

function makeSettings(overrides: Partial<Record<string, unknown>> = {}): SettingsShape {
  const target: Record<string, unknown> = {
    systemPrompt: sv('', true),
    verificationPrompt: sv('', true),
    chapterPrompt: sv('', true),
    reviewPrompt: sv('', true),
    resurrectPrompt: sv('', true),
    systemPromptOverride: sv('', true),
    verificationPromptOverride: sv('', true),
    chapterPromptOverride: sv('', true),
    reviewPromptOverride: sv('', true),
    resurrectPromptOverride: sv('', true),
    llmProvider: sv('openai-compatible', false),
    openaiBaseUrl: sv('https://old.example/v1', false),
    secondaryProviderEnabled: { value: true, isDefault: false },
    secondaryProvider: sv('ollama', false),
    secondaryProviderBaseUrl: sv('https://secondary-old.example/v1', false),
    ...overrides,
  };
  return new Proxy(target, {
    get(t, prop: string) {
      if (prop in t) return t[prop as keyof typeof t];
      return { value: '', isDefault: true };
    },
  }) as unknown as SettingsShape;
}

// Settings is cached before it mounts, as when the settings fetch lands ahead of the lazy Settings chunk.
function renderSettings() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } },
  });
  client.setQueryData(['settings'], makeSettings());
  render(
    <QueryClientProvider client={client}>
      <Settings />
    </QueryClientProvider>,
  );
  return client;
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.useFakeTimers();
  mockGetAffectedRuns.mockResolvedValue({ count: 0, runs: [] });
});

afterEach(() => { vi.useRealTimers(); });

describe('Settings: account-switch preflight at mount', () => {
  it('queries only with the typed value, after the debounce, when edited straight after mount', async () => {
    renderSettings();
    fireEvent.click(screen.getByText('edit-primary-endpoint'));
    fireEvent.click(screen.getByText('edit-secondary-endpoint'));

    await act(async () => { await vi.advanceTimersByTimeAsync(ACCOUNT_PREFLIGHT_DEBOUNCE_MS - 1); });
    expect(mockGetAffectedRuns).not.toHaveBeenCalled();

    await act(async () => { await vi.advanceTimersByTimeAsync(ACCOUNT_PREFLIGHT_DEBOUNCE_MS); });
    expect(mockGetAffectedRuns.mock.calls).toEqual(expect.arrayContaining([
      ['primary', { openaiBaseUrl: NEW_PRIMARY }],
      ['secondary', { secondaryProviderBaseUrl: NEW_SECONDARY }],
    ]));
    expect(mockGetAffectedRuns).toHaveBeenCalledTimes(2);
  });

  it('keeps an unsaved account edit when settings are refetched as a new object', async () => {
    const run = { runId: 'r1', podcastTitle: 'Show', title: 'Episode', state: 'running', provider: 'openai-compatible' };
    mockGetAffectedRuns.mockResolvedValue({ count: 1, runs: [run] });
    const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
    const client = renderSettings();
    fireEvent.click(screen.getByText('edit-primary-endpoint'));
    await advance(ACCOUNT_PREFLIGHT_DEBOUNCE_MS);
    await advance(50);
    expect(screen.getByText(/still bound to the current Provider A account/)).toBeTruthy();

    await act(async () => { client.setQueryData(['settings'], makeSettings()); });
    await advance(ACCOUNT_PREFLIGHT_DEBOUNCE_MS + 50);

    expect(screen.getByText(/still bound to the current Provider A account/)).toBeTruthy();
    expect(mockGetAffectedRuns).toHaveBeenLastCalledWith('primary', { openaiBaseUrl: NEW_PRIMARY });
  });
});
