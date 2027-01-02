/**
 * FeedSettingsPanel.tsx: the cross-fetch differential toggle (unset renders unchecked; enabling and
 * disabling fire updateFeed) and the DAI-likely badge and hint, shown only when feed.daiLikely is true.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { expectGatedByLlm, expectNotGatedByLlm } from '../../test/llmGate';
import { act, fireEvent, render, screen, within, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import FeedSettingsPanel from './FeedSettingsPanel';
import type { Feed } from '../../api/types';
import type { CueTemplate } from '../../api/cueTemplates';

// CollapsibleSection defaults closed; render children unconditionally.
vi.mock('../../components/CollapsibleSection', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../components/CollapsibleSection')>();
  return {
    useCollapsibleOpen: actual.useCollapsibleOpen,
    default: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  };
});

const mockUpdateFeed = vi.fn();
const mockRerenderSegments = vi.fn();
const mockGetSubscriberKeys = vi.fn().mockResolvedValue([]);

vi.mock('../../api/feeds', () => ({
  getNetworks: vi.fn().mockResolvedValue([]),
  getPlatforms: vi.fn().mockResolvedValue([
    { id: 'acast', name: 'Acast' }, { id: 'megaphone', name: 'Megaphone' }, { id: 'omny', name: 'Omny Studio' },
  ]),
  updateFeed: (...args: unknown[]) => mockUpdateFeed(...args),
  rerenderSegments: (...args: unknown[]) => mockRerenderSegments(...args),
  ALL_SUBSCRIBER_KEYS_QUERY_KEY: ['subscriber-keys-all'],
  getSubscriberKeys: (...args: unknown[]) => mockGetSubscriberKeys(...args),
  createSubscriberKey: vi.fn(),
  revokeSubscriberKey: vi.fn(),
  deleteSubscriberKeyRecord: vi.fn(),
  CUE_SCORE_MIN: 0.30,
  CUE_SCORE_MAX: 0.99,
}));

const mockListCueTemplates = vi.fn().mockResolvedValue([]);

vi.mock('../../api/cueTemplates', () => ({
  listCueTemplates: (...args: unknown[]) => mockListCueTemplates(...args),
}));

const mockGetSettings = vi.fn();
const mockGetAudiobookshelf = vi.fn();

vi.mock('../../api/audiobookshelf', () => ({
  AUDIOBOOKSHELF_QUERY_KEY: ['audiobookshelfSettings'],
  getAudiobookshelfSettings: (...args: unknown[]) => mockGetAudiobookshelf(...args),
}));

vi.mock('../../api/settings', () => ({
  getSettings: (...args: unknown[]) => mockGetSettings(...args),
  getAudioSettings: () => Promise.resolve({ keepOriginalAudio: true }),
}));

function makeFeed(overrides: Partial<Feed> = {}): Feed {
  return {
    slug: 'test-feed',
    title: 'Test Feed',
    sourceUrl: 'https://example.com/feed.xml',
    feedUrl: 'https://example.com/modified.xml',
    episodeCount: 3,
    ...overrides,
  };
}

mockGetSettings.mockResolvedValue({});
mockGetAudiobookshelf.mockResolvedValue({ enabled: false });

function makeCueTemplate(overrides: Partial<CueTemplate> = {}): CueTemplate {
  return {
    id: 1,
    podcastId: 1,
    label: 'Ad start',
    cueType: 'ad_break_start',
    sourceEpisodeId: 'ep-1',
    sourceOffsetS: 10,
    durationS: 1.5,
    sampleRate: 22050,
    nCoeffs: 13,
    scope: 'podcast',
    networkId: null,
    enabled: true,
    createdAt: '2026-01-01T00:00:00Z',
    createdBy: null,
    ...overrides,
  };
}

function renderPanel(feed: Feed) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const result = render(
    <QueryClientProvider client={client}>
      <FeedSettingsPanel feed={feed} slug={feed.slug} />
    </QueryClientProvider>,
  );
  // Re-render with a new feed object of the same shape, simulating a
  // background refetch (new identity) that a real ['feed', slug] query
  // would produce without the value actually having changed.
  const rerenderWithFeed = (next: Feed) => result.rerender(
    <QueryClientProvider client={client}>
      <FeedSettingsPanel feed={next} slug={next.slug} />
    </QueryClientProvider>,
  );
  return { ...result, client, rerenderWithFeed };
}

describe('Feed security section', () => {
  it('renders the subscriber key panel for this feed', async () => {
    mockGetSubscriberKeys.mockResolvedValue([
      { id: 'key-1', label: 'Living room', created_at: '2026-09-10T00:00:00Z', last_used_at: null, revoked_at: null },
    ]);
    renderPanel(makeFeed());
    expect(await screen.findByText('Living room')).toBeDefined();
    expect(mockGetSubscriberKeys).toHaveBeenCalledWith('test-feed');
    expect(screen.getByLabelText('Subscriber label')).toBeDefined();
  });
});

const SELECT_NAME = 'Fetch each episode twice to find inserted ads';

describe('Feed audio output inheritance', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({
      audioReplacementSoundEnabled: { value: false, isDefault: false },
      audioMp3StreamCopyEnabled: { value: true, isDefault: false },
      audioNormalizeEnabled: { value: true, isDefault: false },
    });
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('shows inherited global choices and preserves explicit false', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed({ audioReplacementSoundOverride: null, audioMp3StreamCopyOverride: null }));
    const sound = await screen.findByLabelText('Replacement sound');
    const copy = screen.getByLabelText('MP3 stream copy');
    await waitFor(() => expect(within(sound).getByRole('option', { name: 'Use global (off)' })).toBeDefined());
    expect(within(copy).getByRole('option', { name: 'Use global (on)' })).toBeDefined();
    await user.selectOptions(copy, 'off');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { audioMp3StreamCopyOverride: false }));
    await user.selectOptions(sound, 'on');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { audioReplacementSoundOverride: true }));
  });

  it('restores inheritance with null for each override', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed({ audioReplacementSoundOverride: false, audioMp3StreamCopyOverride: true }));
    await user.selectOptions(screen.getByLabelText('Replacement sound'), '');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { audioReplacementSoundOverride: null }));
    await user.selectOptions(screen.getByLabelText('MP3 stream copy'), '');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { audioMp3StreamCopyOverride: null }));
  });
});

describe('FeedSettingsPanel audio leveling override', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({ audioNormalizeEnabled: { value: true, isDefault: false } });
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('shows the global value and saves on, off and inherit', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed({ audioNormalizeOverride: null }));
    const select = await screen.findByLabelText('Audio leveling');
    await waitFor(() => expect(within(select).getByRole('option', { name: 'Use global (on)' })).toBeDefined());
    await user.selectOptions(select, 'off');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { audioNormalizeOverride: false }));
    await user.selectOptions(select, 'on');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { audioNormalizeOverride: true }));
    await user.selectOptions(select, '');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { audioNormalizeOverride: null }));
  });
});

describe('FeedSettingsPanel streaming override', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({ streamJitEnabled: { value: false, isDefault: true } });
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('shows the global value and saves on, off and inherit', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed({ streamJitOverride: null }));
    const select = await screen.findByLabelText('Streaming');
    await waitFor(() => expect(within(select).getByRole('option', { name: 'Use global (off)' })).toBeDefined());
    await user.selectOptions(select, 'on');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { streamJitOverride: true }));
    await user.selectOptions(select, 'off');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { streamJitOverride: false }));
    await user.selectOptions(select, '');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { streamJitOverride: null }));
  });

  it('saves the media address override as on, off and inherit', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed({ mediaAddressOverride: null }));
    const select = await screen.findByLabelText('Media address');
    await user.selectOptions(select, 'off');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { mediaAddressOverride: false }));
    await user.selectOptions(select, 'on');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { mediaAddressOverride: true }));
    await user.selectOptions(select, '');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { mediaAddressOverride: null }));
  });

  it('shows the global follow-up value, defaulting on, and saves on, off and inherit', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed({ streamFollowupOverride: null }));
    const select = await screen.findByLabelText('Full process after a stream');
    await waitFor(() => expect(within(select).getByRole('option', { name: 'Use global (on)' })).toBeDefined());
    await user.selectOptions(select, 'off');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { streamFollowupOverride: false }));
    await user.selectOptions(select, 'on');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { streamFollowupOverride: true }));
    await user.selectOptions(select, '');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { streamFollowupOverride: null }));
  });

  it('is hidden for YouTube and pass-through feeds', async () => {
    renderPanel(makeFeed({ processingMode: 'passthrough' }));
    await screen.findByLabelText('Audio leveling');
    expect(screen.queryByLabelText('Streaming')).toBeNull();
    expect(screen.queryByLabelText('Full process after a stream')).toBeNull();
  });

  it.each(['standard', 'keep_content'] as const)('is shown for %s feeds', async (processingMode) => {
    renderPanel(makeFeed({ processingMode }));
    expect(await screen.findByLabelText('Streaming')).toBeDefined();
    expect(screen.getByLabelText('Full process after a stream')).toBeDefined();
  });

  it.each(['skip_detection', 'cue_only', 'passthrough'] as const)('is hidden for %s feeds', async (processingMode) => {
    renderPanel(makeFeed({ processingMode }));
    await screen.findByLabelText('Audio leveling');
    expect(screen.queryByLabelText('Streaming')).toBeNull();
    expect(screen.queryByLabelText('Full process after a stream')).toBeNull();
  });

  it('is hidden when the LLM is disabled', async () => {
    mockGetSettings.mockResolvedValue({ llmEnabled: false, streamJitEnabled: { value: true, isDefault: false } });
    renderPanel(makeFeed({ processingMode: 'standard' }));
    await screen.findByLabelText('Audio leveling');
    await waitFor(() => expect(mockGetSettings).toHaveBeenCalled());
    await waitFor(() => expect(screen.queryByLabelText('Streaming')).toBeNull());
    expect(screen.queryByLabelText('Full process after a stream')).toBeNull();
  });
});

describe('FeedSettingsPanel processing mode preset', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('renders one select with the five presets', () => {
    renderPanel(makeFeed({ processingMode: 'standard' }));
    const select = screen.getByLabelText(/processing mode/i);
    expect(select).toBeDefined();
    for (const label of ['Standard', 'Keep content only', 'Skip ad detection', 'Pass-through', 'Cue-only']) {
      expect(screen.getByRole('option', { name: new RegExp(label, 'i') })).toBeDefined();
    }
  });

  it('sends processingMode on change', async () => {
    renderPanel(makeFeed({ processingMode: 'standard' }));
    await userEvent.selectOptions(screen.getByLabelText(/processing mode/i), 'passthrough');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { processingMode: 'passthrough' });
  });

  it('does not render the legacy toggles', () => {
    renderPanel(makeFeed({ processingMode: 'standard' }));
    expect(screen.queryByRole('switch', { name: 'Skip ad detection' })).toBeNull();
    expect(screen.queryByRole('switch', { name: 'Serve episodes untouched' })).toBeNull();
    expect(screen.queryByRole('combobox', { name: 'Detection' })).toBeNull();
  });
});

describe('FeedSettingsPanel cross-fetch differential control', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('renders Inherit when differentialFetchMode is unset', () => {
    renderPanel(makeFeed());
    const select = screen.getByRole('combobox', { name: SELECT_NAME }) as HTMLSelectElement;
    expect(select.value).toBe('inherit');
  });

  it('selecting On fires updateFeed with differentialFetchMode on', async () => {
    renderPanel(makeFeed());
    await userEvent.selectOptions(screen.getByRole('combobox', { name: SELECT_NAME }), 'on');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { differentialFetchMode: 'on' });
  });

  it('selecting Off fires updateFeed with differentialFetchEnabled false', async () => {
    renderPanel(makeFeed({ differentialFetchMode: 'on' }));
    const select = screen.getByRole('combobox', { name: SELECT_NAME }) as HTMLSelectElement;
    expect(select.value).toBe('on');
    await userEvent.selectOptions(select, 'off');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { differentialFetchMode: 'off' });
  });

  it('selecting Inherit clears the per-feed mode', async () => {
    renderPanel(makeFeed({ differentialFetchMode: 'off' }));
    await userEvent.selectOptions(screen.getByRole('combobox', { name: SELECT_NAME }), 'inherit');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { differentialFetchMode: 'inherit' });
  });

  it('shows the effective state resolved by the server', () => {
    const { unmount } = renderPanel(makeFeed({ differentialFetchEffective: true }));
    expect(screen.getByText('Runs on this feed')).toBeDefined();
    unmount();
    renderPanel(makeFeed({ differentialFetchEffective: false }));
    expect(screen.getByText('Not running')).toBeDefined();
  });

  it('shows the DAI-likely badge only when daiLikely is true', () => {
    const { unmount } = renderPanel(makeFeed({ daiLikely: true }));
    expect(screen.getByText('DAI likely')).toBeDefined();
    unmount();
    renderPanel(makeFeed());
    expect(screen.queryByText('DAI likely')).toBeNull();
  });
});

describe('FeedSettingsPanel chapters mode control', () => {
  const CHAPTERS_SELECT_NAME = 'Chapters';

  beforeEach(() => {
    vi.clearAllMocks();
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('renders Inherit when chaptersMode is unset', () => {
    renderPanel(makeFeed());
    const select = screen.getByRole('combobox', { name: CHAPTERS_SELECT_NAME }) as HTMLSelectElement;
    expect(select.value).toBe('');
  });

  it.each([
    { enabled: true, mode: 'off', autoBlocked: true },
    { enabled: false, mode: 'auto', autoBlocked: false },
  ])('allows disabled inherited native configuration (%j)', async ({ enabled, mode, autoBlocked }) => {
    mockGetSettings.mockResolvedValue({
      llmProvider: { value: 'typesafe' }, claudeModel: { value: 'jev-latest' },
      chaptersEnabled: { value: enabled }, chaptersMode: { value: mode },
    });
    renderPanel(makeFeed({ chaptersMode: 'off' }));
    await screen.findByText('System One cannot generate chapters. Select a chat provider and model.');
    const select = screen.getByRole('combobox', { name: CHAPTERS_SELECT_NAME });
    expect((within(select).getByRole('option', { name: /Inherit global/ }) as HTMLOptionElement).disabled).toBe(false);
    expect((within(select).getByRole('option', { name: 'Auto' }) as HTMLOptionElement).disabled).toBe(autoBlocked);
    await userEvent.selectOptions(select, '');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { chaptersMode: null });
    mockGetSettings.mockResolvedValue({});
  });

  it('renders the current value when chaptersMode is set', () => {
    renderPanel(makeFeed({ chaptersMode: 'generate' }));
    const select = screen.getByRole('combobox', { name: CHAPTERS_SELECT_NAME }) as HTMLSelectElement;
    expect(select.value).toBe('generate');
  });

  it('selecting Always generate fires updateFeed with chaptersMode generate', async () => {
    renderPanel(makeFeed());
    await userEvent.selectOptions(screen.getByRole('combobox', { name: CHAPTERS_SELECT_NAME }), 'generate');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { chaptersMode: 'generate' });
  });

  it('selecting Off fires updateFeed with chaptersMode off', async () => {
    renderPanel(makeFeed({ chaptersMode: 'generate' }));
    await userEvent.selectOptions(screen.getByRole('combobox', { name: CHAPTERS_SELECT_NAME }), 'off');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { chaptersMode: 'off' });
  });

  it('selecting Inherit clears the chapters mode', async () => {
    renderPanel(makeFeed({ chaptersMode: 'off' }));
    await userEvent.selectOptions(screen.getByRole('combobox', { name: CHAPTERS_SELECT_NAME }), '');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { chaptersMode: null });
  });
});

describe('FeedSettingsPanel queue priority control (#625)', () => {
  const QUEUE_PRIORITY_SELECT_NAME = 'Queue priority';

  beforeEach(() => {
    vi.clearAllMocks();
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('renders Normal when queuePriority is unset', () => {
    renderPanel(makeFeed());
    const select = screen.getByRole('combobox', { name: QUEUE_PRIORITY_SELECT_NAME }) as HTMLSelectElement;
    expect(select.value).toBe('normal');
  });

  it('renders the current value when queuePriority is low', () => {
    renderPanel(makeFeed({ queuePriority: 'low' }));
    const select = screen.getByRole('combobox', { name: QUEUE_PRIORITY_SELECT_NAME }) as HTMLSelectElement;
    expect(select.value).toBe('low');
  });

  it('selecting High fires updateFeed with queuePriority high', async () => {
    renderPanel(makeFeed());
    await userEvent.selectOptions(screen.getByRole('combobox', { name: QUEUE_PRIORITY_SELECT_NAME }), 'high');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { queuePriority: 'high' });
  });
});

describe('FeedSettingsPanel processing order control (#997)', () => {
  const NAME = 'Processing order';

  it('points aria-describedby at the error alert when a save fails', async () => {
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockRejectedValue(new Error('invalid queueOrder'));
    renderPanel(makeFeed({ queueOrder: null }));
    const select = screen.getByRole('combobox', { name: NAME });
    await userEvent.selectOptions(select, 'newest_first');
    const alert = await screen.findByRole('alert');
    expect(select.getAttribute('aria-describedby')).toBe('feed-queue-order-help feed-queue-order-error');
    expect(document.getElementById('feed-queue-order-error')).toBe(alert);
  });

  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('shows Use default for a null or absent override', () => {
    renderPanel(makeFeed({ queueOrder: null }));
    const select = screen.getByRole('combobox', { name: NAME }) as HTMLSelectElement;
    expect(select.value).toBe('');
    expect(select.selectedOptions[0].textContent).toBe('Use default');
    expect(select.getAttribute('aria-describedby')).toBe('feed-queue-order-help');
  });

  it('lists the orders the settings response reports', async () => {
    mockGetSettings.mockResolvedValue({
      queueOrder: { value: 'queued', isDefault: true, options: ['queued', 'newest_first'] },
    });
    renderPanel(makeFeed());
    await screen.findByRole('option', { name: 'Use default (As queued)' });
    const select = screen.getByRole('combobox', { name: NAME });
    expect(Array.from((select as HTMLSelectElement).options).map((o) => o.value)).toEqual(['', 'queued', 'newest_first']);
  });

  it('keeps a stored order the server does not list selected, and a no-op saves nothing', async () => {
    mockGetSettings.mockResolvedValue({
      queueOrder: { value: 'queued', isDefault: true, options: ['queued', 'oldest_first'] },
    });
    renderPanel(makeFeed({ queueOrder: 'newest_first' }));
    await screen.findByRole('option', { name: 'Use default (As queued)' });
    const select = screen.getByRole('combobox', { name: NAME }) as HTMLSelectElement;
    expect(select.value).toBe('newest_first');
    expect(Array.from(select.options).map((o) => o.value)).toEqual(['', 'queued', 'oldest_first', 'newest_first']);
    expect(mockUpdateFeed).not.toHaveBeenCalled();
  });

  it('names the global order in the Use default option once settings load', async () => {
    mockGetSettings.mockResolvedValue({ queueOrder: { value: 'oldest_first', isDefault: false } });
    renderPanel(makeFeed());
    expect(await screen.findByRole('option', { name: 'Use default (Oldest first)' })).toBeDefined();
  });

  it('shows the stored override', () => {
    renderPanel(makeFeed({ queueOrder: 'oldest_first' }));
    expect((screen.getByRole('combobox', { name: NAME }) as HTMLSelectElement).value).toBe('oldest_first');
  });

  it('sends the chosen order and null for Use default', async () => {
    renderPanel(makeFeed({ queueOrder: 'oldest_first' }));
    const select = screen.getByRole('combobox', { name: NAME });
    await userEvent.selectOptions(select, 'newest_first');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { queueOrder: 'newest_first' });
    await userEvent.selectOptions(select, '');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { queueOrder: null });
  });
});

describe('FeedSettingsPanel failed saves for queue controls', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockRejectedValue(new Error('invalid queueOrder'));
  });

  it('shows the error and the saved value when Processing order fails', async () => {
    renderPanel(makeFeed({ queueOrder: 'oldest_first' }));
    const select = screen.getByRole('combobox', { name: 'Processing order' }) as HTMLSelectElement;
    await userEvent.selectOptions(select, 'newest_first');
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('invalid queueOrder');
    expect(select.value).toBe('oldest_first');
  });

  it('shows the error and the saved value when Queue priority fails', async () => {
    mockUpdateFeed.mockRejectedValue(new Error('invalid queuePriority'));
    renderPanel(makeFeed({ queuePriority: 'low' }));
    const select = screen.getByRole('combobox', { name: 'Queue priority' }) as HTMLSelectElement;
    await userEvent.selectOptions(select, 'high');
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('invalid queuePriority');
    expect(select.value).toBe('low');
    expect(select.getAttribute('aria-describedby')).toBe('feed-queue-priority-help feed-queue-priority-error');
    expect(document.getElementById('feed-queue-priority-error')).toBe(alert);
    expect(document.getElementById('feed-queue-priority-help')?.textContent).toContain('High runs before');
  });

  it('describes the select by the help text alone when there is no error', () => {
    renderPanel(makeFeed());
    const select = screen.getByRole('combobox', { name: 'Queue priority' });
    expect(select.getAttribute('aria-describedby')).toBe('feed-queue-priority-help');
  });
});

describe('FeedSettingsPanel auto-process window override', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('shows the inherited global value as the placeholder when unset', () => {
    renderPanel(makeFeed());
    const input = screen.getByRole('spinbutton', { name: 'Auto-process window' }) as HTMLInputElement;
    expect(input.value).toBe('');
    expect(input.placeholder).toBe('48');
  });

  it('shows the stored override', () => {
    renderPanel(makeFeed({ autoProcessMaxAgeHoursOverride: 168 }));
    const input = screen.getByRole('spinbutton', { name: 'Auto-process window' }) as HTMLInputElement;
    expect(input.value).toBe('168');
  });

  it('sends the typed hours on blur', async () => {
    renderPanel(makeFeed());
    const input = screen.getByRole('spinbutton', { name: 'Auto-process window' });
    await userEvent.type(input, '240');
    await userEvent.tab();
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { autoProcessMaxAgeHoursOverride: 240 });
  });

  it('rejects a fractional value without sending it and reverts the field', async () => {
    renderPanel(makeFeed({ autoProcessMaxAgeHoursOverride: 168 }));
    const input = screen.getByRole('spinbutton', { name: 'Auto-process window' }) as HTMLInputElement;
    await userEvent.clear(input);
    await userEvent.type(input, '24.5');
    await userEvent.tab();
    expect(mockUpdateFeed).not.toHaveBeenCalled();
    expect(input.value).toBe('168');
  });

  it('clears the override with null when emptied', async () => {
    renderPanel(makeFeed({ autoProcessMaxAgeHoursOverride: 168 }));
    const input = screen.getByRole('spinbutton', { name: 'Auto-process window' });
    await userEvent.clear(input);
    await userEvent.tab();
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { autoProcessMaxAgeHoursOverride: null });
  });
});

describe('FeedSettingsPanel title blacklist controls', () => {
  const ADD_BUTTON_NAME = 'Add pattern';
  const ACTION_SELECT_NAME = 'Skipped episodes';

  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('renders existing patterns as chips', () => {
    renderPanel(makeFeed({ titleSkipPatterns: ['Bonus Episode *', 'Best of *'] }));
    expect(screen.getByText('Bonus Episode *')).toBeDefined();
    expect(screen.getByText('Best of *')).toBeDefined();
  });

  it('adding a pattern fires updateFeed with the appended list', async () => {
    renderPanel(makeFeed({ titleSkipPatterns: ['Bonus Episode *'] }));
    await userEvent.click(screen.getByRole('button', { name: ADD_BUTTON_NAME }));
    await userEvent.type(screen.getByLabelText('New title pattern'), 'Best of *');
    await userEvent.click(screen.getByRole('button', { name: 'Add' }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', {
      titleSkipPatterns: ['Bonus Episode *', 'Best of *'],
    });
  });

  it('a failed add keeps the editor open with its value and shows the error', async () => {
    mockUpdateFeed.mockRejectedValueOnce(new Error('titleSkipPatterns entries must be strings of 1-200 characters'));
    renderPanel(makeFeed());
    await userEvent.click(screen.getByRole('button', { name: ADD_BUTTON_NAME }));
    const input = screen.getByLabelText('New title pattern');
    await userEvent.type(input, 'Best of *');
    await userEvent.click(screen.getByRole('button', { name: 'Add' }));
    expect(await screen.findByText('titleSkipPatterns entries must be strings of 1-200 characters')).toBeDefined();
    expect((screen.getByLabelText('New title pattern') as HTMLInputElement).value).toBe('Best of *');
  });

  it('removing a pattern fires updateFeed without it', async () => {
    renderPanel(makeFeed({ titleSkipPatterns: ['Bonus Episode *', 'Best of *'] }));
    await userEvent.click(screen.getByRole('button', { name: 'Remove Bonus Episode *' }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', {
      titleSkipPatterns: ['Best of *'],
    });
  });

  it('adding an include pattern fires updateFeed with titleIncludePatterns', async () => {
    renderPanel(makeFeed({ titleIncludePatterns: ['Show A *'] }));
    expect(screen.getByText('Show A *')).toBeDefined();
    await userEvent.click(screen.getByRole('button', { name: 'Add include pattern' }));
    await userEvent.type(screen.getByLabelText('New include pattern'), 'Bonus *');
    await userEvent.click(screen.getByRole('button', { name: 'Add' }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', {
      titleIncludePatterns: ['Show A *', 'Bonus *'],
    });
  });

  it('removing an include pattern fires updateFeed without it', async () => {
    renderPanel(makeFeed({ titleIncludePatterns: ['Show A *', 'Bonus *'] }));
    await userEvent.click(screen.getByRole('button', { name: 'Remove Show A *' }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', {
      titleIncludePatterns: ['Bonus *'],
    });
  });

  it('defaults the skip action select to serve_original', () => {
    renderPanel(makeFeed());
    const select = screen.getByRole('combobox', { name: ACTION_SELECT_NAME }) as HTMLSelectElement;
    expect(select.value).toBe('serve_original');
  });

  it('renders the server value for the skip action select', () => {
    renderPanel(makeFeed({ titleSkipAction: 'hide' }));
    const select = screen.getByRole('combobox', { name: ACTION_SELECT_NAME }) as HTMLSelectElement;
    expect(select.value).toBe('hide');
  });

  it('selecting Hide fires updateFeed with titleSkipAction hide', async () => {
    renderPanel(makeFeed());
    await userEvent.selectOptions(screen.getByRole('combobox', { name: ACTION_SELECT_NAME }), 'hide');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { titleSkipAction: 'hide' });
  });
});

describe('FeedSettingsPanel description blacklist controls (#835)', () => {
  const ADD_BUTTON_NAME = 'Add description pattern';

  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('renders existing patterns as chips', () => {
    renderPanel(makeFeed({ descriptionSkipPatterns: ['*This is a preview*', '*Patreon*'] }));
    expect(screen.getByText('*This is a preview*')).toBeDefined();
    expect(screen.getByText('*Patreon*')).toBeDefined();
  });

  it('adding a pattern fires updateFeed with the appended list', async () => {
    renderPanel(makeFeed({ descriptionSkipPatterns: ['*This is a preview*'] }));
    await userEvent.click(screen.getByRole('button', { name: ADD_BUTTON_NAME }));
    await userEvent.type(screen.getByLabelText('New description pattern'), '*Patreon*');
    await userEvent.click(screen.getByRole('button', { name: 'Add' }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', {
      descriptionSkipPatterns: ['*This is a preview*', '*Patreon*'],
    });
  });

  it('a failed add keeps the editor open with its value and shows the error', async () => {
    mockUpdateFeed.mockRejectedValueOnce(new Error('descriptionSkipPatterns entries must be strings of 1-200 characters'));
    renderPanel(makeFeed());
    await userEvent.click(screen.getByRole('button', { name: ADD_BUTTON_NAME }));
    const input = screen.getByLabelText('New description pattern');
    await userEvent.type(input, '*Patreon*');
    await userEvent.click(screen.getByRole('button', { name: 'Add' }));
    expect(await screen.findByText('descriptionSkipPatterns entries must be strings of 1-200 characters')).toBeDefined();
    expect((screen.getByLabelText('New description pattern') as HTMLInputElement).value).toBe('*Patreon*');
  });

  it('removing a pattern fires updateFeed without it', async () => {
    renderPanel(makeFeed({ descriptionSkipPatterns: ['*This is a preview*', '*Patreon*'] }));
    await userEvent.click(screen.getByRole('button', { name: 'Remove *This is a preview*' }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', {
      descriptionSkipPatterns: ['*Patreon*'],
    });
  });

  it('keeps a pending pattern save from being submitted or edited again', async () => {
    let finishSave!: (feed: Feed) => void;
    mockUpdateFeed.mockReturnValueOnce(new Promise<Feed>((resolve) => { finishSave = resolve; }));
    renderPanel(makeFeed());
    await userEvent.click(screen.getByRole('button', { name: ADD_BUTTON_NAME }));
    const input = screen.getByLabelText('New description pattern');
    await userEvent.type(input, '*Preview*');
    await userEvent.click(screen.getByRole('button', { name: 'Add' }));
    expect(input).toHaveProperty('disabled', true);
    expect(screen.getByRole('button', { name: 'Cancel' })).toHaveProperty('disabled', true);
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(mockUpdateFeed).toHaveBeenCalledTimes(1);
    await act(async () => { finishSave(makeFeed({ descriptionSkipPatterns: ['*Preview*'] })); });
    await waitFor(() => expect(screen.queryByLabelText('New description pattern')).toBeNull());
  });

  it('announces a failed save and clears the error when the pattern changes', async () => {
    mockUpdateFeed.mockRejectedValueOnce(new Error('Failed to save pattern'));
    renderPanel(makeFeed());
    await userEvent.click(screen.getByRole('button', { name: ADD_BUTTON_NAME }));
    const input = screen.getByLabelText('New description pattern');
    await userEvent.type(input, '*Preview*');
    await userEvent.click(screen.getByRole('button', { name: 'Add' }));
    expect((await screen.findByRole('alert')).textContent).toBe('Failed to save pattern');
    await userEvent.type(input, '*');
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('waits for refreshed patterns before enabling the next change', async () => {
    const { client, rerenderWithFeed } = renderPanel(makeFeed());
    let finishRefresh!: () => void;
    const refresh = new Promise<void>((resolve) => { finishRefresh = resolve; });
    const invalidate = vi.spyOn(client, 'invalidateQueries').mockReturnValue(refresh);
    await userEvent.click(screen.getByRole('button', { name: ADD_BUTTON_NAME }));
    await userEvent.type(screen.getByLabelText('New description pattern'), '*Preview*');
    await userEvent.click(screen.getByRole('button', { name: 'Add' }));
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['feed', 'test-feed'] }));
    expect(screen.getByLabelText('New description pattern')).toHaveProperty('disabled', true);
    rerenderWithFeed(makeFeed({ descriptionSkipPatterns: ['*Preview*'] }));
    await act(async () => { finishRefresh(); });
    await userEvent.click(await screen.findByRole('button', { name: ADD_BUTTON_NAME }));
    await userEvent.type(screen.getByLabelText('New description pattern'), '*Bonus*');
    await userEvent.click(screen.getByRole('button', { name: 'Add' }));
    expect(mockUpdateFeed).toHaveBeenLastCalledWith('test-feed', {
      descriptionSkipPatterns: ['*Preview*', '*Bonus*'],
    });
  });
});

describe('FeedSettingsPanel source URL row (#484)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('renders the source URL with a copy button in read mode', () => {
    renderPanel(makeFeed());
    expect(screen.getByText('https://example.com/feed.xml')).toBeDefined();
    expect(screen.getByRole('button', { name: 'Copy source URL' })).toBeDefined();
  });

  it('names the source URL input in edit mode', async () => {
    renderPanel(makeFeed());
    await userEvent.click(screen.getByRole('button', { name: 'Edit' }));
    expect(screen.getByRole('textbox', { name: 'Source feed URL' })).toBeDefined();
  });

  it('saving a changed URL calls updateFeed with sourceUrl', async () => {
    renderPanel(makeFeed());
    await userEvent.click(screen.getByRole('button', { name: 'Edit' }));
    const input = screen.getByPlaceholderText('https://example.com/feed.xml');
    await userEvent.clear(input);
    await userEvent.type(input, 'https://example.com/new-feed.xml');
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', {
      sourceUrl: 'https://example.com/new-feed.xml',
    });
  });

  it('saving an unchanged URL exits edit mode without calling updateFeed', async () => {
    renderPanel(makeFeed());
    await userEvent.click(screen.getByRole('button', { name: 'Edit' }));
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(mockUpdateFeed).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull();
  });

  it('saving an empty URL shows an inline error without calling updateFeed', async () => {
    renderPanel(makeFeed());
    await userEvent.click(screen.getByRole('button', { name: 'Edit' }));
    await userEvent.clear(screen.getByPlaceholderText('https://example.com/feed.xml'));
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(mockUpdateFeed).not.toHaveBeenCalled();
    expect(screen.getByText('Source URL cannot be empty.')).toBeDefined();
  });

  it('a rejected save surfaces the backend message and stays in edit mode', async () => {
    mockUpdateFeed.mockRejectedValue(new Error('Could not fetch a valid RSS feed from this URL'));
    renderPanel(makeFeed());
    await userEvent.click(screen.getByRole('button', { name: 'Edit' }));
    const input = screen.getByPlaceholderText('https://example.com/feed.xml');
    await userEvent.clear(input);
    await userEvent.type(input, 'https://example.com/broken.xml');
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Could not fetch a valid RSS feed from this URL')).toBeDefined();
    expect(screen.getByRole('button', { name: 'Save' })).toBeDefined();
  });

  it('hides the Source feed row on the one-offs feed', () => {
    renderPanel(makeFeed({ feedType: 'youtube', youtubeSourceKind: 'oneoff' }));
    expect(screen.queryByText('Source feed')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Copy source URL' })).toBeNull();
  });

  it('hides the Edit button on Source feed for YouTube channel and playlist feeds', () => {
    renderPanel(makeFeed({ feedType: 'youtube', youtubeSourceKind: 'channel' }));
    expect(screen.getByText('Source feed')).toBeDefined();
    expect(screen.getByRole('button', { name: 'Copy source URL' })).toBeDefined();
    expect(screen.queryByRole('button', { name: 'Edit' })).toBeNull();
  });
});

describe('FeedSettingsPanel segment action overrides (#565)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({
      segmentCategoryActions: { value: { cross_promo: 'beep' } },
    });
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('describes what Mark does alongside Remove, Beep, and Keep', async () => {
    renderPanel(makeFeed());
    expect(await screen.findByText(
      'Mark leaves it and adds a skippable chapter.',
      { exact: false },
    )).toBeDefined();
  });

  it('selects Inherit, naming the global action, for an unoverridden category', async () => {
    renderPanel(makeFeed());
    const group = await screen.findByRole('radiogroup', { name: 'Cross-promo action' });
    await waitFor(() => {
      expect(within(group).getByRole('radio', { name: 'Inherit global (Beep)' }).getAttribute('aria-checked')).toBe('true');
    });
    expect(within(group).getByRole('radio', { name: 'Beep' }).getAttribute('aria-checked')).toBe('false');
    expect(within(group).getAllByRole('radio')).toHaveLength(5);
    expect(screen.queryByRole('button', { name: 'Clear' })).toBeNull();
  });

  it('shows a phone-only note naming the global action while Inheriting', async () => {
    renderPanel(makeFeed());
    const note = await screen.findByText('Following the global setting (currently Beep).');
    expect(note.className).toContain('sm:hidden');
  });

  it('choosing Inherit on an unoverridden category sends nothing', async () => {
    renderPanel(makeFeed());
    const group = await screen.findByRole('radiogroup', { name: 'Cross-promo action' });
    await userEvent.click(within(group).getByRole('radio', { name: /^Inherit/ }));
    expect(mockUpdateFeed).not.toHaveBeenCalled();
  });

  it('picking an action fires updateFeed with the full partial override map', async () => {
    renderPanel(makeFeed({ segmentCategoryActions: { sponsor: 'keep' } }));
    const group = await screen.findByRole('radiogroup', { name: 'Cross-promo action' });
    await userEvent.click(within(group).getByRole('radio', { name: 'Keep' }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', {
      segmentCategoryActions: { sponsor: 'keep', cross_promo: 'keep' },
    });
  });

  it('picking Mark saves it as the segment action override', async () => {
    renderPanel(makeFeed());
    const group = await screen.findByRole('radiogroup', { name: 'Sponsor action' });
    await userEvent.click(within(group).getByRole('radio', { name: 'Mark' }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', {
      segmentCategoryActions: { sponsor: 'mark' },
    });
  });

  it('clearing the only override sends segmentCategoryActions null', async () => {
    renderPanel(makeFeed({ segmentCategoryActions: { cross_promo: 'keep' } }));
    await screen.findByRole('radiogroup', { name: 'Cross-promo action' });
    const group = screen.getByRole('radiogroup', { name: 'Cross-promo action' });
    await userEvent.click(within(group).getByRole('radio', { name: /^Inherit/ }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { segmentCategoryActions: null });
  });

  it('clearing one of several overrides keeps the rest', async () => {
    renderPanel(makeFeed({ segmentCategoryActions: { sponsor: 'keep', cross_promo: 'beep' } }));
    await screen.findByRole('radiogroup', { name: 'Cross-promo action' });
    const group = screen.getByRole('radiogroup', { name: 'Sponsor action' });
    await userEvent.click(within(group).getByRole('radio', { name: /^Inherit/ }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', {
      segmentCategoryActions: { cross_promo: 'beep' },
    });
  });

  it('two rapid sequential edits compose into the second PATCH payload', async () => {
    // The payload must come from a synchronous local source of truth: the `feed` prop never changes across
    // these clicks, so reading it would drop the first edit (the backend replaces the override map).
    renderPanel(makeFeed());

    const sponsorGroup = await screen.findByRole('radiogroup', { name: 'Sponsor action' });
    await userEvent.click(within(sponsorGroup).getByRole('radio', { name: 'Keep' }));
    expect(mockUpdateFeed).toHaveBeenNthCalledWith(1, 'test-feed', {
      segmentCategoryActions: { sponsor: 'keep' },
    });

    const crossPromoGroup = screen.getByRole('radiogroup', { name: 'Cross-promo action' });
    await userEvent.click(within(crossPromoGroup).getByRole('radio', { name: 'Beep' }));
    expect(mockUpdateFeed).toHaveBeenNthCalledWith(2, 'test-feed', {
      segmentCategoryActions: { sponsor: 'keep', cross_promo: 'beep' },
    });
  });

  it('a failed edit does not leak into the next edit\'s PATCH payload', async () => {
    // Without onError's immediate reseed, a rejected PATCH leaves the failed edit in segmentOverrides and
    // a second edit before the refetch resends it; the `feed` prop never changes here to refetch it.
    mockUpdateFeed.mockRejectedValueOnce(new Error('Network error'));
    mockUpdateFeed.mockResolvedValueOnce(makeFeed());
    renderPanel(makeFeed());

    const sponsorGroup = await screen.findByRole('radiogroup', { name: 'Sponsor action' });
    await userEvent.click(within(sponsorGroup).getByRole('radio', { name: 'Keep' }));
    expect(mockUpdateFeed).toHaveBeenNthCalledWith(1, 'test-feed', {
      segmentCategoryActions: { sponsor: 'keep' },
    });

    // Wait for the rejection to surface before firing the second edit.
    await screen.findByText('Network error');

    const crossPromoGroup = screen.getByRole('radiogroup', { name: 'Cross-promo action' });
    await userEvent.click(within(crossPromoGroup).getByRole('radio', { name: 'Beep' }));
    expect(mockUpdateFeed).toHaveBeenNthCalledWith(2, 'test-feed', {
      segmentCategoryActions: { cross_promo: 'beep' },
    });

    // The successful second edit clears the stale error.
    await waitFor(() => {
      expect(screen.queryByText('Network error')).toBeNull();
    });
  });

  it('a later failed edit does not erase an earlier successful edit (Lens B)', async () => {
    // Reseeding from the `feed` prop on error would restore a stale prop (it lags a just-succeeded edit
    // until refetch) and erase A; the fix rolls back to the per-edit snapshot taken before B.
    mockUpdateFeed.mockResolvedValueOnce(makeFeed());
    mockUpdateFeed.mockRejectedValueOnce(new Error('Network error'));
    mockUpdateFeed.mockResolvedValueOnce(makeFeed());
    renderPanel(makeFeed());

    // Edit A: sponsor -> keep. Succeeds.
    const sponsorGroup = await screen.findByRole('radiogroup', { name: 'Sponsor action' });
    await userEvent.click(within(sponsorGroup).getByRole('radio', { name: 'Keep' }));
    expect(mockUpdateFeed).toHaveBeenNthCalledWith(1, 'test-feed', {
      segmentCategoryActions: { sponsor: 'keep' },
    });
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledTimes(1));

    // Edit B: cross_promo -> beep. Its payload correctly carries A. Fails.
    const crossPromoGroup = screen.getByRole('radiogroup', { name: 'Cross-promo action' });
    await userEvent.click(within(crossPromoGroup).getByRole('radio', { name: 'Beep' }));
    expect(mockUpdateFeed).toHaveBeenNthCalledWith(2, 'test-feed', {
      segmentCategoryActions: { sponsor: 'keep', cross_promo: 'beep' },
    });
    await screen.findByText('Network error');

    // A must still be reflected in the UI: Sponsor still shows Keep
    // selected, with a live override (Inherit not checked).
    expect(within(sponsorGroup).getByRole('radio', { name: 'Keep' }).getAttribute('aria-checked')).toBe('true');
    expect(within(sponsorGroup).getByRole('radio', { name: /^Inherit/ }).getAttribute('aria-checked')).toBe('false');

    // B must have rolled back: Cross-promo has no override of its own, so Inherit is checked again.
    expect(within(crossPromoGroup).getByRole('radio', { name: /^Inherit/ }).getAttribute('aria-checked')).toBe('true');

    // Edit C: a third edit's PATCH body must still carry A, not just C.
    const selfPromoGroup = screen.getByRole('radiogroup', { name: 'Self-promo action' });
    await userEvent.click(within(selfPromoGroup).getByRole('radio', { name: 'Beep' }));
    expect(mockUpdateFeed).toHaveBeenNthCalledWith(3, 'test-feed', {
      segmentCategoryActions: { sponsor: 'keep', self_promo: 'beep' },
    });
  });

  it('keeps the segment boxes identical with and without an override', async () => {
    renderPanel(makeFeed({ segmentCategoryActions: { self_promo: 'remove' } }));
    const overridden = await screen.findByRole('radiogroup', { name: 'Self-promo action' });
    const inherited = screen.getByRole('radiogroup', { name: 'Sponsor action' });
    await waitFor(() => expect(within(inherited).getByRole('radio', { name: /^Inherit/ }).getAttribute('aria-checked')).toBe('true'));
    expect(overridden.className).toBe(inherited.className);
    // Selection moves between segments (font weight and color follow it); every class that sizes the box must match.
    const boxClasses = (el: Element) => el.className.split(/\s+/)
      .filter((c) => /^(p[xy]?-|text-(xs|sm|base)$|border|min-w-|w-|h-)/.test(c));
    const radioClasses = (group: HTMLElement) => within(group).getAllByRole('radio').map(boxClasses);
    expect(radioClasses(overridden)).toEqual(radioClasses(inherited));
  });
});

describe('FeedSettingsPanel segment action override rows', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({
      segmentCategoryActions: { value: {} },
      segmentOverrideActions: { value: { known_pattern: 'remove', inserted_ad: 'category' } },
    });
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('renders both rows under Overrides, inheriting and naming the global choice', async () => {
    renderPanel(makeFeed());
    expect(await screen.findByRole('heading', { name: 'Overrides' })).toBeDefined();
    const known = await screen.findByRole('radiogroup', { name: 'Known ad patterns action' });
    const inserted = screen.getByRole('radiogroup', { name: 'Inserted ads action' });
    await waitFor(() => {
      expect(within(known).getByRole('radio', { name: 'Inherit global (Remove)' }).getAttribute('aria-checked')).toBe('true');
    });
    expect(within(inserted).getByRole('radio', { name: 'Inherit global (Category)' }).getAttribute('aria-checked')).toBe('true');
    expect(within(known).getAllByRole('radio').map((r) => r.getAttribute('aria-label') ?? r.textContent)).toEqual(
      ['Inherit global (Remove)', 'Use category action', 'Remove', 'Beep', 'Mark', 'Keep']);
  });

  it('shows a stored per-feed override as selected', async () => {
    renderPanel(makeFeed({ segmentOverrideActions: { known_pattern: 'mark' } }));
    const known = await screen.findByRole('radiogroup', { name: 'Known ad patterns action' });
    expect(within(known).getByRole('radio', { name: 'Mark' }).getAttribute('aria-checked')).toBe('true');
  });

  it.each([
    {
      title: 'picking a choice sends the full per-feed override map',
      stored: { known_pattern: 'mark' } as const,
      group: 'Inserted ads action',
      radio: 'Beep',
      sent: { known_pattern: 'mark', inserted_ad: 'beep' },
    },
    {
      title: 'Use category action is stored as category',
      stored: undefined,
      group: 'Known ad patterns action',
      radio: 'Use category action',
      sent: { known_pattern: 'category' },
    },
  ])('$title', async ({ stored, group, radio, sent }) => {
    renderPanel(makeFeed(stored ? { segmentOverrideActions: stored } : undefined));
    const row = await screen.findByRole('radiogroup', { name: group });
    await userEvent.click(within(row).getByRole('radio', { name: radio }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { segmentOverrideActions: sent });
  });

  it('clearing the only override row sends null and leaves the category map alone', async () => {
    renderPanel(makeFeed({ segmentCategoryActions: { sponsor: 'mark' }, segmentOverrideActions: { inserted_ad: 'keep' } }));
    const inserted = await screen.findByRole('radiogroup', { name: 'Inserted ads action' });
    await userEvent.click(within(inserted).getByRole('radio', { name: /^Inherit/ }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { segmentOverrideActions: null });
  });

  it('choosing Inherit on a row without an override sends nothing', async () => {
    renderPanel(makeFeed());
    const known = await screen.findByRole('radiogroup', { name: 'Known ad patterns action' });
    await userEvent.click(within(known).getByRole('radio', { name: /^Inherit/ }));
    expect(mockUpdateFeed).not.toHaveBeenCalled();
  });

  it('restores the previous choice and shows the error when the save fails', async () => {
    mockUpdateFeed.mockRejectedValueOnce(new Error('segmentOverrideActions: rejected'));
    renderPanel(makeFeed({ segmentOverrideActions: { known_pattern: 'mark' } }));
    const known = await screen.findByRole('radiogroup', { name: 'Known ad patterns action' });
    await userEvent.click(within(known).getByRole('radio', { name: 'Keep' }));
    expect(await screen.findByText('segmentOverrideActions: rejected')).toBeDefined();
    expect(within(known).getByRole('radio', { name: 'Mark' }).getAttribute('aria-checked')).toBe('true');
  });
});

describe('FeedSettingsPanel show-segments tri-state control (#565)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('selects Inherit by default and shows the effective global value', async () => {
    mockGetSettings.mockResolvedValue({ detectShowSegments: { value: false, isDefault: true } });
    renderPanel(makeFeed());

    const group = screen.getByRole('radiogroup', { name: 'Show segments' });
    await waitFor(() => {
      expect(within(group).getByRole('radio', { name: 'Inherit' }).getAttribute('aria-checked')).toBe('true');
    });
    expect(await within(group.parentElement as HTMLElement).findByText('Following the global setting (currently off).')).toBeDefined();
  });

  it('reflects a global default of on in the helper text', async () => {
    mockGetSettings.mockResolvedValue({ detectShowSegments: { value: true, isDefault: false } });
    renderPanel(makeFeed());

    await waitFor(() => {
      expect(within(screen.getByRole('radiogroup', { name: 'Show segments' }).parentElement as HTMLElement).getByText('Following the global setting (currently on).')).toBeDefined();
    });
  });

  it('selecting On fires updateFeed with detectShowSegments true', async () => {
    renderPanel(makeFeed());
    const group = screen.getByRole('radiogroup', { name: 'Show segments' });
    await userEvent.click(within(group).getByRole('radio', { name: 'On' }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { detectShowSegments: true });
  });

  it('selecting Off fires updateFeed with detectShowSegments false', async () => {
    renderPanel(makeFeed());
    const group = screen.getByRole('radiogroup', { name: 'Show segments' });
    await userEvent.click(within(group).getByRole('radio', { name: 'Off' }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { detectShowSegments: false });
  });

  it('explicit true: selects On and hides the helper text', () => {
    renderPanel(makeFeed({ detectShowSegments: true }));

    const group = screen.getByRole('radiogroup', { name: 'Show segments' });
    expect(within(group).getByRole('radio', { name: 'On' }).getAttribute('aria-checked')).toBe('true');
    expect(within(group.parentElement as HTMLElement).queryByText(/Following the global setting/)).toBeNull();
  });

  it('selecting Inherit fires updateFeed with detectShowSegments null', async () => {
    renderPanel(makeFeed({ detectShowSegments: true }));

    const group = screen.getByRole('radiogroup', { name: 'Show segments' });
    await userEvent.click(within(group).getByRole('radio', { name: 'Inherit' }));

    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { detectShowSegments: null });
  });
});

describe('FeedSettingsPanel short-asks tri-state control', () => {
  const NAME = 'Detect short host asks and sponsor thanks';

  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('selects Inherit by default and shows the effective global value', async () => {
    mockGetSettings.mockResolvedValue({ snipShortAsks: { value: true, isDefault: false } });
    renderPanel(makeFeed());

    const group = screen.getByRole('radiogroup', { name: NAME });
    await waitFor(() => {
      expect(within(group).getByRole('radio', { name: 'Inherit' }).getAttribute('aria-checked')).toBe('true');
    });
    expect(await within(group.parentElement as HTMLElement).findByText('Following the global setting (currently on).')).toBeDefined();
  });

  it('selecting On fires updateFeed with snipShortAsks true', async () => {
    renderPanel(makeFeed());
    await userEvent.click(within(screen.getByRole('radiogroup', { name: NAME })).getByRole('radio', { name: 'On' }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { snipShortAsks: true });
  });

  it('selecting Off fires updateFeed with snipShortAsks false', async () => {
    renderPanel(makeFeed());
    await userEvent.click(within(screen.getByRole('radiogroup', { name: NAME })).getByRole('radio', { name: 'Off' }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { snipShortAsks: false });
  });

  it('explicit true selects On; Inherit fires null', async () => {
    renderPanel(makeFeed({ snipShortAsks: true }));
    const group = screen.getByRole('radiogroup', { name: NAME });
    expect(within(group).getByRole('radio', { name: 'On' }).getAttribute('aria-checked')).toBe('true');
    await userEvent.click(await within(group).findByRole('radio', { name: 'Inherit' }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { snipShortAsks: null });
  });

  it('does not claim a global state while settings are still loading', async () => {
    let resolve: (v: unknown) => void = () => {};
    mockGetSettings.mockReturnValue(new Promise((r) => { resolve = r; }));
    renderPanel(makeFeed());
    const group = screen.getByRole('radiogroup', { name: NAME });
    const holder = group.parentElement as HTMLElement;
    expect(within(holder).getByText('Following the global setting.')).toBeDefined();
    expect(within(holder).queryByText(/currently/)).toBeNull();
    resolve({ snipShortAsks: { value: true, isDefault: false } });
    await within(holder).findByText('Following the global setting (currently on).');
  });
});

describe('FeedSettingsPanel hold-for-review tri-state control', () => {
  const NAME = 'Hold uncertain detections for review';

  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('selects Inherit by default and shows the effective global value', async () => {
    mockGetSettings.mockResolvedValue({ holdForReview: { value: true, isDefault: false } });
    renderPanel(makeFeed());
    const group = screen.getByRole('radiogroup', { name: NAME });
    expect(within(group).getByRole('radio', { name: 'Inherit' }).getAttribute('aria-checked')).toBe('true');
    expect(await within(group.parentElement as HTMLElement).findByText('Following the global setting (currently on).')).toBeDefined();
  });

  it('falls back to the settings defaults for the effective global value', async () => {
    mockGetSettings.mockResolvedValue({ defaults: { holdForReview: true } });
    renderPanel(makeFeed());
    const group = screen.getByRole('radiogroup', { name: NAME });
    expect(await within(group.parentElement as HTMLElement).findByText('Following the global setting (currently on).')).toBeDefined();
  });

  it('selecting On fires updateFeed with holdForReview true', async () => {
    renderPanel(makeFeed());
    await userEvent.click(within(screen.getByRole('radiogroup', { name: NAME })).getByRole('radio', { name: 'On' }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { holdForReview: true });
  });

  it('selecting Off fires updateFeed with holdForReview false', async () => {
    renderPanel(makeFeed());
    await userEvent.click(within(screen.getByRole('radiogroup', { name: NAME })).getByRole('radio', { name: 'Off' }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { holdForReview: false });
  });

  it('explicit false selects Off; Inherit fires null', async () => {
    renderPanel(makeFeed({ holdForReview: false }));
    const group = screen.getByRole('radiogroup', { name: NAME });
    expect(within(group).getByRole('radio', { name: 'Off' }).getAttribute('aria-checked')).toBe('true');
    await userEvent.click(within(group).getByRole('radio', { name: 'Inherit' }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { holdForReview: null });
  });
});

describe('FeedSettingsPanel episode GUIDs toggle (#598)', () => {
  const TOGGLE_NAME = 'Serve MinusPod episode IDs';

  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('renders off when ownEpisodeGuids is unset', () => {
    renderPanel(makeFeed());
    const toggle = screen.getByRole('switch', { name: TOGGLE_NAME });
    expect(toggle.getAttribute('aria-checked')).toBe('false');
  });

  it('renders on when ownEpisodeGuids is true', () => {
    renderPanel(makeFeed({ ownEpisodeGuids: true }));
    const toggle = screen.getByRole('switch', { name: TOGGLE_NAME });
    expect(toggle.getAttribute('aria-checked')).toBe('true');
  });

  it('enabling fires updateFeed with ownEpisodeGuids true', async () => {
    renderPanel(makeFeed());
    await userEvent.click(screen.getByRole('switch', { name: TOGGLE_NAME }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { ownEpisodeGuids: true });
  });

  it('disabling fires ownEpisodeGuids false', async () => {
    renderPanel(makeFeed({ ownEpisodeGuids: true }));
    await userEvent.click(screen.getByRole('switch', { name: TOGGLE_NAME }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { ownEpisodeGuids: false });
  });
});

describe('FeedSettingsPanel chapters from show notes toggle', () => {
  const TOGGLE_NAME = 'Chapters from show notes';

  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('renders on when showNotesChapters is unset', () => {
    renderPanel(makeFeed());
    const toggle = screen.getByRole('switch', { name: TOGGLE_NAME });
    expect(toggle.getAttribute('aria-checked')).toBe('true');
  });

  it('turning it off fires updateFeed with showNotesChapters false', async () => {
    renderPanel(makeFeed({ showNotesChapters: true }));
    await userEvent.click(screen.getByRole('switch', { name: TOGGLE_NAME }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { showNotesChapters: false });
  });

  it('turning it on fires updateFeed with showNotesChapters true', async () => {
    renderPanel(makeFeed({ showNotesChapters: false }));
    const toggle = screen.getByRole('switch', { name: TOGGLE_NAME });
    expect(toggle.getAttribute('aria-checked')).toBe('false');
    await userEvent.click(toggle);
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { showNotesChapters: true });
  });
});

describe('FeedSettingsPanel skip verification toggle (#599)', () => {
  const TOGGLE_NAME = 'Verification pass';

  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('renders Inherit when skipSecondPass is unset', () => {
    renderPanel(makeFeed());
    const select = screen.getByRole('combobox', { name: TOGGLE_NAME }) as HTMLSelectElement;
    expect(select.value).toBe('inherit');
  });

  it('renders on when skipSecondPass is true', () => {
    renderPanel(makeFeed({ skipSecondPass: true }));
    const select = screen.getByRole('combobox', { name: TOGGLE_NAME }) as HTMLSelectElement;
    expect(select.value).toBe('skip');
  });

  it('enabling fires updateFeed with skipSecondPass true', async () => {
    renderPanel(makeFeed());
    await userEvent.selectOptions(screen.getByRole('combobox', { name: TOGGLE_NAME }), 'skip');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { skipSecondPass: true });
  });

  it('disabling fires skipSecondPass false', async () => {
    renderPanel(makeFeed({ skipSecondPass: true }));
    await userEvent.selectOptions(screen.getByRole('combobox', { name: TOGGLE_NAME }), 'run');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { skipSecondPass: false });
  });

  it('is checked and disabled under cue_only, with a forced-on note', async () => {
    renderPanel(makeFeed({ processingMode: 'cue_only' }));
    const toggle = screen.getByRole('combobox', { name: TOGGLE_NAME });
    expect((toggle as HTMLSelectElement).value).toBe('skip');
    expect(screen.getByText('Verification is skipped in cue-only mode.')).toBeDefined();
    // Disabled: a click must not fire a PATCH.
    await userEvent.click(toggle);
    expect(mockUpdateFeed).not.toHaveBeenCalled();
  });
});

describe('FeedSettingsPanel upstream transcript select', () => {
  const NAME = 'Compare with the publisher transcript';

  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({ transcriptDifferentialEnabled: { value: false, isDefault: false } });
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('renders Inherit with the global value when unset', async () => {
    renderPanel(makeFeed());
    const select = screen.getByRole('combobox', { name: NAME }) as HTMLSelectElement;
    expect(select.value).toBe('inherit');
    expect(await screen.findByRole('option', { name: 'Inherit global (Off)' })).toBeDefined();
  });

  it('renders on and off from the feed value', () => {
    renderPanel(makeFeed({ transcriptDifferential: false }));
    expect((screen.getByRole('combobox', { name: NAME }) as HTMLSelectElement).value).toBe('off');
  });

  it.each([
    ['on', true],
    ['off', false],
  ] as const)('choosing %s sends transcriptDifferential %s', async (option, value) => {
    renderPanel(makeFeed());
    await userEvent.selectOptions(screen.getByRole('combobox', { name: NAME }), option);
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { transcriptDifferential: value });
  });

  it('choosing inherit sends null', async () => {
    renderPanel(makeFeed({ transcriptDifferential: true }));
    await userEvent.selectOptions(screen.getByRole('combobox', { name: NAME }), 'inherit');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { transcriptDifferential: null });
  });

  it('is absent on a local feed', () => {
    renderPanel(makeFeed({ feedType: 'local' }));
    expect(screen.queryByRole('combobox', { name: NAME })).toBeNull();
  });
});

describe('FeedSettingsPanel cue-only mode controls', () => {
  const PROCESSING_SELECT_NAME = /processing mode/i;

  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockResolvedValue(makeFeed());
    mockListCueTemplates.mockResolvedValue([]);
  });

  it('disables the cue_only option when no qualifying templates exist', async () => {
    renderPanel(makeFeed());
    await waitFor(() => expect(mockListCueTemplates).toHaveBeenCalledWith('test-feed'));
    const option = await screen.findByRole('option', { name: /cue-only/i }) as HTMLOptionElement;
    expect(option.disabled).toBe(true);
  });

  it('enables the cue_only option once an enabled start and end template exist', async () => {
    mockListCueTemplates.mockResolvedValue([
      makeCueTemplate({ id: 1, cueType: 'ad_break_start', enabled: true }),
      makeCueTemplate({ id: 2, cueType: 'ad_break_end', enabled: true }),
    ]);
    renderPanel(makeFeed());
    const option = await screen.findByRole('option', { name: /cue-only/i }) as HTMLOptionElement;
    await waitFor(() => expect(option.disabled).toBe(false));
  });

  it('a disabled end template still leaves the option disabled', async () => {
    mockListCueTemplates.mockResolvedValue([
      makeCueTemplate({ id: 1, cueType: 'ad_break_start', enabled: true }),
      makeCueTemplate({ id: 2, cueType: 'ad_break_end', enabled: false }),
    ]);
    renderPanel(makeFeed());
    await waitFor(() => expect(mockListCueTemplates).toHaveBeenCalled());
    const option = await screen.findByRole('option', { name: /cue-only/i }) as HTMLOptionElement;
    expect(option.disabled).toBe(true);
  });

  it('choosing cue_only sends processingMode in the PATCH', async () => {
    mockListCueTemplates.mockResolvedValue([
      makeCueTemplate({ id: 1, cueType: 'ad_break_start', enabled: true }),
      makeCueTemplate({ id: 2, cueType: 'ad_break_end', enabled: true }),
    ]);
    renderPanel(makeFeed({ processingMode: 'standard' }));
    const option = await screen.findByRole('option', { name: /cue-only/i }) as HTMLOptionElement;
    await waitFor(() => expect(option.disabled).toBe(false));
    await userEvent.selectOptions(screen.getByLabelText(PROCESSING_SELECT_NAME), 'cue_only');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { processingMode: 'cue_only' });
  });

  it('does not render the safety select or transcription toggle outside cue_only', () => {
    renderPanel(makeFeed({ processingMode: 'standard' }));
    expect(screen.queryByLabelText(/cue-only safety/i)).toBeNull();
    expect(screen.queryByRole('switch', { name: 'Skip transcription' })).toBeNull();
  });

  it('renders the safety select and transcription toggle under cue_only', () => {
    renderPanel(makeFeed({ processingMode: 'cue_only' }));
    expect(screen.getByLabelText(/cue-only safety/i)).toBeDefined();
    expect(screen.getByRole('switch', { name: 'Skip transcription' })).toBeDefined();
  });

  it('the safety select defaults to hold_new and sends auto_cut on change', async () => {
    renderPanel(makeFeed({ processingMode: 'cue_only' }));
    const select = screen.getByLabelText(/cue-only safety/i) as HTMLSelectElement;
    expect(select.value).toBe('hold_new');
    await userEvent.selectOptions(select, 'auto_cut');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { cueOnlySafety: 'auto_cut' });
  });

  it('the transcription toggle sends skipTranscription true', async () => {
    renderPanel(makeFeed({ processingMode: 'cue_only' }));
    await userEvent.click(screen.getByRole('switch', { name: 'Skip transcription' }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { skipTranscription: true });
  });
});

describe('FeedSettingsPanel chapter trim transcription toggle', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockResolvedValue(makeFeed());
    mockListCueTemplates.mockResolvedValue([]);
  });

  const toggle = () => screen.queryAllByRole('switch', { name: 'Skip transcription' });

  it.each(['standard', 'keep_content'] as const)('shows one toggle in %s mode when a pattern is set', (mode) => {
    renderPanel(makeFeed({ processingMode: mode, descriptionTrimPattern: '*Donations*' }));
    expect(toggle()).toHaveLength(1);
    expect(screen.getByText(/matching chapter skip transcription and ad detection/i)).toBeDefined();
  });

  it.each(['skip_detection', 'passthrough'] as const)('hides the toggle in %s mode', (mode) => {
    renderPanel(makeFeed({ processingMode: mode, descriptionTrimPattern: '*Donations*' }));
    expect(toggle()).toHaveLength(0);
  });

  it('hides the toggle when no pattern is set', () => {
    renderPanel(makeFeed({ processingMode: 'standard', descriptionTrimPattern: null }));
    expect(toggle()).toHaveLength(0);
  });

  it('renders only the cue-only toggle under cue_only even with a pattern', () => {
    renderPanel(makeFeed({ processingMode: 'cue_only', descriptionTrimPattern: '*Donations*' }));
    expect(toggle()).toHaveLength(1);
  });

  it('sends skipTranscription true and reflects the saved value', async () => {
    const { unmount } = renderPanel(makeFeed({ processingMode: 'standard', descriptionTrimPattern: '*Donations*' }));
    await userEvent.click(toggle()[0]);
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { skipTranscription: true });
    unmount();
    renderPanel(makeFeed({
      processingMode: 'standard', descriptionTrimPattern: '*Donations*', skipTranscription: true,
    }));
    expect(toggle()[0].getAttribute('aria-checked')).toBe('true');
  });
});

describe('FeedSettingsPanel experimental labelling', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockResolvedValue(makeFeed());
    mockListCueTemplates.mockResolvedValue([]);
  });

  it('marks the cue_only preset experimental', async () => {
    renderPanel(makeFeed());
    const option = await screen.findByRole('option', { name: /cue-only/i });
    expect(option.textContent).toMatch(/experimental/i);
  });

  it('marks pair synthesis experimental, since it cuts on cue evidence alone', async () => {
    renderPanel(makeFeed());
    await waitFor(() => expect(screen.queryAllByText(/^Experimental$/).length).toBeGreaterThan(0));
  });

  it('saves the cut matched cue audio override as a tri-state', async () => {
    renderPanel(makeFeed());
    await screen.findByText('Cut matched cue audio');
    const select = screen.getByText('Cut matched cue audio').nextElementSibling!.querySelector('select')!;
    await userEvent.selectOptions(select, 'enable');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { cueCutMatchesOverride: true }));
    await userEvent.selectOptions(select, 'disable');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { cueCutMatchesOverride: false }));
  });

  it('shows the override badge when set', async () => {
    renderPanel(makeFeed({ cueCutMatchesOverride: false }));
    await screen.findByText('Cut matched cue audio');
    expect(screen.getByText('Override: off')).toBeDefined();
  });

  it('keeps the badge behind the control so the row stays aligned', async () => {
    // Every input in the cue tuning section shares one left edge. The badge
    // trails the hint, so nothing sits between the label and the select.
    renderPanel(makeFeed());
    await screen.findByText('Create ads from cue pairs');
    const badge = screen.getByText(/^Experimental$/);
    const column = badge.parentElement!;
    const select = column.querySelector('select');
    expect(select).not.toBeNull();
    expect(column.firstElementChild).toBe(select);
    expect(select!.compareDocumentPosition(badge)
      & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});

describe('FeedSettingsPanel re-render segments (#565)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
  });

  it('does nothing when the confirm dialog is dismissed', async () => {
    renderPanel(makeFeed());
    await userEvent.click(screen.getByRole('button', { name: 'Re-render episodes' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Cancel' }));
    expect(mockRerenderSegments).not.toHaveBeenCalled();
  });

  it('confirming posts the rerender request and shows the queued/skipped result', async () => {
    mockRerenderSegments.mockResolvedValue({ queued: 3, skipped: 1 });
    renderPanel(makeFeed());
    await userEvent.click(screen.getByRole('button', { name: 'Re-render episodes' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Re-render' }));
    expect(mockRerenderSegments).toHaveBeenCalledWith('test-feed');
    expect(await screen.findByText('3 episodes queued, 1 skipped.')).toBeDefined();
  });

  it('shows the backend error message when the request fails', async () => {
    mockRerenderSegments.mockRejectedValue(new Error('Feed not found'));
    renderPanel(makeFeed());
    await userEvent.click(screen.getByRole('button', { name: 'Re-render episodes' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Re-render' }));
    expect(await screen.findByText('Feed not found')).toBeDefined();
  });
});

describe('FeedSettingsPanel low ad yield action override', () => {
  const LOW_YIELD_SELECT_NAME = 'Low ad yield action';

  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({ lowAdYieldAction: { value: 'redetect' } });
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('falls back to the global option when the feed has no override', () => {
    renderPanel(makeFeed());
    const select = screen.getByRole('combobox', { name: LOW_YIELD_SELECT_NAME }) as HTMLSelectElement;
    expect(select.value).toBe('');
  });

  it('names the current global action in the fallback option', async () => {
    renderPanel(makeFeed());
    await waitFor(() => {
      const select = screen.getByRole('combobox', { name: LOW_YIELD_SELECT_NAME });
      expect(within(select).getByRole('option', { name: 'Use global (Redetect ads)' })).toBeTruthy();
    });
  });

  it('renders the feed override when set', () => {
    renderPanel(makeFeed({ lowAdYieldAction: 'full' }));
    const select = screen.getByRole('combobox', { name: LOW_YIELD_SELECT_NAME }) as HTMLSelectElement;
    expect(select.value).toBe('full');
  });

  it('selecting an action fires updateFeed with that action', async () => {
    renderPanel(makeFeed());
    await userEvent.selectOptions(
      screen.getByRole('combobox', { name: LOW_YIELD_SELECT_NAME }), 'reprocess');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { lowAdYieldAction: 'reprocess' });
  });

  it('choosing the global option clears the override', async () => {
    renderPanel(makeFeed({ lowAdYieldAction: 'full' }));
    await userEvent.selectOptions(
      screen.getByRole('combobox', { name: LOW_YIELD_SELECT_NAME }), '');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { lowAdYieldAction: null });
  });
});

describe('FeedSettingsPanel run log override', () => {
  const RUN_LOG_SELECT_NAME = 'Run log storage';

  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({ episodeLogRetentionDays: { value: 30 } });
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('falls back to the global option when the feed has no override', () => {
    renderPanel(makeFeed());
    const select = screen.getByRole('combobox', { name: RUN_LOG_SELECT_NAME }) as HTMLSelectElement;
    expect(select.value).toBe('');
  });

  it('says the global is off when retention is zero', async () => {
    mockGetSettings.mockResolvedValue({ episodeLogRetentionDays: { value: 0 } });
    renderPanel(makeFeed());
    await waitFor(() => {
      const select = screen.getByRole('combobox', { name: RUN_LOG_SELECT_NAME });
      expect(within(select).getByRole('option', { name: 'Use global (off)' })).toBeTruthy();
    });
  });

  it('renders the feed override when set', () => {
    renderPanel(makeFeed({ episodeLogs: 'off' }));
    const select = screen.getByRole('combobox', { name: RUN_LOG_SELECT_NAME }) as HTMLSelectElement;
    expect(select.value).toBe('off');
  });

  it('selecting a value fires updateFeed with it', async () => {
    renderPanel(makeFeed());
    await userEvent.selectOptions(
      screen.getByRole('combobox', { name: RUN_LOG_SELECT_NAME }), 'on');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { episodeLogs: 'on' });
  });

  it('choosing the global option clears the override', async () => {
    renderPanel(makeFeed({ episodeLogs: 'on' }));
    await userEvent.selectOptions(
      screen.getByRole('combobox', { name: RUN_LOG_SELECT_NAME }), '');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { episodeLogs: null });
  });
});

describe('FeedSettingsPanel splice check override', () => {
  const SELECT = 'Splice check';

  it('defaults to inheriting the global', () => {
    renderPanel(makeFeed());
    const select = screen.getByRole('combobox', { name: SELECT }) as HTMLSelectElement;
    expect(select.value).toBe('');
  });

  it('renders an explicit feed override', () => {
    renderPanel(makeFeed({ spliceVetoEnabled: false }));
    const select = screen.getByRole('combobox', { name: SELECT }) as HTMLSelectElement;
    expect(select.value).toBe('false');
  });

  it('turning the check off for the feed sends false, not null', async () => {
    renderPanel(makeFeed());
    await userEvent.selectOptions(
      screen.getByRole('combobox', { name: SELECT }), 'false');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { spliceVetoEnabled: false });
  });

  it('forcing the check on sends true', async () => {
    renderPanel(makeFeed({ spliceVetoEnabled: false }));
    await userEvent.selectOptions(
      screen.getByRole('combobox', { name: SELECT }), 'true');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { spliceVetoEnabled: true });
  });

  it('choosing the global option clears the override', async () => {
    renderPanel(makeFeed({ spliceVetoEnabled: true }));
    await userEvent.selectOptions(
      screen.getByRole('combobox', { name: SELECT }), '');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { spliceVetoEnabled: null });
  });

  it('the inherit option shows the global as on by default', async () => {
    mockGetSettings.mockResolvedValue({});
    renderPanel(makeFeed());
    const select = screen.getByRole('combobox', { name: SELECT });
    expect(await within(select).findByRole('option', { name: 'Use global (on)' })).toBeDefined();
  });

  it('the inherit option shows the global as off when it is off', async () => {
    mockGetSettings.mockResolvedValue({ spliceVetoEnabled: { value: false, isDefault: false } });
    renderPanel(makeFeed());
    const select = screen.getByRole('combobox', { name: SELECT });
    expect(await within(select).findByRole('option', { name: 'Use global (off)' })).toBeDefined();
  });
});

describe('FeedSettingsPanel retention overrides', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({ retentionDays: 30 });
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('shows the global window in the inherit option', async () => {
    renderPanel(makeFeed());
    expect(await screen.findByRole('option', { name: 'Use global (30 days)' })).toBeDefined();
  });

  it('archiving sends a zero override', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed());
    const select = await screen.findByLabelText('Retention');
    await user.selectOptions(select, 'archive');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith(
      'test-feed', expect.objectContaining({ retentionDaysOverride: 0 })));
  });

  it('marks an archived feed and hides the day field', async () => {
    renderPanel(makeFeed({ retentionDaysOverride: 0 }));
    expect(await screen.findByText('Archived')).toBeDefined();
    expect(screen.queryByLabelText('Retention days')).toBeNull();
  });

  it('shows the day field for a custom window', async () => {
    renderPanel(makeFeed({ retentionDaysOverride: 7 }));
    const days = await screen.findByLabelText('Retention days') as HTMLInputElement;
    expect(days.value).toBe('7');
  });

  it('returning to global clears the override', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed({ retentionDaysOverride: 7 }));
    const select = await screen.findByLabelText('Retention');
    await user.selectOptions(select, 'global');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith(
      'test-feed', expect.objectContaining({ retentionDaysOverride: null })));
  });

  it('discarding the original sends false', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed());
    const select = await screen.findByLabelText('Keep original audio');
    await user.selectOptions(select, 'off');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith(
      'test-feed', expect.objectContaining({ keepOriginalAudioOverride: false })));
  });

  it('badges an explicit keep-original override', async () => {
    renderPanel(makeFeed({ keepOriginalAudioOverride: false }));
    expect(await screen.findByText('Override: discarding')).toBeDefined();
  });

  it('leaves the keep-original badge off while inheriting', async () => {
    renderPanel(makeFeed());
    await screen.findByLabelText('Keep original audio');
    expect(screen.queryByText(/^Override: (keeping|discarding)$/)).toBeNull();
  });
});

describe('FeedSettingsPanel retention field commit safety', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({ retentionDays: 30 });
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('does not PATCH while typing; commits once on blur', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed({ retentionDaysOverride: 7 }));
    const days = await screen.findByLabelText('Retention days');

    await user.clear(days);
    await user.type(days, '365');
    // Retention is the one field where an intermediate value (3, 36)
    // deletes audio if a cleanup tick lands on it.
    expect(mockUpdateFeed).not.toHaveBeenCalled();

    await user.tab();
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledTimes(1));
    expect(mockUpdateFeed).toHaveBeenCalledWith(
      'test-feed', expect.objectContaining({ retentionDaysOverride: 365 }));
  });

  it('seeds Keep for with 30 days when the global window is disabled', async () => {
    const user = userEvent.setup();
    mockGetSettings.mockResolvedValue({ retentionDays: 0 });
    renderPanel(makeFeed());
    const select = await screen.findByLabelText('Retention');
    await user.selectOptions(select, 'custom');
    // Seeding from the global (0) would silently archive instead.
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith(
      'test-feed', expect.objectContaining({ retentionDaysOverride: 30 })));
  });
});

describe('FeedSettingsPanel feed cap', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('shows the uncapped hint and a 0-10000 range on a local feed', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed({ feedType: 'local' }));
    await user.click(await screen.findByRole('button', { name: 'Add network' }));

    const cap = screen.getByLabelText('Feed cap') as HTMLInputElement;
    expect(cap.min).toBe('0');
    expect(cap.max).toBe('10000');
    expect(screen.getByText('0 or empty serves every episode.')).toBeDefined();
  });

  it('sends maxEpisodes: 0 unclamped for a local feed', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed({ feedType: 'local' }));
    await user.click(await screen.findByRole('button', { name: 'Add network' }));

    const cap = screen.getByLabelText('Feed cap');
    await user.clear(cap);
    await user.type(cap, '0');
    await user.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith(
      'test-feed', expect.objectContaining({ maxEpisodes: 0 })));
  });

  it('keeps the 10-500 clamp and no uncapped hint on a subscribed feed', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed({ feedType: 'subscribed' }));
    await user.click(await screen.findByRole('button', { name: 'Add network' }));

    const cap = screen.getByLabelText('Feed cap') as HTMLInputElement;
    expect(cap.min).toBe('10');
    expect(cap.max).toBe('500');
    expect(screen.queryByText('0 or empty serves every episode.')).toBeNull();

    await user.clear(cap);
    await user.type(cap, '5');
    await user.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith(
      'test-feed', expect.objectContaining({ maxEpisodes: 10 })));
  });
});

describe('FeedSettingsPanel detection notes', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('disables Save until the draft differs from the saved value', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed({ detectionNotes: 'Keep the news roundup.' }));
    const box = screen.getByLabelText('Detection notes') as HTMLTextAreaElement;
    const save = screen.getByRole('button', { name: 'Save detection notes' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    await user.type(box, ' Plus this.');
    expect(save.disabled).toBe(false);
  });

  it('a trailing-space-only edit stays clean; Save stays disabled', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed({ detectionNotes: 'abc' }));
    const box = screen.getByLabelText('Detection notes');
    const save = screen.getByRole('button', { name: 'Save detection notes' }) as HTMLButtonElement;
    await user.type(box, ' ');
    expect(save.disabled).toBe(true);
  });

  it('starts with Save disabled for a feed with no notes and an empty textarea', () => {
    renderPanel(makeFeed({ detectionNotes: null }));
    const save = screen.getByRole('button', { name: 'Save detection notes' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
  });

  it('blur alone writes nothing', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed({ detectionNotes: null }));
    const box = screen.getByLabelText('Detection notes');
    await user.type(box, 'Intro has three parts.');
    await user.tab();
    expect(mockUpdateFeed).not.toHaveBeenCalled();
  });

  it('Save writes detectionNotes and shows the saved confirmation', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed({ detectionNotes: null }));
    const box = screen.getByLabelText('Detection notes');
    await user.type(box, 'Intro has three parts.');
    await user.click(screen.getByRole('button', { name: 'Save detection notes' }));
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith(
      'test-feed', expect.objectContaining({ detectionNotes: 'Intro has three parts.' })));
    expect(await screen.findByText('Saved')).toBeDefined();
  });

  it('Clear empties the field locally, then Save commits null', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed({ detectionNotes: 'Old note.' }));
    const box = screen.getByLabelText('Detection notes') as HTMLTextAreaElement;
    await user.click(screen.getByRole('button', { name: 'Clear detection notes' }));
    expect(box.value).toBe('');
    expect(mockUpdateFeed).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Save detection notes' }));
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith(
      'test-feed', expect.objectContaining({ detectionNotes: null })));
  });

  it('a rejected save shows an error and leaves the draft intact', async () => {
    mockUpdateFeed.mockRejectedValueOnce(new Error('Detection notes could not be saved'));
    const user = userEvent.setup();
    renderPanel(makeFeed({ detectionNotes: null }));
    const box = screen.getByLabelText('Detection notes') as HTMLTextAreaElement;
    await user.type(box, 'Intro has three parts.');
    await user.click(screen.getByRole('button', { name: 'Save detection notes' }));
    expect(await screen.findByText('Detection notes could not be saved')).toBeDefined();
    expect(box.value).toBe('Intro has three parts.');
  });

  it('a background refetch does not clobber an unsaved draft', async () => {
    const user = userEvent.setup();
    const original = makeFeed({ detectionNotes: 'Old note.' });
    const { rerenderWithFeed } = renderPanel(original);
    const box = screen.getByLabelText('Detection notes') as HTMLTextAreaElement;
    await user.type(box, ' Plus this.');
    expect(box.value).toBe('Old note. Plus this.');

    // A new feed object with the same content, as a refetch would produce
    // after staleTime elapses or another field's save invalidates the query.
    rerenderWithFeed(makeFeed({ detectionNotes: 'Old note.' }));

    expect(box.value).toBe('Old note. Plus this.');
    expect((screen.getByRole('button', { name: 'Save detection notes' }) as HTMLButtonElement).disabled)
      .toBe(false);
  });

  it('a background refetch reseeds the draft once it is no longer dirty', () => {
    const original = makeFeed({ detectionNotes: 'Old note.' });
    const { rerenderWithFeed } = renderPanel(original);
    const box = screen.getByLabelText('Detection notes') as HTMLTextAreaElement;
    expect(box.value).toBe('Old note.');

    // Not dirty (matches the saved value): a refetch reflecting a change
    // made elsewhere (or by this same save) is free to reseed.
    rerenderWithFeed(makeFeed({ detectionNotes: 'Edited elsewhere.' }));

    expect(box.value).toBe('Edited elsewhere.');
  });

  it('clears a stale save error as soon as the user edits again', async () => {
    mockUpdateFeed.mockRejectedValueOnce(new Error('Detection notes could not be saved'));
    const user = userEvent.setup();
    renderPanel(makeFeed({ detectionNotes: null }));
    const box = screen.getByLabelText('Detection notes');
    await user.type(box, 'Intro has three parts.');
    await user.click(screen.getByRole('button', { name: 'Save detection notes' }));
    expect(await screen.findByText('Detection notes could not be saved')).toBeDefined();

    await user.type(box, ' More.');
    expect(screen.queryByText('Detection notes could not be saved')).toBeNull();
  });
});

describe('FeedSettingsPanel draft protection for non-notes fields', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({ retentionDays: 30 });
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('an unsaved retention edit survives a background refetch and still commits on blur', async () => {
    const user = userEvent.setup();
    const { rerenderWithFeed } = renderPanel(makeFeed({ retentionDaysOverride: 7 }));
    const days = await screen.findByLabelText('Retention days');

    await user.clear(days);
    await user.type(days, '45');

    // Same content as the initial feed, a fresh object as a background
    // refetch (staleTime elapsing, or another field's save) would produce.
    rerenderWithFeed(makeFeed({ retentionDaysOverride: 7 }));

    await user.tab();
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith(
      'test-feed', expect.objectContaining({ retentionDaysOverride: 45 })));
  });

  it('a clean retention field resyncs to a new server value on refetch', async () => {
    const { rerenderWithFeed } = renderPanel(makeFeed({ retentionDaysOverride: 7 }));
    expect((await screen.findByLabelText('Retention days') as HTMLInputElement).value).toBe('7');

    rerenderWithFeed(makeFeed({ retentionDaysOverride: 45 }));

    await waitFor(() => expect(
      (screen.getByLabelText('Retention days') as HTMLInputElement).value).toBe('45'));
  });

  it('an unsaved pair-min-break edit survives a background refetch and still commits on blur', async () => {
    const user = userEvent.setup();
    const { rerenderWithFeed } = renderPanel(makeFeed({ cuePairMinBreakOverride: 20 }));
    const field = screen.getByLabelText('Pair min break');

    await user.clear(field);
    await user.type(field, '99');

    rerenderWithFeed(makeFeed({ cuePairMinBreakOverride: 20 }));

    await user.tab();
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith(
      'test-feed', expect.objectContaining({ cuePairMinBreakOverride: 99 })));
  });

  it('a clean pair-min-break field resyncs to a new server value on refetch', async () => {
    const { rerenderWithFeed } = renderPanel(makeFeed({ cuePairMinBreakOverride: 20 }));
    expect((screen.getByLabelText('Pair min break') as HTMLInputElement).value).toBe('20');

    rerenderWithFeed(makeFeed({ cuePairMinBreakOverride: 50 }));

    await waitFor(() => expect(
      (screen.getByLabelText('Pair min break') as HTMLInputElement).value).toBe('50'));
  });
});

describe.each([
  { label: 'chapters in description', name: 'Chapters in descriptions', field: 'chaptersInNotes' },
  { label: 'review links', name: 'Review links in descriptions', field: 'reviewLinksInNotes' },
  { label: 'processing summary', name: 'Processing summary in descriptions', field: 'processingSummaryInNotes' },
])('FeedSettingsPanel $label control', ({ name, field }) => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('renders the global default when unset', () => {
    renderPanel(makeFeed());
    expect((screen.getByRole('combobox', { name }) as HTMLSelectElement).value).toBe('');
  });

  it('selecting On fires updateFeed with the override on', async () => {
    renderPanel(makeFeed());
    await userEvent.selectOptions(screen.getByRole('combobox', { name }), 'on');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { [field]: 'on' });
  });

  it('selecting the default clears the override', async () => {
    renderPanel(makeFeed({ [field]: 'off' }));
    await userEvent.selectOptions(screen.getByRole('combobox', { name }), '');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { [field]: null });
  });
});

describe('FeedSettingsPanel publisher assets control', () => {
  const name = 'Use publisher transcript and chapters';

  beforeEach(() => {
    vi.clearAllMocks();
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it.each(['standard', 'keep_content', 'passthrough', 'cue_only'] as const)('is hidden in %s mode', (mode) => {
    renderPanel(makeFeed({ processingMode: mode }));
    expect(screen.queryByRole('combobox', { name })).toBeNull();
  });

  it('shows the global default in Skip ad detection mode', () => {
    renderPanel(makeFeed({ processingMode: 'skip_detection' }));
    expect((screen.getByRole('combobox', { name }) as HTMLSelectElement).value).toBe('');
  });

  it('selecting On fires updateFeed with the override on', async () => {
    renderPanel(makeFeed({ processingMode: 'skip_detection' }));
    await userEvent.selectOptions(screen.getByRole('combobox', { name }), 'on');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { usePublisherAssets: 'on' });
  });

  it('selecting the default clears the override', async () => {
    renderPanel(makeFeed({ processingMode: 'skip_detection', usePublisherAssets: 'off' }));
    await userEvent.selectOptions(screen.getByRole('combobox', { name }), '');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { usePublisherAssets: null });
  });
});

describe('FeedSettingsPanel chapters controls', () => {
  it('has no per-feed ad chapters enable or category controls', () => {
    renderPanel(makeFeed());
    expect(screen.queryByRole('combobox', { name: 'Ad chapters' })).toBeNull();
    expect(screen.queryByRole('checkbox', { name: 'Use global categories' })).toBeNull();
    expect(screen.queryByRole('checkbox', { name: 'Sponsor' })).toBeNull();
  });
});

describe('Feed duration filters', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('displays minutes and saves both nullable limits in seconds', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed({ minDurationSeconds: 60, maxDurationSeconds: 180 }));
    const minimum = screen.getByRole('spinbutton', { name: 'Minimum (minutes)' });
    const maximum = screen.getByRole('spinbutton', { name: 'Maximum (minutes)' });
    expect(minimum).toHaveProperty('value', '1');
    expect(maximum).toHaveProperty('value', '3');
    await user.clear(minimum);
    await user.type(minimum, '2.5');
    await user.clear(maximum);
    await user.click(screen.getByRole('button', { name: 'Save duration limits' }));
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', {
      minDurationSeconds: 150, maxDurationSeconds: null,
    }));
  });

  it('rejects a reversed range before sending an update', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed({ maxDurationSeconds: 60 }));
    await user.type(screen.getByRole('spinbutton', { name: 'Minimum (minutes)' }), '2');
    await user.click(screen.getByRole('button', { name: 'Save duration limits' }));
    expect(screen.getByRole('alert').textContent).toBe('Minimum duration must not exceed maximum duration.');
    expect(mockUpdateFeed).not.toHaveBeenCalled();
  });

  it('omits upstream filters on a local feed', () => {
    renderPanel(makeFeed({ feedType: 'local' }));
    expect(screen.queryByRole('spinbutton', { name: 'Minimum (minutes)' })).toBeNull();
  });
});


describe('Feed download User-Agent', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({ downloadUserAgent: { value: 'Global/1.0', isDefault: false } });
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('keeps edits local until Save and trims the override', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed());
    const input = screen.getByLabelText('Download User-Agent');
    await waitFor(() => expect(input.getAttribute('placeholder')).toBe('Global/1.0'));
    await user.type(input, '  Feed/2.0  ');
    expect(mockUpdateFeed).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Save download User-Agent' }));
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { downloadUserAgentOverride: 'Feed/2.0' }));
  });

  it('clears the override with null to inherit global', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed({ downloadUserAgentOverride: 'Feed/2.0' }));
    await user.click(screen.getByRole('button', { name: 'Use global download User-Agent' }));
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { downloadUserAgentOverride: null }));
  });

  it('keeps an unsaved draft after the server rejects it', async () => {
    const user = userEvent.setup();
    mockUpdateFeed.mockRejectedValueOnce(new Error('downloadUserAgentOverride must be printable ASCII'));
    renderPanel(makeFeed());
    const input = screen.getByLabelText('Download User-Agent') as HTMLInputElement;
    await user.type(input, 'Client/2.0');
    await user.click(screen.getByRole('button', { name: 'Save download User-Agent' }));
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', 'downloadUserAgentOverride must be printable ASCII');
    expect(input.value).toBe('Client/2.0');
    expect((screen.getByRole('button', { name: 'Save download User-Agent' }) as HTMLButtonElement).disabled).toBe(false);
  });
});

describe('Feed RSS User-Agent', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({ feedUserAgent: { value: 'Global/1.0', isDefault: false } });
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('keeps edits local until Save and trims the override', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed());
    const input = screen.getByLabelText('RSS User-Agent');
    await waitFor(() => expect(input.getAttribute('placeholder')).toBe('Global/1.0'));
    await user.type(input, '  Feed/2.0  ');
    expect(mockUpdateFeed).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Save RSS User-Agent' }));
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { feedUserAgentOverride: 'Feed/2.0' }));
  });

  it('clears the override with null to inherit global', async () => {
    const user = userEvent.setup();
    renderPanel(makeFeed({ feedUserAgentOverride: 'Feed/2.0' }));
    await user.click(screen.getByRole('button', { name: 'Use global RSS User-Agent' }));
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { feedUserAgentOverride: null }));
  });
});

describe('FeedSettingsPanel description chapter trim controls', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('defaults to an empty pattern and the to_end mode', () => {
    renderPanel(makeFeed());
    expect((screen.getByLabelText('Chapter title pattern') as HTMLInputElement).value).toBe('');
    expect((screen.getByRole('combobox', { name: 'Trim mode' }) as HTMLSelectElement).value).toBe('to_end');
  });

  it('saves the pattern on blur', async () => {
    renderPanel(makeFeed());
    await userEvent.type(screen.getByLabelText('Chapter title pattern'), '*Throwback*');
    await userEvent.tab();
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { descriptionTrimPattern: '*Throwback*' });
  });

  it('clearing the pattern sends null', async () => {
    renderPanel(makeFeed({ descriptionTrimPattern: '*Throwback*' }));
    await userEvent.clear(screen.getByLabelText('Chapter title pattern'));
    await userEvent.tab();
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { descriptionTrimPattern: null });
  });

  it('saves the mode on change', async () => {
    renderPanel(makeFeed({ descriptionTrimPattern: '*Throwback*' }));
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Trim mode' }), 'to_next');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { descriptionTrimMode: 'to_next' });
  });
});

describe('FeedSettingsPanel chapter notes', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('shows the server value and a character counter', () => {
    renderPanel(makeFeed({ chapterNotes: 'Donations get a chapter.' }));
    expect((screen.getByLabelText('Chapter notes') as HTMLTextAreaElement).value).toBe('Donations get a chapter.');
    expect(screen.getByText('24 / 1000')).toBeDefined();
  });

  it('saves the typed notes', async () => {
    renderPanel(makeFeed());
    await userEvent.type(screen.getByLabelText('Chapter notes'), 'Donations get a chapter.');
    await userEvent.click(screen.getByRole('button', { name: 'Save chapter notes' }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { chapterNotes: 'Donations get a chapter.' });
  });

  it('clearing then saving sends null', async () => {
    renderPanel(makeFeed({ chapterNotes: 'Donations get a chapter.' }));
    await userEvent.click(screen.getByRole('button', { name: 'Clear chapter notes' }));
    await userEvent.click(screen.getByRole('button', { name: 'Save chapter notes' }));
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { chapterNotes: null });
  });
});

describe('FeedSettingsPanel require manual approval tri-state control', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('defaults to Inherit and shows the global value', async () => {
    mockGetSettings.mockResolvedValue({ requireManualApprovalDefault: { value: true, isDefault: false } });
    renderPanel(makeFeed());
    const group = screen.getByRole('radiogroup', { name: 'Require manual approval' });
    expect(within(group).getByRole('radio', { name: 'Inherit' }).getAttribute('aria-checked')).toBe('true');
    await waitFor(() => expect(within(group.parentElement as HTMLElement).getByText('Following the global setting (currently on).')).toBeDefined());
  });

  it('sends true, false and null', async () => {
    renderPanel(makeFeed({ requireManualApproval: false }));
    const group = screen.getByRole('radiogroup', { name: 'Require manual approval' });
    await userEvent.click(within(group).getByRole('radio', { name: 'On' }));
    expect(mockUpdateFeed).toHaveBeenLastCalledWith('test-feed', { requireManualApproval: true });
    await userEvent.click(within(group).getByRole('radio', { name: 'Inherit' }));
    expect(mockUpdateFeed).toHaveBeenLastCalledWith('test-feed', { requireManualApproval: null });
    await userEvent.click(within(group).getByRole('radio', { name: 'Off' }));
    expect(mockUpdateFeed).toHaveBeenLastCalledWith('test-feed', { requireManualApproval: false });
  });
});

describe('FeedSettingsPanel inherit labels while global settings load', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('shows no global value until settings arrive, then the real one', async () => {
    let resolve!: (v: unknown) => void;
    mockGetSettings.mockReturnValue(new Promise((r) => { resolve = r; }));
    renderPanel(makeFeed());
    const select = await screen.findByLabelText('Compare with the publisher transcript');
    expect(within(select).getByRole('option', { name: 'Inherit global' })).toBeDefined();
    expect(within(select).queryByRole('option', { name: /Inherit global \(/ })).toBeNull();
    const sound = screen.getByLabelText('Replacement sound');
    expect(within(sound).getByRole('option', { name: 'Use global' })).toBeDefined();
    resolve({ transcriptDifferentialEnabled: { value: false, isDefault: false } });
    await waitFor(() => expect(within(select).getByRole('option', { name: 'Inherit global (Off)' })).toBeDefined());
    expect(within(sound).getByRole('option', { name: 'Use global (on)' })).toBeDefined();
  });
});

describe('FeedSettingsPanel chapters mode under LLM provider None', () => {
  it('disables Always generate with the reason and keeps Auto, Off and Inherit', async () => {
    mockGetSettings.mockResolvedValue({ llmEnabled: false });
    renderPanel(makeFeed());
    const select = screen.getByRole('combobox', { name: 'Chapters' });
    await waitFor(() => expect((within(select).getByRole('option', { name: 'Always generate' }) as HTMLOptionElement).disabled).toBe(true));
    expect((within(select).getByRole('option', { name: 'Auto' }) as HTMLOptionElement).disabled).toBe(false);
    expect((within(select).getByRole('option', { name: 'Off' }) as HTMLOptionElement).disabled).toBe(false);
    expect(document.getElementById(select.getAttribute('aria-describedby')!)?.textContent).toBe('LLM provider is set to None.');
    mockGetSettings.mockResolvedValue({});
  });

  it('points Chapter notes at the Chapters note instead of printing a second line', async () => {
    mockGetSettings.mockResolvedValue({ llmEnabled: false });
    renderPanel(makeFeed());
    const notes = await screen.findByLabelText('Chapter notes');
    await waitFor(() => expect((notes.closest('fieldset') as HTMLFieldSetElement).disabled).toBe(true));
    expect(document.querySelectorAll('#feed-chapters-llm-disabled')).toHaveLength(1);
    expect(document.getElementById('feed-chapter-notes-llm-disabled')).toBeNull();
    expect(notes.closest('fieldset')?.getAttribute('aria-describedby')).toBe('feed-chapters-llm-disabled');
    mockGetSettings.mockResolvedValue({});
  });
});

describe('FeedSettingsPanel under LLM provider None', () => {
  beforeEach(() => { mockGetSettings.mockResolvedValue({ llmEnabled: false, skipSecondPass: { value: false } }); });
  afterEach(() => { mockGetSettings.mockResolvedValue({}); });

  it('says an inherited generate mode behaves like Auto', async () => {
    mockGetSettings.mockResolvedValue({ llmEnabled: false, chaptersMode: { value: 'generate' } });
    renderPanel(makeFeed());
    const select = screen.getByRole('combobox', { name: 'Chapters' });
    await waitFor(() => expect(document.getElementById(select.getAttribute('aria-describedby')!)?.textContent).toBe(
      'LLM provider is set to None. Always generate behaves like Auto.',
    ));
  });

  it('disables Keep content only and describes model-free detection once', async () => {
    renderPanel(makeFeed());
    const select = screen.getByLabelText('Processing mode') as HTMLSelectElement;
    await waitFor(() => expect((within(select).getByRole('option', { name: /Keep content only/ }) as HTMLOptionElement).disabled).toBe(true));
    const text = select.getAttribute('aria-describedby')!.split(' ').map((id) => document.getElementById(id)?.textContent).join('|');
    expect(text).toContain('Cuts ads found by text patterns, audio fingerprints and SponsorBlock marks');
    expect(text.match(/LLM provider is set to None/g)).toHaveLength(1);
    expect(text).toContain('Keep content only is unavailable. LLM provider is set to None.');
  });

  it('shows one line for a feed already saved on keep content', async () => {
    renderPanel(makeFeed({ processingMode: 'keep_content' }));
    await waitFor(() => expect(screen.getByText('Keep content runs as Standard while the LLM provider is set to None.')).toBeDefined());
    expect(screen.queryByText(/Keep content only is unavailable/)).toBeNull();
  });

  it('disables the per-feed verification select, detection notes and chapter notes with the reason', async () => {
    renderPanel(makeFeed());
    await waitFor(() => expectGatedByLlm(screen.getByLabelText('Verification pass')));
    expectGatedByLlm(screen.getByLabelText('Detection notes'));
    expectGatedByLlm(screen.getByLabelText('Chapter notes'));
  });

  it('leaves processing mode, verification and notes enabled when a provider is set', async () => {
    mockGetSettings.mockResolvedValue({ llmEnabled: true });
    renderPanel(makeFeed());
    await waitFor(() => expect((within(screen.getByLabelText('Processing mode')).getByRole('option', { name: /Keep content only/ }) as HTMLOptionElement).disabled).toBe(false));
    expectNotGatedByLlm(screen.getByLabelText('Verification pass'));
    expectNotGatedByLlm(screen.getByLabelText('Detection notes'));
  });
});

describe('FeedSettingsPanel ad platform override', () => {
  beforeEach(() => mockUpdateFeed.mockClear());
  const payload = () => mockUpdateFeed.mock.calls[0][1] as Record<string, unknown>;
  const saveFromEditor = async (name: string) => {
    await userEvent.click(screen.getAllByRole('button', { name })[0]);
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
  };

  it('nothing known: Add network opens an auto-detect select and saves a null override', async () => {
    renderPanel(makeFeed({ daiPlatform: null, daiPlatformHint: null, daiPlatformOverride: null }));
    await saveFromEditor('Add network');
    expect(payload()).toHaveProperty('daiPlatformOverride', null);
    expect(payload()).not.toHaveProperty('daiPlatform');
  });

  it('detected only: shows the detected platform and keeps the override empty on save', async () => {
    renderPanel(makeFeed({ daiPlatform: 'megaphone', daiPlatformHint: null, daiPlatformOverride: null }));
    expect(await screen.findByText('Platform: Megaphone')).toBeDefined();
    await saveFromEditor('Edit');
    expect(payload()).toHaveProperty('daiPlatformOverride', null);
  });

  it('override set: shows both values and sends the override; Auto-detect returns to detection', async () => {
    renderPanel(makeFeed({ daiPlatform: 'megaphone', daiPlatformOverride: 'acast' }));
    expect(await screen.findByText('Platform override: Acast')).toBeDefined();
    expect(screen.getByText('Detected: Megaphone')).toBeDefined();
    await userEvent.click(screen.getAllByRole('button', { name: 'Edit' })[0]);
    const select = (await screen.findByLabelText('Platform')) as HTMLSelectElement;
    expect(select.value).toBe('acast');
    await userEvent.selectOptions(select, 'omny');
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(payload()).toHaveProperty('daiPlatformOverride', 'omny');
    mockUpdateFeed.mockClear();
    await userEvent.click(screen.getAllByRole('button', { name: 'Edit' })[0]);
    await userEvent.selectOptions(await screen.findByLabelText('Platform'), 'Auto-detect (Megaphone)');
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(payload()).toHaveProperty('daiPlatformOverride', null);
  });

  it('hint only: Use as platform sets the override to the hinted platform', async () => {
    renderPanel(makeFeed({ daiPlatform: null, daiPlatformHint: 'acast', daiPlatformOverride: null }));
    expect(screen.getByText('Text hint: acast')).toBeDefined();
    await userEvent.click(await screen.findByRole('button', { name: 'Use as platform' }));
    expect(mockUpdateFeed.mock.calls[0][1]).toEqual({ daiPlatformOverride: 'acast' });
  });

  it('hint that is not a known platform has no Use as platform action', async () => {
    renderPanel(makeFeed({ daiPlatform: null, daiPlatformHint: 'unlisted-host' }));
    expect(screen.getByText('Text hint: unlisted-host')).toBeDefined();
    await screen.findByText('Add network');
    expect(screen.queryByRole('button', { name: 'Use as platform' })).toBeNull();
  });
});

describe('FeedSettingsPanel Audiobookshelf exclusion switch', () => {
  const NAME = 'Exclude from sync';

  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({});
    mockGetAudiobookshelf.mockResolvedValue({ enabled: true });
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('is hidden while the integration is off', async () => {
    mockGetAudiobookshelf.mockResolvedValue({ enabled: false });
    renderPanel(makeFeed());
    await waitFor(() => expect(mockGetAudiobookshelf).toHaveBeenCalled());
    expect(screen.queryByRole('switch', { name: NAME })).toBeNull();
  });

  it('is hidden when the settings request fails', async () => {
    mockGetAudiobookshelf.mockRejectedValue(new Error('boom'));
    renderPanel(makeFeed());
    await waitFor(() => expect(mockGetAudiobookshelf).toHaveBeenCalled());
    expect(screen.queryByRole('switch', { name: NAME })).toBeNull();
  });

  it('renders off by default and turning it on fires updateFeed', async () => {
    renderPanel(makeFeed());
    const toggle = await screen.findByRole('switch', { name: NAME });
    expect(toggle.getAttribute('aria-checked')).toBe('false');
    await userEvent.click(toggle);
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { audiobookshelfSyncExcluded: true });
  });

  it('shows an excluded feed as on and turning it off fires updateFeed', async () => {
    renderPanel(makeFeed({ audiobookshelfSyncExcluded: true }));
    const toggle = await screen.findByRole('switch', { name: NAME });
    expect(toggle.getAttribute('aria-checked')).toBe('true');
    await userEvent.click(toggle);
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { audiobookshelfSyncExcluded: false });
  });
});

describe('FeedSettingsPanel speech-free gaps override', () => {
  const SELECT = 'Cut speech-free gaps next to ads';

  beforeEach(() => {
    vi.clearAllMocks();
    mockGetSettings.mockResolvedValue({ vadGapCutSpeechlessAdjacent: { value: false, isDefault: true } });
    mockUpdateFeed.mockResolvedValue(makeFeed());
  });

  it('defaults to inheriting and names the global choice', async () => {
    renderPanel(makeFeed());
    const select = screen.getByRole('combobox', { name: SELECT }) as HTMLSelectElement;
    expect(select.value).toBe('');
    expect(await within(select).findByRole('option', { name: 'Use global setting (keep)' })).toBeDefined();
  });

  it('names a global cut when the setting is on', async () => {
    mockGetSettings.mockResolvedValue({ vadGapCutSpeechlessAdjacent: { value: true, isDefault: false } });
    renderPanel(makeFeed());
    const select = screen.getByRole('combobox', { name: SELECT });
    expect(await within(select).findByRole('option', { name: 'Use global setting (cut)' })).toBeDefined();
  });

  it('sends true for Cut, false for Keep and null to inherit', async () => {
    renderPanel(makeFeed());
    const select = screen.getByRole('combobox', { name: SELECT });
    await userEvent.selectOptions(select, 'cut');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { vadGapCutSpeechlessOverride: true });
    await userEvent.selectOptions(select, 'keep');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { vadGapCutSpeechlessOverride: false });
    await userEvent.selectOptions(select, '');
    expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { vadGapCutSpeechlessOverride: null });
  });

  it('renders an explicit feed override', () => {
    renderPanel(makeFeed({ vadGapCutSpeechlessOverride: false }));
    expect((screen.getByRole('combobox', { name: SELECT }) as HTMLSelectElement).value).toBe('keep');
  });
});

describe('Direct processing mode', () => {
  it('offers Direct for a subscribed feed and shows its help text when selected', async () => {
    renderPanel(makeFeed({ feedType: 'subscribed', processingMode: 'direct', directModeAllowed: true }));
    const select = await screen.findByLabelText('Processing mode') as HTMLSelectElement;
    expect(select.value).toBe('direct');
    expect(within(select).getByRole('option', { name: 'Direct (list episodes, serve publisher audio)' })).toBeDefined();
    expect(screen.getByText(/lists this feed's episodes and processes nothing/)).toBeDefined();
  });

  it('sends direct when chosen', async () => {
    mockUpdateFeed.mockResolvedValue(makeFeed());
    const user = userEvent.setup();
    renderPanel(makeFeed({ processingMode: 'standard', directModeAllowed: true }));
    await user.selectOptions(await screen.findByLabelText('Processing mode'), 'direct');
    await waitFor(() => expect(mockUpdateFeed).toHaveBeenCalledWith('test-feed', { processingMode: 'direct' }));
  });

  it.each([false, undefined])('does not offer Direct when the server reports directModeAllowed %s', async (directModeAllowed) => {
    renderPanel(makeFeed({ feedType: 'subscribed', processingMode: 'standard', directModeAllowed }));
    const select = await screen.findByLabelText('Processing mode');
    expect(within(select).queryByRole('option', { name: /^Direct/ })).toBeNull();
  });
});
