/** A header save sends its key set's unsaved destination in the same request, as the key save does. */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { act, render, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import Settings from './Settings';
import type { Settings as SettingsShape, SettingValue } from '../api/types';
import * as providersApi from '../api/providers';

vi.mock('react-router', () => ({
  Link: ({ to, children, ...rest }: { to: string; children: React.ReactNode }) => <a href={to} {...rest}>{children}</a>,
  useLocation: () => ({ hash: '', pathname: '/settings', search: '' }),
}));

vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    isPasswordSet: true,
    logout: vi.fn(),
    refreshStatus: vi.fn(),
  }),
}));

// Latest props handed to the two sections under test, so assertions read the
// real values Settings passes down rather than a re-implementation of them.
const captured = vi.hoisted(() => ({
  llm: {} as Record<string, unknown>,
  models: {} as Record<string, unknown>,
  reviewer: {} as Record<string, unknown>,
  failover: {} as Record<string, unknown>,
  transcription: {} as Record<string, unknown>,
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
  default: (props: Record<string, unknown>) => { captured.llm = props; return null; },
}));
vi.mock('./settings/AIModelsSection', () => ({
  default: (props: Record<string, unknown>) => { captured.models = props; return null; },
}));
vi.mock('./settings/AdReviewerSection', () => ({
  default: (props: Record<string, unknown>) => { captured.reviewer = props; return null; },
}));
vi.mock('./settings/StageTunablesSection', () => ({ default: () => null }));
vi.mock('./settings/TranscriptionSection', () => ({
  default: (props: Record<string, unknown>) => { captured.transcription = props; return null; },
}));
vi.mock('./settings/FailoverSection', () => ({
  default: (props: Record<string, unknown>) => { captured.failover = props; return null; },
}));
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

const mockGetSettings = vi.fn();
const mockGetModels = vi.fn();
const mockUpdateSettings = vi.fn().mockResolvedValue({ message: 'ok' });

vi.mock('../api/settings', () => ({
  getSettings: (...a: unknown[]) => mockGetSettings(...a),
  updateSettings: (...a: unknown[]) => mockUpdateSettings(...a),
  resetSettings: vi.fn(),
  resetPrompts: vi.fn(),
  generateSbUserId: vi.fn(),
  getSbUserId: vi.fn(),
  resetPrompt: vi.fn(),
  getModels: (...a: unknown[]) => mockGetModels(...a),
  modelsQueryOptionsFor: (provider: string, slot: string) => ({
    queryKey: ['models', provider, slot],
    queryFn: () => mockGetModels(provider, slot),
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
  listProviders: vi.fn().mockResolvedValue({}),
  updateProvider: vi.fn().mockResolvedValue({}),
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
    llmProvider: sv('anthropic', false),
    secondaryProviderEnabled: { value: false, isDefault: true },
    secondaryProvider: sv('', true),
    secondaryProviderBaseUrl: sv('', true),
    ...overrides,
  };
  return new Proxy(target, {
    get(t, prop: string) {
      if (prop in t) return t[prop as keyof typeof t];
      return { value: '', isDefault: true };
    },
  }) as unknown as SettingsShape;
}

function makeClient() {
  return new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0, structuralSharing: false }, mutations: { retry: false } },
  });
}

function renderSettings(client: QueryClient = makeClient()) {
  return render(
    <QueryClientProvider client={client}>
      <Settings />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  captured.llm = {};
  captured.failover = {};
  captured.transcription = {};
  mockGetModels.mockResolvedValue([]);
  mockUpdateSettings.mockResolvedValue({ message: 'ok' });
  vi.mocked(providersApi.updateProvider).mockResolvedValue({ configured: true, source: 'db' });
});

const HEADERS = { 'CF-Access-Client-Id': 'placeholder-value' };
const URL_A = 'http://gateway.example.com/v1';

type Handler = (...args: unknown[]) => unknown;
const call = (props: Record<string, unknown>, name: string, ...args: unknown[]) =>
  act(async () => { await (props[name] as Handler)(...args); });

describe('Settings: header saves send the unsaved destination', () => {
  it('primary openai sends its base URL, anthropic sends only the headers', async () => {
    mockGetSettings.mockResolvedValue(makeSettings());
    renderSettings();
    await waitFor(() => expect(captured.llm.onBaseUrlChange).toBeTruthy());
    await act(async () => { (captured.llm.onBaseUrlChange as Handler)(URL_A); });
    await waitFor(() => expect(captured.llm.openaiBaseUrl).toBe(URL_A));

    await call(captured.llm, 'onProviderHeadersChange', 'openai', HEADERS);
    expect(providersApi.updateProvider).toHaveBeenLastCalledWith('openai', { headers: HEADERS, baseUrl: URL_A });
    await call(captured.llm, 'onProviderHeadersChange', 'anthropic', HEADERS);
    expect(providersApi.updateProvider).toHaveBeenLastCalledWith('anthropic', { headers: HEADERS });
  });

  it('transcription API sends its base URL', async () => {
    mockGetSettings.mockResolvedValue(makeSettings());
    renderSettings();
    await waitFor(() => expect(captured.transcription.onApiConfigChange).toBeTruthy());
    await act(async () => { (captured.transcription.onApiConfigChange as Handler)('baseUrl', URL_A); });
    await call(captured.transcription, 'onProviderHeadersChange', 'whisper', HEADERS);
    expect(providersApi.updateProvider).toHaveBeenLastCalledWith('whisper', { headers: HEADERS, baseUrl: URL_A });
  });

  it('secondary sends its type and a touched base URL, then only the type', async () => {
    mockGetSettings.mockResolvedValue(makeSettings({
      secondaryProviderEnabled: { value: true, isDefault: false },
      secondaryProvider: sv('openai-compatible', false),
    }));
    renderSettings();
    await waitFor(() => expect(captured.llm.secondaryProvider).toBe('openai-compatible'));
    await act(async () => { (captured.llm.onSecondaryProviderBaseUrlChange as Handler)(URL_A); });

    await call(captured.llm, 'onSecondaryProviderHeadersChange', HEADERS);
    expect(mockUpdateSettings).toHaveBeenLastCalledWith({
      secondaryProviderHeaders: HEADERS, secondaryProvider: 'openai-compatible', secondaryProviderBaseUrl: URL_A,
    });
    await call(captured.llm, 'onSecondaryProviderHeadersChange', HEADERS);
    expect(mockUpdateSettings).toHaveBeenLastCalledWith({
      secondaryProviderHeaders: HEADERS, secondaryProvider: 'openai-compatible',
    });
  });

  it('failover LLM sends its changed type and base URL', async () => {
    mockGetSettings.mockResolvedValue(makeSettings());
    renderSettings();
    await waitFor(() => expect(captured.failover.onLlmChange).toBeTruthy());
    await act(async () => { (captured.failover.onLlmChange as Handler)({ provider: 'ollama', baseUrl: URL_A }); });

    await call(captured.failover, 'onLlmHeadersChange', HEADERS);
    expect(mockUpdateSettings).toHaveBeenLastCalledWith({
      failoverLlmHeaders: HEADERS, failoverLlmProvider: 'ollama', failoverLlmBaseUrl: URL_A,
    });
  });

  it('failover transcription sends its changed base URL', async () => {
    mockGetSettings.mockResolvedValue(makeSettings());
    renderSettings();
    await waitFor(() => expect(captured.failover.onWhisperChange).toBeTruthy());
    await act(async () => { (captured.failover.onWhisperChange as Handler)({ apiBaseUrl: URL_A }); });

    await call(captured.failover, 'onWhisperHeadersChange', HEADERS);
    expect(mockUpdateSettings).toHaveBeenLastCalledWith({
      failoverWhisperHeaders: HEADERS, failoverWhisperApiBaseUrl: URL_A,
    });
  });
});
