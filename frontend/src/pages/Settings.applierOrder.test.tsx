/**
 * A save sends one PUT: the backend applies secondary provider fields before primary ones, so a combined
 * change needs no frontend split into two writes.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import Settings from './Settings';
import type { Settings as SettingsShape, SettingValue } from '../api/types';
import type { ReviewerState } from './settings/AdReviewerSection';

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
// Exposes the two form controls this test drives, wired to the real
// callback props Settings.tsx passes down, so clicking them mutates the
// page's actual state instead of a re-implementation of it.
vi.mock('./settings/LLMProviderSection', () => ({
  default: (props: {
    onProviderChange: (provider: string) => void;
    onSecondaryProviderEnabledChange: (enabled: boolean) => void;
    onSecondaryProviderChange: (provider: string) => void;
    onBaseUrlChange: (url: string) => void;
  }) => (
    <div>
      <button onClick={() => props.onProviderChange('openai-compatible')}>change-primary-provider</button>
      <button onClick={() => props.onSecondaryProviderEnabledChange(true)}>enable-secondary</button>
      <button onClick={() => props.onSecondaryProviderChange('ollama')}>change-secondary-provider</button>
      <button onClick={() => props.onBaseUrlChange('https://proxy.example/v1')}>change-primary-endpoint</button>
    </div>
  ),
}));
vi.mock('./settings/AIModelsSection', () => ({
  default: (props: {
    selectedModel: string;
    verificationModel: string;
    chaptersModel: string;
    onSelectedModelChange: (model: string) => void;
    onVerificationProviderChange: (slot: string) => void;
    onVerificationModelChange: (model: string) => void;
    review?: { provider: string; model: string; onProviderChange: (slot: string) => void; onModelChange: (model: string) => void };
  }) => (
    <div>
      <output data-testid="review-stage">{props.review?.provider}|{props.review?.model}</output>
      <button onClick={() => props.review?.onProviderChange('primary')}>stage-review-primary</button>
      <button onClick={() => props.review?.onModelChange('private/review-from-models')}>stage-review-model</button>
      <output data-testid="stage-models">{[
        props.selectedModel, props.verificationModel, props.chaptersModel,
      ].join('|')}</output>
      <button onClick={() => props.onVerificationProviderChange('secondary')}>route-verification-secondary</button>
      <button onClick={() => props.onSelectedModelChange('private/custom-model')}>replace-detection-model</button>
    </div>
  ),
}));
vi.mock('./settings/AdReviewerSection', () => ({
  default: (props: {
    reviewer: ReviewerState;
    onChange: (next: ReviewerState) => void;
  }) => (
    <div>
      <output data-testid="reviewer-model">{props.reviewer.model}</output>
      <button onClick={() => props.onChange({ ...props.reviewer, provider: 'primary' })}>
        route-review-primary
      </button>
      <button onClick={() => props.onChange({ ...props.reviewer, provider: 'secondary' })}>
        route-review-secondary
      </button>
    </div>
  ),
}));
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

const mockGetSettings = vi.fn();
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
    llmProvider: sv('anthropic', false),
    claudeModel: sv('claude-old', false),
    verificationModel: sv('verification-old', false),
    chaptersModel: sv('chapters-old', false),
    detectionProvider: sv('primary', false),
    verificationProvider: sv('same_as_detection', true),
    chaptersProvider: sv('same_as_detection', true),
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

function renderSettings() {
  return render(
    <QueryClientProvider client={makeClient()}>
      <Settings />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mockUpdateSettings.mockResolvedValue({ message: 'ok' });
});

describe('Settings: reviewer route spans AI models and Ad reviewer', () => {
  it('saves a provider and model chosen under AI models in one request', async () => {
    mockUpdateSettings.mockClear();
    mockGetSettings.mockResolvedValue(makeSettings({
      reviewProvider: sv('same_as_pass', false),
      reviewModel: sv('same_as_pass', false),
    }));
    const user = userEvent.setup();
    renderSettings();
    await user.click(await screen.findByText('stage-review-primary'));
    await user.click(screen.getByText('stage-review-model'));
    expect(screen.getByTestId('review-stage').textContent).toBe('primary|private/review-from-models');
    await user.click(await screen.findByRole('button', { name: 'Save changes' }));
    await waitFor(() => expect(mockUpdateSettings).toHaveBeenCalledTimes(1));
    expect(mockUpdateSettings.mock.calls[0][0]).toMatchObject({
      reviewProvider: 'primary', reviewModel: 'private/review-from-models',
    });
  });

  it('shows a change made in the Ad reviewer section in the AI models section', async () => {
    mockGetSettings.mockResolvedValue(makeSettings({ reviewProvider: sv('same_as_pass', false) }));
    const user = userEvent.setup();
    renderSettings();
    await user.click(await screen.findByText('route-review-primary'));
    expect(screen.getByTestId('review-stage').textContent?.startsWith('primary|')).toBe(true);
  });
});

describe('Settings: one PUT per save', () => {
  it('sends the secondary provider fields and llmProvider in a single request', async () => {
    mockGetSettings.mockResolvedValue(makeSettings());
    const user = userEvent.setup();
    renderSettings();

    await screen.findByText('change-primary-provider');

    // Enabling secondary seeds a concrete type, so this also dirties
    // secondaryProvider alongside secondaryProviderEnabled.
    await user.click(screen.getByText('enable-secondary'));
    await user.click(screen.getByText('change-primary-provider'));

    const saveButton = await screen.findByRole('button', { name: 'Save changes' });
    await user.click(saveButton);

    await waitFor(() => expect(mockUpdateSettings).toHaveBeenCalledTimes(1));

    expect(mockUpdateSettings.mock.calls[0][0]).toMatchObject({
      secondaryProviderEnabled: true,
      secondaryProvider: 'anthropic',
      llmProvider: 'openai-compatible',
      claudeModel: '',
      verificationModel: '',
      chaptersModel: '',
    });
  });

  it('clears models on an affected account and preserves explicit off-catalog replacement models', async () => {
    mockGetSettings.mockResolvedValue(makeSettings());
    const user = userEvent.setup();
    renderSettings();
    await screen.findByText('change-primary-provider');

    await user.click(screen.getByText('change-primary-provider'));
    expect(screen.getByTestId('stage-models').textContent).toBe('||');
    await user.click(screen.getByText('replace-detection-model'));
    await user.click(screen.getByRole('button', { name: 'Save changes' }));

    await waitFor(() => expect(mockUpdateSettings).toHaveBeenCalledTimes(1));
    expect(mockUpdateSettings.mock.calls[0][0]).toMatchObject({
      llmProvider: 'openai-compatible',
      claudeModel: 'private/custom-model',
      verificationModel: '',
      chaptersModel: '',
    });
  });

  it('preserves a stage model routed to the unchanged secondary account', async () => {
    mockGetSettings.mockResolvedValue(makeSettings({
      secondaryProviderEnabled: { value: true, isDefault: false },
      secondaryProvider: sv('ollama', false),
      verificationProvider: sv('secondary', false),
    }));
    const user = userEvent.setup();
    renderSettings();
    await screen.findByText('change-primary-provider');

    await user.click(screen.getByText('change-primary-provider'));

    expect(screen.getByTestId('stage-models').textContent).toBe('|verification-old|');
  });

  it('clears models when a stage routing change moves inherited phases to another account', async () => {
    mockGetSettings.mockResolvedValue(makeSettings({
      secondaryProviderEnabled: { value: true, isDefault: false },
      secondaryProvider: sv('ollama', false),
    }));
    const user = userEvent.setup();
    renderSettings();
    await screen.findByText('route-verification-secondary');

    await user.click(screen.getByText('route-verification-secondary'));

    expect(screen.getByTestId('stage-models').textContent).toBe('claude-old||chapters-old');
  });

  it('clears models for stages on Provider A when its endpoint changes', async () => {
    mockGetSettings.mockResolvedValue(makeSettings({
      llmProvider: sv('openai-compatible', false),
      openaiBaseUrl: sv('https://old.example/v1', false),
    }));
    const user = userEvent.setup();
    renderSettings();
    await screen.findByText('change-primary-endpoint');

    await user.click(screen.getByText('change-primary-endpoint'));

    expect(screen.getByTestId('stage-models').textContent).toBe('||');
  });

  it('clears a dormant review model when same-as-pass moves from secondary to primary', async () => {
    mockGetSettings.mockResolvedValue(makeSettings({
      secondaryProviderEnabled: { value: true, isDefault: false },
      secondaryProvider: sv('ollama', false),
      detectionProvider: sv('secondary', false),
      reviewProvider: sv('same_as_pass', false),
      reviewModel: sv('private/review-model', false),
    }));
    const user = userEvent.setup();
    renderSettings();
    await screen.findByText('route-review-primary');

    await user.click(screen.getByText('route-review-primary'));

    expect(screen.getByTestId('reviewer-model').textContent).toBe('');
  });

  it('preserves a dormant review model when same-as-pass moves to the same secondary account', async () => {
    mockGetSettings.mockResolvedValue(makeSettings({
      secondaryProviderEnabled: { value: true, isDefault: false },
      secondaryProvider: sv('ollama', false),
      detectionProvider: sv('secondary', false),
      reviewProvider: sv('same_as_pass', false),
      reviewModel: sv('private/review-model', false),
    }));
    const user = userEvent.setup();
    renderSettings();
    await screen.findByText('route-review-secondary');

    await user.click(screen.getByText('route-review-secondary'));

    expect(screen.getByTestId('reviewer-model').textContent).toBe('private/review-model');
  });
});
