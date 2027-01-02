/**
 * "Held for review" section in EpisodeDetail.tsx: rows from pendingReviewMarkers; approve submits the
 * correction then recuts (no recut when hasOriginalAudio=false); dismiss rejects without recut; EpisodeList
 * chip when pendingReviewCount>0; description and chapter notes render separately.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import EpisodeDetail, { KeyedEpisodeDetail } from './EpisodeDetail';
import EpisodeList from '../components/EpisodeList';
import type { AdSegment, Episode, EpisodeDetail as EpisodeDetailType, Settings } from '../api/types';
import { formatTimestamp } from '../utils/format';
import { getSettings } from '../api/settings';
import { ApiError } from '../api/client';

// react-router stubs. Mutable so a test can move the view to another episode.
const routeParams = vi.hoisted(() => ({ slug: 'test-feed', episodeId: 'ep-1' }));
const routeSearch = vi.hoisted(() => ({ value: '', hash: '' }));
vi.mock('react-router', () => ({
  useParams: () => ({ ...routeParams }),
  useLocation: () => ({ hash: routeSearch.hash, key: `k${routeSearch.hash}`, search: routeSearch.value, pathname: '' }),
  useSearchParams: () => [
    new URLSearchParams(routeSearch.value),
    (next: URLSearchParams) => { routeSearch.value = next.toString(); },
  ],
  Link: ({ children, to }: { children: React.ReactNode; to: string }) => (
    <a href={to}>{children}</a>
  ),
}));

// Stub heavy child components that are not under test.
vi.mock('../components/AdEditor', () => ({
  default: ({ detectedAds }: { detectedAds: Array<{ category?: string | null; action_applied?: string | null }> }) => (
    <div
      data-testid="ad-editor"
      data-category={detectedAds[0]?.category ?? ''}
      data-action-applied={detectedAds[0]?.action_applied ?? ''}
    />
  ),
}));
vi.mock('../components/PatternLink', () => ({
  default: ({ reason }: { reason: string }) => <span>{reason}</span>,
}));
vi.mock('../components/CollapsibleSection', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../components/CollapsibleSection')>();
  return {
    useCollapsibleOpen: actual.useCollapsibleOpen,
    default: ({ title, children }: { title: string; children: React.ReactNode }) => (
      <div>
        <div>{title}</div>
        {children}
      </div>
    ),
  };
});
vi.mock('../components/CueDetectionsSection', () => ({
  default: () => <div data-testid="cue-detections" />,
}));
vi.mock('../components/CueCandidatesSection', () => ({
  default: () => <div data-testid="cue-candidates" />,
}));
vi.mock('../components/PrevNextLink', () => ({
  default: () => null,
}));
vi.mock('../components/LoadingSpinner', () => ({
  default: () => <div data-testid="spinner" />,
}));
vi.mock('../components/Artwork', () => ({
  default: ({ alt }: { alt: string }) => <img alt={alt} />,
}));

vi.mock('../hooks/useLocalStorageState', () => ({
  useLocalStorageState: (_key: string, initial: unknown) => [initial, vi.fn()],
  readStoredValue: (_key: string, fallback: unknown) => fallback,
}));

vi.mock('../utils/confidence', () => ({
  formatConfidence: () => '95%',
  formatConfidenceTitle: () => undefined,
}));

// Mutable mutation stubs; reassigned per test.
const mockSubmitCorrection = vi.fn();
const mockReprocessEpisode = vi.fn();
const mockApproveEpisode = vi.fn();
const mockRegenerateChapters = vi.fn();
const mockUpdateLocalEpisode = vi.fn();
const mockDownloadEpisodeAudio = vi.fn();
const mockUploadLocalEpisodeArtwork = vi.fn();
const mockSetEpisodesPassthrough = vi.fn();
const mockRateEpisode = vi.fn();
const mockClearRating = vi.fn();
const mockGetCandidates = vi.fn();
const mockSubmitSb = vi.fn();

vi.mock('../api/feeds', () => ({
  getEpisode: vi.fn(),
  getFeed: vi.fn(),
  getOriginalSegments: vi.fn(),
  getFinalSegments: vi.fn(),
  reprocessEpisode: (...args: unknown[]) => mockReprocessEpisode(...args),
  approveEpisode: (...args: unknown[]) => mockApproveEpisode(...args),
  regenerateChapters: (...args: unknown[]) => mockRegenerateChapters(...args),
  episodeOriginalUrl: (slug: string, episodeId: string) =>
    `/api/v1/feeds/${slug}/episodes/${episodeId}/original.mp3`,
  downloadEpisodeAudio: (...args: unknown[]) => mockDownloadEpisodeAudio(...args),
  updateLocalEpisode: (...args: unknown[]) => mockUpdateLocalEpisode(...args),
  uploadLocalEpisodeArtwork: (...args: unknown[]) => mockUploadLocalEpisodeArtwork(...args),
  setEpisodesPassthrough: (...args: unknown[]) => mockSetEpisodesPassthrough(...args),
  rateEpisode: (...args: unknown[]) => mockRateEpisode(...args),
  clearEpisodeRating: (...args: unknown[]) => mockClearRating(...args),
  getSponsorBlockCandidates: (...args: unknown[]) => mockGetCandidates(...args),
  submitSponsorBlock: (...args: unknown[]) => mockSubmitSb(...args),
}));

const mockGetPatterns = vi.fn();
const mockRebuildPatternAudio = vi.fn();
vi.mock('../api/patterns', () => ({
  submitCorrection: (...args: unknown[]) => mockSubmitCorrection(...args),
  deleteEpisodeCorrection: vi.fn(),
  getPatterns: (...args: unknown[]) => mockGetPatterns(...args),
  rebuildPatternAudio: (...args: unknown[]) => mockRebuildPatternAudio(...args),
  describeFingerprintSkip: (reason: string) => `skipped: ${reason}`,
  invalidatePatternAudio: () => {},
}));

// Minimal QueryClient wrapper; avoids pulling in the full provider.
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

function makeClient() {
  return new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
}

// Base episode fixture with pendingReviewMarkers.
const heldMarker = {
  start: 120,
  end: 360,
  confidence: 0.95,
  reason: 'sponsor match',
  held_for_review: true,
  hold_reason: 'max_duration' as const,
  validation: { decision: 'REVIEW' as const, adjusted_confidence: 0.95, flags: ['duration_cap'] },
};

function makeEpisode(overrides: Partial<EpisodeDetailType> = {}): EpisodeDetailType {
  return {
    id: 'ep-1',
    title: 'Test Episode',
    published: '2026-01-01T00:00:00Z',
    status: 'completed',
    // Matches the default 'completed' status: a completed episode has, by
    // construction, finished at least one processing run. Tests exercising
    // "never processed" override this to null explicitly.
    processedAt: '2026-01-01T00:00:00Z',
    hasOriginalAudio: true,
    corrections: [],
    pendingReviewMarkers: [heldMarker],
    ...overrides,
  } as EpisodeDetailType;
}

// Wrap getEpisode to return a resolved episode; getFeed returns minimal data.
import { getEpisode, getFeed } from '../api/feeds';

vi.mock('../api/settings', async (importActual) => ({
  APPROVAL_INVALIDATE_KEYS: (await importActual<typeof import('../api/settings')>()).APPROVAL_INVALIDATE_KEYS,
  getSettings: vi.fn(),
}));
beforeEach(() => {
  vi.mocked(getSettings).mockResolvedValue({
    llmProvider: { value: 'anthropic' }, claudeModel: { value: 'claude-sonnet' },
  } as Settings);
});

function setupEpisodeMock(ep: EpisodeDetailType) {
  (getEpisode as ReturnType<typeof vi.fn>).mockResolvedValue(ep);
  (getFeed as ReturnType<typeof vi.fn>).mockResolvedValue({ slug: 'test-feed', title: 'Feed', artworkUrl: null });
}

function renderDetail(ep: EpisodeDetailType) {
  const client = makeClient();
  setupEpisodeMock(ep);
  return render(
    <QueryClientProvider client={client}>
      <EpisodeDetail />
    </QueryClientProvider>,
  );
}

// ---- EpisodeDetail tests ----

describe('Description and chapter notes', () => {
  it('renders the chapter list as its own block, not merged into the description', async () => {
    renderDetail(makeEpisode({
      description: '<p>Last word.</p>',
      chapterNotes: '<p>Chapters</p><p>00:00 Intro</p>',
    }));
    await screen.findByText(/^Chapters\s+00:00 Intro$/);
    expect(screen.getByText('Last word.').textContent).not.toContain('Chapters');
  });
});

describe('Audio removed', () => {
  const purged: Partial<EpisodeDetailType> = {
    status: 'discovered', processedAt: null, hasBeenProcessed: true, pendingReviewMarkers: [],
  };

  it('shows the chip and a readable reason naming the action label', async () => {
    renderDetail(makeEpisode({ ...purged, audioRemoved: true }));
    await screen.findByText('Audio removed');
    expect(screen.getByText(/The processed audio was removed\. It is processed again when a podcast app requests it, or use Reprocess\./)).toBeTruthy();
  });

  it.each([['queued', false], ['processing', false], ['idle', true], [undefined, true]])(
    'with jobState %s the chip and line show: %s', async (jobState, shown) => {
      renderDetail(makeEpisode({ ...purged, audioRemoved: true, jobState } as Partial<EpisodeDetailType>));
      await screen.findByText(/Discovered|Queued|Processing/i);
      expect(screen.queryAllByText('Audio removed')).toHaveLength(shown ? 1 : 0);
      expect(screen.queryAllByRole('note')).toHaveLength(shown ? 1 : 0);
    });

  it('puts the chip right after the status badge in the first metadata row', async () => {
    renderDetail(makeEpisode({ ...purged, audioRemoved: true }));
    const chip = (await screen.findByText('Audio removed')).parentElement as HTMLElement;
    expect(chip.previousElementSibling?.textContent).toBe('Discovered');
  });

  it('shows neither when audioRemoved is false or absent', async () => {
    renderDetail(makeEpisode({ ...purged, audioRemoved: false }));
    await screen.findByText('Discovered');
    expect(screen.queryByText('Audio removed')).toBeNull();
    expect(screen.queryByText(/processed audio was removed/)).toBeNull();
  });
});

describe('Held for review section: rendering', () => {
  beforeEach(() => {
    mockSubmitCorrection.mockReset();
    mockReprocessEpisode.mockReset();
  });

  it('renders a row for each pendingReviewMarker', async () => {
    const ep = makeEpisode({
      pendingReviewMarkers: [heldMarker, { ...heldMarker, start: 400, end: 500, hold_reason: 'no_cue_evidence' }],
    });
    renderDetail(ep);
    await waitFor(() => {
      expect(screen.getByTestId('held-for-review-section')).toBeDefined();
    });
    // Two rows, each chip labeled by its hold reason.
    expect(screen.getByText('Over max duration')).toBeDefined();
    expect(screen.getByText('No cue evidence')).toBeDefined();
  });

  it('does not render the section when pendingReviewMarkers is empty', async () => {
    const ep = makeEpisode({ pendingReviewMarkers: [] });
    renderDetail(ep);
    await waitFor(() => {
      // Episode title appears = episode loaded.
      expect(screen.getByText('Test Episode')).toBeDefined();
    });
    expect(screen.queryByTestId('held-for-review-section')).toBeNull();
  });

  it('does not render the section when pendingReviewMarkers is absent', async () => {
    const ep = makeEpisode({ pendingReviewMarkers: undefined });
    renderDetail(ep);
    await waitFor(() => {
      expect(screen.getByText('Test Episode')).toBeDefined();
    });
    expect(screen.queryByTestId('held-for-review-section')).toBeNull();
  });

  it('shows the hold_reason tooltip text for max_duration marker', async () => {
    renderDetail(makeEpisode());
    await waitFor(() => {
      expect(screen.getByTestId('held-for-review-section')).toBeDefined();
    });
    const chip = screen.getByTitle("Exceeds the feed's max ad duration");
    expect(chip).toBeDefined();
  });

  it('shows the hold_reason tooltip text for no_cue_evidence marker', async () => {
    renderDetail(makeEpisode({ pendingReviewMarkers: [{ ...heldMarker, hold_reason: 'no_cue_evidence' }] }));
    await waitFor(() => {
      expect(screen.getByTestId('held-for-review-section')).toBeDefined();
    });
    expect(screen.getByTitle('No audio-cue evidence')).toBeDefined();
  });

  it('labels a verification_miss marker "Verification catch"', async () => {
    renderDetail(makeEpisode({ pendingReviewMarkers: [{ ...heldMarker, hold_reason: 'verification_miss' }] }));
    await waitFor(() => {
      expect(screen.getByTestId('held-for-review-section')).toBeDefined();
    });
    const chip = screen.getByTitle('Found only by the verification pass, held for a second opinion');
    expect(chip.textContent).toBe('Verification catch');
  });

  it('labels a differential_uncorroborated marker "Differential hold" instead of the generic Held chip', async () => {
    renderDetail(makeEpisode({ pendingReviewMarkers: [{ ...heldMarker, hold_reason: 'differential_uncorroborated' }] }));
    await waitFor(() => {
      expect(screen.getByTestId('held-for-review-section')).toBeDefined();
    });
    const chip = screen.getByTitle('Audio differs across fetches with no corroborating signal');
    expect(chip.textContent).toBe('Differential hold');
  });

  it('labels a large VAD gap hold with its safety reason', async () => {
    renderDetail(makeEpisode({ pendingReviewMarkers: [{ ...heldMarker, hold_reason: 'large_vad_gap_extension' }] }));
    await waitFor(() => {
      expect(screen.getByTestId('held-for-review-section')).toBeDefined();
    });
    const chip = screen.getByTitle('Untranscribed audio exceeded the adjacency-only extension limit');
    expect(chip.textContent).toBe('VAD extension limit');
  });
});

describe('Held for review: Approve and recut (hasOriginalAudio=true)', () => {
  beforeEach(() => {
    mockSubmitCorrection.mockReset();
    mockReprocessEpisode.mockReset();
    mockSubmitCorrection.mockResolvedValue({});
    mockReprocessEpisode.mockResolvedValue({});
  });

  it('submits confirm correction then triggers recut, in that order', async () => {
    const user = userEvent.setup();
    const ep = makeEpisode({ hasOriginalAudio: true });
    renderDetail(ep);

    await waitFor(() => {
      expect(screen.getByTestId('approve-recut-0')).toBeDefined();
    });

    const callOrder: string[] = [];
    mockSubmitCorrection.mockImplementation(async () => { callOrder.push('correction'); return {}; });
    mockReprocessEpisode.mockImplementation(async () => { callOrder.push('recut'); return {}; });

    await user.click(screen.getByTestId('approve-recut-0'));

    await waitFor(() => {
      expect(callOrder).toContain('correction');
      expect(callOrder).toContain('recut');
    });
    // Correction must come before recut.
    expect(callOrder.indexOf('correction')).toBeLessThan(callOrder.indexOf('recut'));
  });

  it('calls submitCorrection with type=confirm for the correct marker', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ hasOriginalAudio: true }));

    await waitFor(() => {
      expect(screen.getByTestId('approve-recut-0')).toBeDefined();
    });

    await user.click(screen.getByTestId('approve-recut-0'));

    await waitFor(() => {
      expect(mockSubmitCorrection).toHaveBeenCalledTimes(1);
    });
    const [, , payload] = mockSubmitCorrection.mock.calls[0] as [string, string, { type: string }];
    expect(payload.type).toBe('confirm');
  });

  it('refreshes the pattern lists after a confirm, which can upvote the matched AdSieve pattern', async () => {
    const invalidateSpy = vi.spyOn(QueryClient.prototype, 'invalidateQueries');
    const user = userEvent.setup();
    renderDetail(makeEpisode({ hasOriginalAudio: true }));
    await waitFor(() => expect(screen.getByTestId('approve-recut-0')).toBeDefined());
    await user.click(screen.getByTestId('approve-recut-0'));
    await waitFor(() => {
      const keys = invalidateSpy.mock.calls.map((c) => (c[0] as { queryKey?: unknown[] })?.queryKey?.[0]);
      expect(keys).toContain('patterns');
      expect(keys).toContain('patternStats');
    });
    invalidateSpy.mockRestore();
  });

  it('calls reprocessEpisode with mode=recut', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ hasOriginalAudio: true }));

    await waitFor(() => {
      expect(screen.getByTestId('approve-recut-0')).toBeDefined();
    });

    await user.click(screen.getByTestId('approve-recut-0'));

    await waitFor(() => {
      expect(mockReprocessEpisode).toHaveBeenCalledTimes(1);
    });
    expect(mockReprocessEpisode).toHaveBeenCalledWith('test-feed', 'ep-1', 'recut');
  });
});

describe('Held for review: Approve without original audio (hasOriginalAudio=false)', () => {
  beforeEach(() => {
    mockSubmitCorrection.mockReset();
    mockReprocessEpisode.mockReset();
    mockSubmitCorrection.mockResolvedValue({});
    mockReprocessEpisode.mockResolvedValue({});
  });

  it('submits confirm correction but does NOT call reprocessEpisode', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ hasOriginalAudio: false }));

    await waitFor(() => {
      expect(screen.getByTestId('approve-recut-0')).toBeDefined();
    });

    await user.click(screen.getByTestId('approve-recut-0'));

    await waitFor(() => {
      expect(mockSubmitCorrection).toHaveBeenCalledTimes(1);
    });
    expect(mockReprocessEpisode).not.toHaveBeenCalled();
  });

  it('shows "Saved - applies on next reprocess" note after approve without original', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ hasOriginalAudio: false }));

    await waitFor(() => {
      expect(screen.getByTestId('approve-recut-0')).toBeDefined();
    });

    await user.click(screen.getByTestId('approve-recut-0'));

    await waitFor(() => {
      expect(screen.queryByText(/applies on next reprocess/i)).not.toBeNull();
    });
  });
});

describe('Held for review: Dismiss', () => {
  beforeEach(() => {
    mockSubmitCorrection.mockReset();
    mockReprocessEpisode.mockReset();
    mockSubmitCorrection.mockResolvedValue({});
  });

  it('submits reject correction and does not call reprocessEpisode', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ hasOriginalAudio: true }));

    await waitFor(() => {
      expect(screen.getByTestId('dismiss-0')).toBeDefined();
    });

    await user.click(screen.getByTestId('dismiss-0'));

    await waitFor(() => {
      expect(mockSubmitCorrection).toHaveBeenCalledTimes(1);
    });
    const [, , payload] = mockSubmitCorrection.mock.calls[0] as [string, string, { type: string }];
    expect(payload.type).toBe('reject');
    expect(mockReprocessEpisode).not.toHaveBeenCalled();
  });
});

describe('Held for review: re-detect offer once every held marker is rejected', () => {
  beforeEach(() => {
    mockSubmitCorrection.mockReset();
    mockReprocessEpisode.mockReset();
    mockRegenerateChapters.mockReset();
    mockSubmitCorrection.mockResolvedValue({});
    mockReprocessEpisode.mockResolvedValue({});
    mockRegenerateChapters.mockResolvedValue({});
  });

  it('offers Re-detect ads after the last held marker is marked not an ad, and runs the llm mode', async () => {
    const user = userEvent.setup();
    const ep = makeEpisode({ transcriptAvailable: true });
    renderDetail(ep);
    await screen.findByTestId('dismiss-0');
    // The refetch after the reject comes back with the held list empty.
    setupEpisodeMock(makeEpisode({ transcriptAvailable: true, pendingReviewMarkers: [] }));

    await user.click(screen.getByTestId('dismiss-0'));

    const button = await screen.findByTestId('redetect-after-review');
    expect(screen.queryByTestId('held-for-review-section')).toBeNull();
    await user.click(button);
    await waitFor(() => {
      expect(mockReprocessEpisode).toHaveBeenCalledWith('test-feed', 'ep-1', 'llm');
    });
    expect(screen.queryByTestId('held-review-cleared')).toBeNull();
  });

  it('does not resurface the offer after a later reprocess', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ transcriptAvailable: true }));
    await screen.findByTestId('dismiss-0');
    setupEpisodeMock(makeEpisode({ transcriptAvailable: true, pendingReviewMarkers: [] }));
    await user.click(screen.getByTestId('dismiss-0'));
    await screen.findByTestId('redetect-after-review');

    await user.click(screen.getByRole('button', { name: 'Reprocess' }));
    await user.click(screen.getByText('Full reprocess'));

    await waitFor(() => expect(screen.queryByTestId('held-review-cleared')).toBeNull());
  });

  it('does not offer it while other held markers remain', async () => {
    const user = userEvent.setup();
    const second = { ...heldMarker, start: 400, end: 500 };
    renderDetail(makeEpisode({ transcriptAvailable: true, pendingReviewMarkers: [heldMarker, second] }));
    await screen.findByTestId('dismiss-0');
    setupEpisodeMock(makeEpisode({ transcriptAvailable: true, pendingReviewMarkers: [second] }));

    await user.click(screen.getByTestId('dismiss-0'));

    await waitFor(() => expect(mockSubmitCorrection).toHaveBeenCalledTimes(1));
    expect(screen.queryByTestId('held-review-cleared')).toBeNull();
  });

  it('does not carry the offer to the next episode: the route keys on it', async () => {
    const user = userEvent.setup();
    const client = makeClient();
    setupEpisodeMock(makeEpisode({ transcriptAvailable: true }));
    const view = render(
      <QueryClientProvider client={client}><KeyedEpisodeDetail /></QueryClientProvider>,
    );
    await screen.findByTestId('dismiss-0');
    setupEpisodeMock(makeEpisode({ transcriptAvailable: true, pendingReviewMarkers: [] }));
    await user.click(screen.getByTestId('dismiss-0'));
    await screen.findByTestId('redetect-after-review');

    routeParams.episodeId = 'ep-2';
    setupEpisodeMock(makeEpisode({
      id: 'ep-2', title: 'Second Episode', transcriptAvailable: true, pendingReviewMarkers: [],
    }));
    view.rerender(
      <QueryClientProvider client={client}><KeyedEpisodeDetail /></QueryClientProvider>,
    );

    await screen.findByText('Second Episode');
    expect(screen.queryByTestId('redetect-after-review')).toBeNull();
    routeParams.episodeId = 'ep-1';
  });

  it('offers Regenerate chapters alongside it and fires the regeneration', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ transcriptAvailable: true, transcriptVttAvailable: true }));
    await screen.findByTestId('dismiss-0');
    setupEpisodeMock(makeEpisode({
      transcriptAvailable: true, transcriptVttAvailable: true, pendingReviewMarkers: [],
    }));

    await user.click(screen.getByTestId('dismiss-0'));

    const button = await screen.findByTestId('regenerate-chapters-after-review');
    await user.click(button);
    await waitFor(() => {
      expect(mockRegenerateChapters).toHaveBeenCalledWith('test-feed', 'ep-1');
    });
    expect(screen.queryByTestId('held-review-cleared')).toBeNull();
  });

  it('keeps the post-review chapter action disabled for an inherited native route', async () => {
    mockRegenerateChapters.mockReset();
    vi.mocked(getSettings).mockResolvedValue({
      llmProvider: { value: 'anthropic' }, secondaryProvider: { value: 'systemone-compatible' },
      secondaryProviderEnabled: { value: true }, detectionProvider: { value: 'secondary' },
      chaptersProvider: { value: 'same_as_detection' }, chaptersModel: { value: 'custom-native-model' },
    } as Settings);
    const user = userEvent.setup();
    renderDetail(makeEpisode({ transcriptAvailable: true, transcriptVttAvailable: true }));
    await screen.findByTestId('dismiss-0');
    setupEpisodeMock(makeEpisode({ transcriptAvailable: true, transcriptVttAvailable: true, pendingReviewMarkers: [] }));
    await user.click(screen.getByTestId('dismiss-0'));
    const button = await screen.findByTestId('regenerate-chapters-after-review');
    expect((button as HTMLButtonElement).disabled).toBe(true);
    await user.click(button);
    expect(mockRegenerateChapters).not.toHaveBeenCalled();
  });

  it('explains the disabled post-review action under LLM provider None', async () => {
    vi.mocked(getSettings).mockResolvedValue({ llmProvider: { value: 'none' }, llmEnabled: false } as Settings);
    const user = userEvent.setup();
    renderDetail(makeEpisode({ transcriptAvailable: true, transcriptVttAvailable: true }));
    await screen.findByTestId('dismiss-0');
    setupEpisodeMock(makeEpisode({ transcriptAvailable: true, transcriptVttAvailable: true, pendingReviewMarkers: [] }));
    await user.click(screen.getByTestId('dismiss-0'));
    const button = await screen.findByTestId('regenerate-chapters-after-review');
    await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(true));
    expect(document.getElementById(button.getAttribute('aria-describedby')!)?.textContent).toBe(
      'Regenerate chapters is unavailable. LLM provider is set to None.',
    );
  });

  it('omits Regenerate chapters without a VTT transcript', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ transcriptAvailable: true, transcriptVttAvailable: false }));
    await screen.findByTestId('dismiss-0');
    setupEpisodeMock(makeEpisode({
      transcriptAvailable: true, transcriptVttAvailable: false, pendingReviewMarkers: [],
    }));

    await user.click(screen.getByTestId('dismiss-0'));

    await screen.findByTestId('redetect-after-review');
    expect(screen.queryByTestId('regenerate-chapters-after-review')).toBeNull();
  });

  it('disables Regenerate chapters while a regeneration is in flight', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ transcriptAvailable: true, transcriptVttAvailable: true }));
    await screen.findByTestId('dismiss-0');
    setupEpisodeMock(makeEpisode({
      transcriptAvailable: true, transcriptVttAvailable: true,
      pendingReviewMarkers: [], chaptersRegenerating: true,
    }));

    await user.click(screen.getByTestId('dismiss-0'));

    const button = await screen.findByTestId('regenerate-chapters-after-review');
    await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(true));
  });

  it('does not offer it without a transcript to re-run detection on', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ transcriptAvailable: false }));
    await screen.findByTestId('dismiss-0');
    setupEpisodeMock(makeEpisode({ transcriptAvailable: false, pendingReviewMarkers: [] }));

    await user.click(screen.getByTestId('dismiss-0'));

    await waitFor(() => expect(mockSubmitCorrection).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.queryByTestId('held-for-review-section')).toBeNull());
    expect(screen.queryByTestId('held-review-cleared')).toBeNull();
  });
});

describe('Held for review: failed Approve and recut does not arm pendingRecutRef', () => {
  beforeEach(() => {
    mockSubmitCorrection.mockReset();
    mockReprocessEpisode.mockReset();
  });

  it('does not call recut after correction fails, and a subsequent Dismiss does not trigger recut', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ hasOriginalAudio: true }));

    await waitFor(() => {
      expect(screen.getByTestId('approve-recut-0')).toBeDefined();
    });

    // First click: Approve and recut - correction call fails.
    mockSubmitCorrection.mockRejectedValueOnce(new Error('network error'));
    await user.click(screen.getByTestId('approve-recut-0'));

    // Wait for error state to settle (saveStatus resets after error).
    await waitFor(() => {
      expect(mockSubmitCorrection).toHaveBeenCalledTimes(1);
    });
    // Recut must NOT have been called after the failed correction.
    expect(mockReprocessEpisode).not.toHaveBeenCalled();

    // Second action: Dismiss - correction succeeds, but recut must still not be called.
    mockSubmitCorrection.mockResolvedValue({});
    await user.click(screen.getByTestId('dismiss-0'));

    await waitFor(() => {
      expect(mockSubmitCorrection).toHaveBeenCalledTimes(2);
    });
    expect(mockReprocessEpisode).not.toHaveBeenCalled();
  });
});

describe('Held for review: stale reviewer trim', () => {
  it('hides confirm-trimmed when the proposal does not overlap the held span', async () => {
    const staleMarker = {
      ...heldMarker,
      reviewer_proposed_start: 500,
      reviewer_proposed_end: 600,
    };
    renderDetail(makeEpisode({
      hasOriginalAudio: true,
      pendingReviewMarkers: [staleMarker, secondHeldMarker],
    }));

    await waitFor(() => {
      expect(screen.getByTestId('approve-recut-0')).toBeDefined();
    });
    expect(screen.queryByTestId('approve-trimmed-0')).toBeNull();
  });
});

describe('Held for review: confirm label names the category', () => {
  it('labels an interaction marker "Confirm interaction", not "Confirm"', async () => {
    renderDetail(makeEpisode({
      hasOriginalAudio: true,
      pendingReviewMarkers: [{ ...heldMarker, category: 'interaction' }, secondHeldMarker],
    }));

    await waitFor(() => {
      expect(screen.getByTestId('approve-recut-0')).toBeDefined();
    });
    expect(screen.getByTestId('approve-recut-0').textContent).toBe('Confirm interaction');
    expect(screen.getByTestId('approve-recut-1').textContent).toBe('Confirm');
  });
});

describe('Held for review: per-action error isolation', () => {
  beforeEach(() => {
    mockSubmitCorrection.mockReset();
    mockReprocessEpisode.mockReset();
  });

  it('shows the error on only the invoked action when confirm-trimmed fails', async () => {
    const user = userEvent.setup();
    const trimmedMarker = {
      ...heldMarker,
      reviewer_proposed_start: 130,
      reviewer_proposed_end: 350,
    };
    renderDetail(makeEpisode({
      hasOriginalAudio: true,
      pendingReviewMarkers: [trimmedMarker, secondHeldMarker],
    }));

    await waitFor(() => {
      expect(screen.getByTestId('approve-trimmed-0')).toBeDefined();
    });

    mockSubmitCorrection.mockRejectedValueOnce(new Error('network error'));
    await user.click(screen.getByTestId('approve-trimmed-0'));

    await waitFor(() => {
      expect(screen.getByTestId('approve-trimmed-0').textContent).toBe('Error!');
    });
    expect(screen.getByTestId('approve-recut-0').textContent).toBe('Confirm');
    expect(screen.getByTestId('dismiss-0').textContent).toBe('Not ad');
  });

  it('a success on one action does not error the others', async () => {
    const user = userEvent.setup();
    const trimmedMarker = {
      ...heldMarker,
      reviewer_proposed_start: 130,
      reviewer_proposed_end: 350,
    };
    renderDetail(makeEpisode({
      hasOriginalAudio: true,
      pendingReviewMarkers: [trimmedMarker, secondHeldMarker],
    }));

    await waitFor(() => {
      expect(screen.getByTestId('approve-trimmed-0')).toBeDefined();
    });

    mockSubmitCorrection.mockResolvedValueOnce({});
    await user.click(screen.getByTestId('approve-trimmed-0'));

    await waitFor(() => {
      expect(screen.getByTestId('approve-trimmed-0').textContent).toBe('Saved!');
    });
    expect(screen.getByTestId('approve-recut-0').textContent).toBe('Confirm');
    expect(screen.getByTestId('dismiss-0').textContent).toBe('Not ad');
  });
});

// ---- Pass-through toggle (#746) ----

describe('Pass-through toggle', () => {
  beforeEach(() => {
    mockSetEpisodesPassthrough.mockReset();
    mockSetEpisodesPassthrough.mockResolvedValue({ updated: 1, queued: 1 });
  });

  it('sets pass-through with enabled=true when not yet enabled', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ passthroughEnabled: false }));
    await user.click(await screen.findByRole('button', { name: 'Reprocess' }));
    await user.click(screen.getByText('Set pass-through'));
    await waitFor(() => {
      expect(mockSetEpisodesPassthrough).toHaveBeenCalledWith('test-feed', ['ep-1'], true);
    });
  });

  it('shows the Pass-through chip for an episode processed in pass-through without the episode flag', async () => {
    renderDetail(makeEpisode({ passthroughEnabled: false, processedMode: 'passthrough' }));
    expect(await screen.findByText('Pass-through')).toBeTruthy();
  });

  it('clears pass-through with enabled=false when already enabled', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ passthroughEnabled: true }));
    await user.click(await screen.findByRole('button', { name: 'Reprocess' }));
    await user.click(screen.getByText('Clear pass-through'));
    await waitFor(() => {
      expect(mockSetEpisodesPassthrough).toHaveBeenCalledWith('test-feed', ['ep-1'], false);
    });
  });

  it('disables the whole reprocess menu, pass-through included, while the episode is processing', async () => {
    renderDetail(makeEpisode({ jobState: 'processing', status: 'processing' }));
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Reprocess' })).toHaveProperty('disabled', true);
    });
  });

  it('disables the toggle and explains why when the feed already runs pass-through', async () => {
    const user = userEvent.setup();
    const ep = makeEpisode({ passthroughEnabled: false });
    setupEpisodeMock(ep);
    (getFeed as ReturnType<typeof vi.fn>).mockResolvedValue({
      slug: 'test-feed', title: 'Feed', artworkUrl: null, processingMode: 'passthrough',
    });
    render(<QueryClientProvider client={makeClient()}><EpisodeDetail /></QueryClientProvider>);

    await user.click(await screen.findByRole('button', { name: 'Reprocess' }));
    const item = screen.getByRole('menuitem', { name: /^Set pass-through/ });
    expect(item).toHaveProperty('disabled', true);
    expect(item.getAttribute('title')).toBe('This feed already runs in pass-through mode');
  });

  it('hides the reprocess menu and says so when the feed is in direct mode', async () => {
    setupEpisodeMock(makeEpisode({ passthroughEnabled: false }));
    (getFeed as ReturnType<typeof vi.fn>).mockResolvedValue({
      slug: 'test-feed', title: 'Feed', artworkUrl: null, processingMode: 'direct',
    });
    render(<QueryClientProvider client={makeClient()}><EpisodeDetail /></QueryClientProvider>);
    expect(await screen.findByText('This feed is in direct mode, so its episodes are not processed.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Reprocess' })).toBeNull();
    expect(screen.queryByText('Set pass-through')).toBeNull();
  });

  it('notes that a reprocess processes the episode on a pass-through feed', async () => {
    setupEpisodeMock(makeEpisode({ passthroughEnabled: false }));
    (getFeed as ReturnType<typeof vi.fn>).mockResolvedValue({
      slug: 'test-feed', title: 'Feed', artworkUrl: null, processingMode: 'passthrough',
    });
    render(<QueryClientProvider client={makeClient()}><EpisodeDetail /></QueryClientProvider>);
    expect(await screen.findByText("Overrides this feed's pass-through.")).toBeTruthy();
  });

  it('hides Re-detect for a publisher transcript', async () => {
    const user = userEvent.setup();
    setupEpisodeMock(makeEpisode({ transcriptAvailable: false, transcriptSource: 'upstream' }));
    render(<QueryClientProvider client={makeClient()}><EpisodeDetail /></QueryClientProvider>);
    await user.click(await screen.findByRole('button', { name: 'Reprocess' }));
    expect(screen.queryByRole('menuitem', { name: /Re-detect ads/ })).toBeNull();
  });

  it('shows the Pass-through chip on the episode header when set', async () => {
    renderDetail(makeEpisode({ passthroughEnabled: true, pendingReviewMarkers: [] }));
    await waitFor(() => {
      expect(screen.getByText('Test Episode')).toBeDefined();
    });
    expect(screen.getByText('Pass-through')).toBeDefined();
  });

  it('omits the Pass-through chip when not set', async () => {
    renderDetail(makeEpisode({ passthroughEnabled: false, pendingReviewMarkers: [] }));
    await waitFor(() => {
      expect(screen.getByText('Test Episode')).toBeDefined();
    });
    expect(screen.queryByText('Pass-through')).toBeNull();
  });
});

describe('Publisher transcript badge', () => {
  it('shows for an upstream transcript', async () => {
    renderDetail(makeEpisode({ transcriptSource: 'upstream', pendingReviewMarkers: [] }));
    await screen.findByText('Publisher transcript');
  });

  it('is absent for a whisper transcript', async () => {
    renderDetail(makeEpisode({ transcriptSource: 'whisper', pendingReviewMarkers: [] }));
    await screen.findByText('Test Episode');
    expect(screen.queryByText('Publisher transcript')).toBeNull();
  });
});

// ---- EpisodeList chip tests ----

describe('EpisodeList: pending chip', () => {
  function makeEp(overrides: Partial<Episode> = {}): Episode {
    return {
      id: '1',
      title: 'Ep',
      published: '2026-01-01T00:00:00Z',
      status: 'completed',
      ...overrides,
    };
  }

  it('renders "N held" chip when pendingReviewCount > 0', () => {
    render(
      <EpisodeList
        episodes={[makeEp({ pendingReviewCount: 3 })]}
        feedSlug="test"
      />,
    );
    expect(screen.getByText('3 held')).toBeDefined();
  });

  it('does not render chip when pendingReviewCount is 0', () => {
    render(
      <EpisodeList
        episodes={[makeEp({ pendingReviewCount: 0 })]}
        feedSlug="test"
      />,
    );
    expect(screen.queryByText(/held/)).toBeNull();
  });

  it('does not render chip when pendingReviewCount is undefined', () => {
    render(
      <EpisodeList
        episodes={[makeEp()]}
        feedSlug="test"
      />,
    );
    expect(screen.queryByText(/held/)).toBeNull();
  });
});

describe('Short ask chip and header count', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('shows the chip on flagged markers and counts them in the header', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [
        { start: 10, end: 20, confidence: 0.9, detection_stage: 'claude', short_ask: true },
        { start: 100, end: 160, confidence: 0.9, detection_stage: 'claude' },
        { start: 300, end: 310, confidence: 0.9, detection_stage: 'claude', short_ask: false },
      ],
    }));
    await waitFor(() => expect(screen.getByText('Detected ads (3) \u00b7 Short asks (1)')).toBeDefined());
    expect(screen.getAllByText('Short ask')).toHaveLength(1);
    expect(screen.getByText('Short ask').getAttribute('title')).toBe(
      'Short host ask or sponsor thanks, trimmed to sentence edges',
    );
  });

  it('omits the chip and the count when no marker is flagged', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [{ start: 10, end: 40, confidence: 0.9, detection_stage: 'claude' }],
    }));
    await waitFor(() => expect(screen.getByText('Detected ads (1)')).toBeDefined());
    expect(screen.queryByText('Short ask')).toBeNull();
  });
});

describe('Differential status and corroboration badges', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders the corroboration badge on a corroborated marker', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [{
        start: 4160.9,
        end: 4477.0,
        confidence: 0.8,
        detection_stage: 'vad_gap',
        corroborated_by: 'transition_pair',
      }],
    }));
    await waitFor(() => expect(screen.getByText('Corroborated: transition')).toBeDefined());
  });

  it('omits the corroboration badge when corroborated_by is absent', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [{ start: 10, end: 40, confidence: 0.9, detection_stage: 'claude' }],
    }));
    await waitFor(() => expect(screen.getByText('Detected ads (1)')).toBeDefined());
    expect(screen.queryByText(/^Corroborated:/)).toBeNull();
  });

  it('labels dai_differential markers Cross-fetch', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [{ start: 100, end: 160, confidence: 0.95, detection_stage: 'dai_differential' }],
    }));
    await waitFor(() => expect(screen.getByText('Cross-fetch')).toBeDefined());
  });

  it('shows the cross-fetch header badge with the inserted-region count', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      daiDifferential: {
        status: 'ok',
        regions: [
          { start_s: 0, end_s: 30.5, kind: 'differential', corr: 0.2 },
          { start_s: 30.5, end_s: 4100.0, kind: 'identical', corr: 0.99 },
          { start_s: 4100.0, end_s: 4142.4, kind: 'differential', corr: 0.1 },
        ],
      },
    }));
    await waitFor(() => expect(screen.getByText('Cross-fetch: 2 inserted')).toBeDefined());
  });

  it('shows no-diff and failed states', async () => {
    const { unmount } = renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      daiDifferential: { status: 'no_differential', regions: [] },
    }));
    await waitFor(() => expect(screen.getByText('Cross-fetch: no diff')).toBeDefined());
    unmount();
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      daiDifferential: { status: 'error', regions: [], error: 'refetch timed out' },
    }));
    await waitFor(() => expect(screen.getByText('Cross-fetch: failed')).toBeDefined());
  });

  it('labels a held transcript gap with its stage and hold reason', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [{
        ...heldMarker,
        detection_stage: 'transcript_differential',
        hold_reason: 'transcript_differential_unreviewed',
      }],
    }));
    await waitFor(() => expect(screen.getByTestId('held-for-review-section')).toBeDefined());
    const section = within(screen.getByTestId('held-for-review-section'));
    expect(section.getByText('Transcript diff')).toBeDefined();
    const chip = section.getByTitle(
      'Missing from the upstream transcript, and no other detector confirmed it is an ad.');
    expect(chip.textContent).toBe('Upstream transcript omits this span');
  });

  it('renders the transcript corroboration badge', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [{ start: 10, end: 70, confidence: 0.9, detection_stage: 'claude',
        corroborated_by: 'transcript_differential' }],
    }));
    await waitFor(() => expect(screen.getByText('Corroborated: transcript')).toBeDefined());
  });

  it.each([
    [{ status: 'ok', coverage: 0.93, sourceType: 'text/vtt', spans: [
      { start: 10, end: 70, offsetConfirmed: true }, { start: 900, end: 915, offsetConfirmed: false }] },
    'Transcript diff: 2 gaps'],
    [{ status: 'ok', coverage: 0.97, sourceType: 'text/vtt', spans: [] }, 'Transcript diff: no gaps'],
    [{ status: 'unreliable', coverage: 0.3, sourceType: 'text/vtt', spans: [] }, 'Transcript diff: unreliable'],
    [{ status: 'empty', coverage: null, sourceType: 'text/vtt', spans: [] }, 'Transcript diff: empty'],
    [{ status: 'error', coverage: null, sourceType: null, spans: [] }, 'Transcript diff: failed'],
  ] as const)('shows the transcript diff header badge for %o', async (upstreamTranscript, label) => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      upstreamTranscript: { ...upstreamTranscript, spans: [...upstreamTranscript.spans] },
    }));
    await waitFor(() => expect(screen.getByText(label)).toBeDefined());
  });

  it('omits the transcript diff badge when the stage did not run', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      upstreamTranscript: { status: 'none', coverage: null, sourceType: null, spans: [] },
    }));
    await waitFor(() => expect(screen.getByText('Test Episode')).toBeDefined());
    expect(screen.queryByText(/^Transcript diff:/)).toBeNull();
  });

  it('omits the header badge when daiDifferential is absent', async () => {
    renderDetail(makeEpisode({ pendingReviewMarkers: [] }));
    await waitFor(() => expect(screen.getByText('Test Episode')).toBeDefined());
    expect(screen.queryByText(/^Cross-fetch:/)).toBeNull();
  });

  it('keeps confirmed reviewer markers unchanged without an abstention badge', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [{
        start: 10,
        end: 40,
        confidence: 0.9,
        reviewer_verdict: 'confirmed',
        reviewer_reasoning: 'The candidate is an ad.',
      }],
    }));
    await waitFor(() => expect(screen.getByText('Reviewer: confirmed')).toBeDefined());
    expect(screen.queryByText('Reviewer abstained')).toBeNull();
  });

  it('shows abstention reasoning while keeping an inconclusive marker held', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [{
        ...heldMarker,
        reviewer_verdict: 'inconclusive',
        reviewer_reasoning: 'The review did not have enough context.',
      }],
    }));
    await waitFor(() => expect(screen.getByTestId('held-for-review-section')).toBeDefined());
    expect(screen.getByText('Reviewer abstained')).toBeDefined();
    expect(screen.getByText('The review did not have enough context.')).toBeDefined();
    expect(screen.getByText('Over max duration')).toBeDefined();
  });
});

describe('New hold reasons: tooltip titles', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('shows the uncorroborated_tail title', async () => {
    renderDetail(makeEpisode({ pendingReviewMarkers: [{ ...heldMarker, hold_reason: 'uncorroborated_tail' }] }));
    await waitFor(() => expect(screen.getByTitle('Trailing ad with no audio evidence to back it')).toBeDefined());
  });

  it('shows the reviewer_contradiction title', async () => {
    renderDetail(makeEpisode({ pendingReviewMarkers: [{ ...heldMarker, hold_reason: 'reviewer_contradiction' }] }));
    await waitFor(() => expect(screen.getByTitle('The reviewer disagreed with the detected boundaries')).toBeDefined());
  });

  it('shows the reviewer boundary conflict title and reasoning', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [{
        ...heldMarker,
        hold_reason: 'reviewer_boundary_conflict',
        reviewer_reasoning: 'The candidate starts after the protected boundary.',
      }],
    }));
    await waitFor(() => expect(screen.getByTitle(
      'The reviewer proposed a boundary that crosses protected ad evidence')).toBeDefined());
    expect(screen.getByText('The candidate starts after the protected boundary.')).toBeDefined();
  });

  it('shows why inconclusive bounds were held', async () => {
    renderDetail(makeEpisode({ pendingReviewMarkers: [{
      ...heldMarker,
      hold_reason: 'reviewer_inconclusive_bounds',
      reviewer_reasoning: 'Reviewer abstained: missing boundary coverage.',
    }] }));
    await waitFor(() => expect(screen.getByTitle(
      'The reviewer could not verify both cut boundaries')).toBeDefined());
    expect(screen.getByText('Reviewer abstained: missing boundary coverage.')).toBeDefined();
  });

  it('labels a failed review hold and shows its reasoning', async () => {
    renderDetail(makeEpisode({ pendingReviewMarkers: [{
      ...heldMarker,
      hold_reason: 'reviewer_failed',
      reviewer_reasoning: 'Review unavailable: LLM call failed',
    }] }));
    await waitFor(() => expect(screen.getByText('Reviewer unavailable')).toBeDefined());
    expect(screen.getByTitle(
      'Reviewer unreachable, and no independent evidence backs the bounds')).toBeDefined();
    expect(screen.getByText('Review unavailable: LLM call failed')).toBeDefined();
  });

  it('shows why unverified pattern bounds were held', async () => {
    renderDetail(makeEpisode({ pendingReviewMarkers: [{
      ...heldMarker, hold_reason: 'estimated_pattern_bounds',
    }] }));
    await waitFor(() => expect(screen.getByText('Unverified pattern bounds')).toBeDefined());
    expect(screen.getByTitle(
      'Text-pattern bounds are estimated and lie outside the measured ad bounds',
    )).toBeDefined();
  });

  it('shows the no_splice_evidence title', async () => {
    renderDetail(makeEpisode({ pendingReviewMarkers: [{ ...heldMarker, hold_reason: 'no_splice_evidence' }] }));
    await waitFor(() => expect(screen.getByTitle('No splice artifact found at either edge')).toBeDefined());
  });

  it('labels the pass-2 review apart from the pass-1 reviewer note', async () => {
    const reason = 'Reviewer abstained: insufficient evidence. Original marker retained.';
    renderDetail(makeEpisode({ pendingReviewMarkers: [{
      ...heldMarker,
      hold_reason: 'reviewer_inconclusive_bounds',
      reviewer_reasoning: 'Reviewer abstained: transcript gap.',
      pass2_hold_review: { span: [1040, 1060], verdict: 'inconclusive', reason },
    }] }));
    await waitFor(() => expect(screen.getByText('Pass-2 review of 17:20-17:40:')).toBeDefined());
    expect(screen.getByText(`inconclusive. ${reason}`, { exact: false })).toBeDefined();
    expect(screen.getByText('Reviewer abstained: transcript gap.')).toBeDefined();
  });
});

describe('Held for review section: playback', () => {
  it('renders a play button per held row when original audio is retained', async () => {
    const ep = makeEpisode({
      pendingReviewMarkers: [heldMarker, { ...heldMarker, start: 400, end: 500 }],
    });
    renderDetail(ep);
    await waitFor(() => {
      expect(screen.getByTestId('held-for-review-section')).toBeDefined();
    });
    expect(screen.getAllByLabelText('Play this ad')).toHaveLength(2);
  });

  it('hides the play button when the original audio is gone', async () => {
    renderDetail(makeEpisode({ hasOriginalAudio: false }));
    await waitFor(() => {
      expect(screen.getByTestId('held-for-review-section')).toBeDefined();
    });
    expect(screen.queryByLabelText('Play this ad')).toBeNull();
  });
});

describe('Failure reason display', () => {
  it('shows the error panel for a permanently failed episode', async () => {
    renderDetail(makeEpisode({
      status: 'permanently_failed',
      error: 'Error code: 403 - Key limit exceeded (monthly limit)',
      pendingReviewMarkers: [],
    }));
    await waitFor(() => {
      expect(screen.getByText('Test Episode')).toBeDefined();
    });
    expect(screen.getByText('Processing failed permanently')).toBeDefined();
    expect(
      screen.getByText('Error code: 403 - Key limit exceeded (monthly limit)'),
    ).toBeDefined();
  });

  it('shows the error panel for a failed episode', async () => {
    renderDetail(makeEpisode({
      status: 'failed',
      error: 'Transcription failed: corrupt audio',
      pendingReviewMarkers: [],
    }));
    await waitFor(() => {
      expect(screen.getByText('Test Episode')).toBeDefined();
    });
    expect(screen.getByText('Processing failed')).toBeDefined();
    expect(screen.getByText('Transcription failed: corrupt audio')).toBeDefined();
  });

  it('does not show the panel for a completed episode', async () => {
    renderDetail(makeEpisode({ pendingReviewMarkers: [] }));
    await waitFor(() => {
      expect(screen.getByText('Test Episode')).toBeDefined();
    });
    expect(screen.queryByText('Processing failed')).toBeNull();
    expect(screen.queryByText('Processing failed permanently')).toBeNull();
  });

  it('does not show the panel when a failed episode has no error text', async () => {
    renderDetail(makeEpisode({ status: 'permanently_failed', error: null, pendingReviewMarkers: [] }));
    await waitFor(() => {
      expect(screen.getByText('Test Episode')).toBeDefined();
    });
    expect(screen.queryByText('Processing failed permanently')).toBeNull();
  });

  it('puts the error text on the status badge tooltip', async () => {
    renderDetail(makeEpisode({
      status: 'permanently_failed',
      error: 'Key limit exceeded',
      pendingReviewMarkers: [],
    }));
    await waitFor(() => {
      expect(screen.getByText('Test Episode')).toBeDefined();
    });
    expect(screen.getByTitle('Key limit exceeded')).toBeDefined();
  });
});

// ---- Issue #509: batch approve-and-recut ----

const secondHeldMarker = {
  ...heldMarker,
  start: 500,
  end: 620,
  reason: 'another sponsor read',
};

const confirmedHeldCorrection = {
  id: 1,
  correction_type: 'confirm' as const,
  original_bounds: { start: heldMarker.start, end: heldMarker.end },
  created_at: '2026-01-02T00:00:00Z',
};

describe('Held for review: batch approve (multiple held ads)', () => {
  beforeEach(() => {
    mockSubmitCorrection.mockReset();
    mockReprocessEpisode.mockReset();
    mockSubmitCorrection.mockResolvedValue(undefined);
    mockReprocessEpisode.mockResolvedValue(undefined);
  });

  it('approving one of several held ads submits the correction without recutting', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({
      hasOriginalAudio: true,
      pendingReviewMarkers: [heldMarker, secondHeldMarker],
    }));
    await screen.findByTestId('held-for-review-section');

    await user.click(screen.getByTestId('approve-recut-0'));
    await waitFor(() => expect(mockSubmitCorrection).toHaveBeenCalledTimes(1));
    expect(mockReprocessEpisode).not.toHaveBeenCalled();
  });

  it('multi-held approve button is labeled Approve, not Approve and recut', async () => {
    renderDetail(makeEpisode({
      hasOriginalAudio: true,
      pendingReviewMarkers: [heldMarker, secondHeldMarker],
    }));
    await screen.findByTestId('held-for-review-section');
    expect(screen.getByTestId('approve-recut-0').textContent).toBe('Confirm');
  });

  it('apply bar shows the approved count and fires exactly one recut', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({
      hasOriginalAudio: true,
      pendingReviewMarkers: [{ ...heldMarker, approved: true }, secondHeldMarker],
      corrections: [confirmedHeldCorrection],
    }));
    await screen.findByTestId('held-for-review-section');

    const applyBtn = await screen.findByTestId('apply-approved-recut');
    expect(applyBtn.textContent).toBe('Apply 1 confirmed and recut');

    await user.click(applyBtn);
    await waitFor(() =>
      expect(mockReprocessEpisode).toHaveBeenCalledWith('test-feed', 'ep-1', 'recut'));
    expect(mockReprocessEpisode).toHaveBeenCalledTimes(1);
  });

  it('no apply bar without original audio', async () => {
    renderDetail(makeEpisode({
      hasOriginalAudio: false,
      pendingReviewMarkers: [{ ...heldMarker, approved: true }, secondHeldMarker],
      corrections: [confirmedHeldCorrection],
    }));
    await screen.findByTestId('held-for-review-section');
    expect(screen.queryByTestId('apply-approved-recut')).toBeNull();
  });

  it('approving the last unreviewed held ad recuts in one tap', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({
      hasOriginalAudio: true,
      pendingReviewMarkers: [{ ...heldMarker, approved: true }, secondHeldMarker],
      corrections: [confirmedHeldCorrection],
    }));
    await screen.findByTestId('held-for-review-section');

    // The approved card has no buttons; the remaining card offers the
    // one-tap finish since its approval completes the set.
    const btn = screen.getByTestId('approve-recut-1');
    expect(btn.textContent).toBe('Confirm and recut');
    await user.click(btn);
    await waitFor(() =>
      expect(mockReprocessEpisode).toHaveBeenCalledWith('test-feed', 'ep-1', 'recut'));
  });

  it('single held ad keeps the one-tap approve and recut', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({
      hasOriginalAudio: true,
      pendingReviewMarkers: [heldMarker],
    }));
    await screen.findByTestId('held-for-review-section');

    await user.click(screen.getByTestId('approve-recut-0'));
    await waitFor(() =>
      expect(mockReprocessEpisode).toHaveBeenCalledWith('test-feed', 'ep-1', 'recut'));
  });
});


describe('Held for review: apply bar guards', () => {
  beforeEach(() => {
    mockSubmitCorrection.mockReset();
    mockReprocessEpisode.mockReset();
    mockSubmitCorrection.mockResolvedValue(undefined);
    mockReprocessEpisode.mockResolvedValue(undefined);
  });

  it('apply button is disabled while the episode is processing', async () => {
    renderDetail(makeEpisode({
      status: 'processing',
      jobState: 'processing',
      hasOriginalAudio: true,
      pendingReviewMarkers: [{ ...heldMarker, approved: true }, secondHeldMarker],
      corrections: [confirmedHeldCorrection],
    }));
    await screen.findByTestId('held-for-review-section');
    const applyBtn = screen.getByTestId('apply-approved-recut');
    expect(applyBtn).toHaveProperty('disabled', true);
  });

  it('apply button stays disabled after submit, until the refetch lands', async () => {
    // The POST only queues the run. Before the refetch, the cached status
    // still reads idle, so an un-awaited invalidate re-enabled the button
    // and a second click raced the processing lock.
    let releaseGet: () => void = () => {};
    const episode = makeEpisode({
      hasOriginalAudio: true,
      pendingReviewMarkers: [{ ...heldMarker, approved: true }, secondHeldMarker],
      corrections: [confirmedHeldCorrection],
    });
    renderDetail(episode);
    await screen.findByTestId('held-for-review-section');
    const applyBtn = await screen.findByTestId('apply-approved-recut');

    // Hold the refetch open so the window under test stays observable.
    (getEpisode as ReturnType<typeof vi.fn>).mockImplementation(
      () => new Promise((resolve) => {
        releaseGet = () => resolve({ ...episode, status: 'processing', jobState: 'processing' });
      }));
    applyBtn.click();

    await waitFor(() => expect(mockReprocessEpisode).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(applyBtn).toHaveProperty('disabled', true));
    releaseGet();
    // Still disabled once the refetch reports the episode as processing.
    await waitFor(() => expect(applyBtn).toHaveProperty('disabled', true));
    expect(mockReprocessEpisode).toHaveBeenCalledTimes(1);
  });

  it('legacy confirmed hold without the approved flag still counts', async () => {
    // Confirms recorded before 2.51.0 carry no marker flag; the correction
    // join is the fallback so their apply action does not disappear.
    renderDetail(makeEpisode({
      hasOriginalAudio: true,
      pendingReviewMarkers: [heldMarker],
      corrections: [confirmedHeldCorrection],
    }));
    await screen.findByTestId('held-for-review-section');
    const applyBtn = await screen.findByTestId('apply-approved-recut');
    expect(applyBtn.textContent).toBe('Apply 1 confirmed and recut');
  });
});

// ---- authoritative jobState eligibility ----

describe('Authoritative jobState eligibility', () => {
  beforeEach(() => {
    mockSubmitCorrection.mockReset();
    mockReprocessEpisode.mockReset();
    mockSubmitCorrection.mockResolvedValue(undefined);
    mockReprocessEpisode.mockResolvedValue(undefined);
  });

  it('disables the reprocess trigger and the apply-approved-recut button when jobState is queued', async () => {
    renderDetail(makeEpisode({
      jobState: 'queued',
      hasOriginalAudio: true,
      pendingReviewMarkers: [{ ...heldMarker, approved: true }, secondHeldMarker],
      corrections: [confirmedHeldCorrection],
    }));
    await screen.findByTestId('held-for-review-section');
    expect(screen.getByRole('button', { name: 'Reprocess' })).toHaveProperty('disabled', true);
    expect(screen.getByTestId('apply-approved-recut')).toHaveProperty('disabled', true);
  });

  it('keeps a jobState=idle pending episode actionable', async () => {
    renderDetail(makeEpisode({
      jobState: 'idle',
      status: 'pending',
      processedAt: null,
      pendingReviewMarkers: [],
    }));
    await waitFor(() => expect(screen.getByText('Test Episode')).toBeDefined());
    expect(screen.getByRole('button', { name: 'Process' })).toHaveProperty('disabled', false);
  });

  it('guards the reprocess handler so a double-click fires the mutation once', async () => {
    renderDetail(makeEpisode({
      hasOriginalAudio: true,
      pendingReviewMarkers: [{ ...heldMarker, approved: true }, secondHeldMarker],
      corrections: [confirmedHeldCorrection],
    }));
    const applyBtn = await screen.findByTestId('apply-approved-recut');
    // Two synchronous native clicks, before React commits the disabled prop
    // from the first mutate() call: the handler's own ref must catch it.
    applyBtn.click();
    applyBtn.click();
    await waitFor(() => expect(mockReprocessEpisode).toHaveBeenCalledTimes(1));
  });

  it('keeps the trigger labeled "Reprocess" and stays disabled once the refetch reports jobState=queued', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [] }));
    await waitFor(() => expect(screen.getByText('Test Episode')).toBeDefined());

    mockReprocessEpisode.mockResolvedValue({ message: 'queued', mode: 'full', jobState: 'queued' });
    setupEpisodeMock(makeEpisode({ pendingReviewMarkers: [], jobState: 'queued' }));

    await user.click(screen.getByRole('button', { name: 'Reprocess' }));
    await user.click(screen.getByText('Full reprocess'));

    await waitFor(() => expect(mockReprocessEpisode).toHaveBeenCalledWith('test-feed', 'ep-1', 'full'));
    await waitFor(() => {
      const trigger = screen.getByRole('button', { name: 'Reprocess' });
      expect(trigger).toHaveProperty('disabled', true);
    });
  });

  it('shows a "queued" status badge once the refetch reports jobState=queued', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ status: 'pending', processedAt: null, pendingReviewMarkers: [] }));
    await waitFor(() => expect(screen.getByText('Test Episode')).toBeDefined());

    mockReprocessEpisode.mockResolvedValue({ message: 'queued', mode: 'full', jobState: 'queued' });
    setupEpisodeMock(makeEpisode({
      status: 'pending', processedAt: null, pendingReviewMarkers: [], jobState: 'queued',
    }));

    await user.click(screen.getByRole('button', { name: 'Process' }));
    await user.click(screen.getByText('Full reprocess'));

    await waitFor(() => expect(mockReprocessEpisode).toHaveBeenCalledWith('test-feed', 'ep-1', 'full'));
    await waitFor(() => expect(screen.getByText('Queued')).toBeDefined());
  });

  it('invalidates the episodes list query (not just the detail) on reprocess success', async () => {
    const invalidateSpy = vi.spyOn(QueryClient.prototype, 'invalidateQueries');
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [] }));
    await waitFor(() => expect(screen.getByText('Test Episode')).toBeDefined());

    await user.click(screen.getByRole('button', { name: 'Reprocess' }));
    await user.click(screen.getByText('Full reprocess'));

    await waitFor(() => expect(mockReprocessEpisode).toHaveBeenCalled());
    await waitFor(() => {
      const keys = invalidateSpy.mock.calls.map((c) => (c[0] as { queryKey?: unknown[] })?.queryKey);
      expect(keys.some((k) => Array.isArray(k) && k[0] === 'episodes' && k[1] === 'test-feed')).toBe(true);
    });
    invalidateSpy.mockRestore();
  });
});

describe('Detected ads: inline audition', () => {
  it('renders a play button on each detected ad row when original audio exists', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [{ start: 10, end: 40, confidence: 0.9, detection_stage: 'claude' }],
      hasOriginalAudio: true,
    }));
    expect(await screen.findByText('Detected ads (1)')).not.toBeNull();
    expect(screen.getByRole('button', { name: 'Play this ad' })).not.toBeNull();
    // The shared windowed player must mount for detected-only episodes
    // (no held or rejected rows), or the button would silently no-op.
    expect(document.querySelector('audio[preload="metadata"]')).not.toBeNull();
  });

  it('renders no play button when the original audio is gone', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [{ start: 10, end: 40, confidence: 0.9, detection_stage: 'claude' }],
      hasOriginalAudio: false,
    }));
    expect(await screen.findByText('Detected ads (1)')).not.toBeNull();
    expect(screen.queryByRole('button', { name: 'Play this ad' })).toBeNull();
  });
});

describe('AdEditor detected marker metadata', () => {
  it('passes category and resolved action into the edit flow', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      transcript: 'available',
      adMarkers: [{
        start: 10, end: 40, confidence: 0.9, category: 'cross_promo',
        actionApplied: 'beep',
      }],
    }));

    await user.click(await screen.findByRole('button', { name: 'Edit ads' }));

    const editor = screen.getByTestId('ad-editor');
    expect(editor.getAttribute('data-category')).toBe('cross_promo');
    expect(editor.getAttribute('data-action-applied')).toBe('beep');
  });
});

describe('Segment category chips (#565)', () => {
  it('shows the category label on a detected ad marker', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [{ start: 10, end: 40, confidence: 0.9, detection_stage: 'claude', category: 'cross_promo' }],
    }));
    expect(await screen.findByText('Detected ads (1)')).not.toBeNull();
    expect(screen.getByText('Cross-promo')).not.toBeNull();
  });

  it('shows a muted Kept badge when actionApplied is keep', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [{ start: 10, end: 40, confidence: 0.9, detection_stage: 'claude', category: 'sponsor', actionApplied: 'keep' }],
    }));
    expect(await screen.findByText('Detected ads (1)')).not.toBeNull();
    expect(screen.getByText('Kept')).not.toBeNull();
  });

  it('omits the Kept badge when actionApplied is remove', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [{ start: 10, end: 40, confidence: 0.9, detection_stage: 'claude', category: 'sponsor', actionApplied: 'remove' }],
    }));
    expect(await screen.findByText('Detected ads (1)')).not.toBeNull();
    expect(screen.queryByText('Kept')).toBeNull();
  });

  it('shows a Marked badge, not Kept, when actionApplied is mark', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [{ start: 10, end: 40, confidence: 0.9, detection_stage: 'claude', category: 'sponsor', actionApplied: 'mark' }],
    }));
    expect(await screen.findByText('Detected ads (1)')).not.toBeNull();
    expect(screen.getByText('Marked')).not.toBeNull();
    expect(screen.queryByText('Kept')).toBeNull();
  });

  it('shows the category label on a Held for review row', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [{ ...heldMarker, category: 'self_promo' }],
    }));
    expect(await screen.findByTestId('held-for-review-section')).not.toBeNull();
    expect(screen.getByText('Self-promo')).not.toBeNull();
  });

  it('shows the category label and Kept badge on a Detections not cut row', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      rejectedAdMarkers: [{
        start: 5, end: 20, confidence: 0.4, category: 'interaction', actionApplied: 'keep',
      }],
    }));
    expect(await screen.findByText('Detections not cut (1)')).not.toBeNull();
    expect(screen.getByText('Interaction')).not.toBeNull();
    expect(screen.getByText('Kept')).not.toBeNull();
  });

  it('notes why an auto-closed Detections not cut row was closed and keeps its verdict buttons', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      rejectedAdMarkers: [{
        start: 0, end: 5.5, confidence: 0.4, category: 'sponsor', autoClosed: true, closedHoldReason: 'no_splice_evidence',
      }],
    }));
    expect((await screen.findByTestId('rejected-auto-closed-0')).textContent).toBe('Closed automatically: No splice evidence');
    expect(screen.getByRole('button', { name: /^Confirm/ })).not.toBeNull();
  });

  it('shows no auto-closed note on an ordinary Detections not cut row', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      rejectedAdMarkers: [{ start: 0, end: 5.5, confidence: 0.4, category: 'sponsor' }],
    }));
    expect(await screen.findByText('Detections not cut (1)')).not.toBeNull();
    expect(screen.queryByTestId('rejected-auto-closed-0')).toBeNull();
  });

  it('offers no verdict on a Detections not cut row its category leaves in', async () => {
    vi.mocked(getSettings).mockResolvedValue({
      llmProvider: { value: 'anthropic' }, segmentCategoryActions: { value: { intro: 'keep' } },
    } as Settings);
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      rejectedAdMarkers: [{ start: 0, end: 5.5, confidence: 0.4, category: 'intro' }],
    }));
    expect(await screen.findByTestId('rejected-kept-hint-0')).not.toBeNull();
    expect(screen.getByTestId('rejected-kept-hint-0').textContent).toMatch(/^Left in by its category/);
    expect(screen.queryByRole('button', { name: 'Confirm intro' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Keep' })).toBeNull();
  });

  it('offers a verdict on a Detections not cut row its category cuts', async () => {
    vi.mocked(getSettings).mockResolvedValue({
      llmProvider: { value: 'anthropic' }, segmentCategoryActions: { value: { intro: 'remove' } },
    } as Settings);
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      rejectedAdMarkers: [{ start: 0, end: 5.5, confidence: 0.4, category: 'intro' }],
    }));
    expect(await screen.findByRole('button', { name: 'Confirm intro' })).not.toBeNull();
    expect(screen.queryByTestId('rejected-kept-hint-0')).toBeNull();
  });

  it('names the detection a carved fragment came from', async () => {
    const carvedFrom = { start: 60, end: 120 };
    const hint = `Split from detection ${formatTimestamp(60)} - ${formatTimestamp(120)}`;
    renderDetail(makeEpisode({
      adMarkers: [{ start: 60, end: 90, confidence: 0.9, category: 'sponsor', carved_from: carvedFrom }],
      pendingReviewMarkers: [],
      rejectedAdMarkers: [{
        start: 90, end: 120, confidence: 0.9, category: 'sponsor', carved_from: carvedFrom,
      }],
    }));
    expect(await screen.findByText('Detections not cut (1)')).not.toBeNull();
    expect(screen.getAllByText(hint)).toHaveLength(2);
  });

  it('shows no carved hint on a marker that was not carved', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      rejectedAdMarkers: [{ start: 5, end: 20, confidence: 0.4, category: 'sponsor' }],
    }));
    expect(await screen.findByText('Detections not cut (1)')).not.toBeNull();
    expect(screen.queryByText(/^Split from detection /)).toBeNull();
  });
});

describe('Kept segments section (2.78.3)', () => {
  it('renders a row with the category and Kept badge when keptMarkers is populated', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      keptMarkers: [{ start: 127.8, end: 140.2, confidence: 0.9, category: 'intro', actionApplied: 'keep' }],
    }));
    expect(await screen.findByTestId('kept-segments-section')).not.toBeNull();
    expect(screen.getByText('Kept segments (1)')).not.toBeNull();
    expect(screen.getByText('Intro')).not.toBeNull();
    expect(screen.getByText('Kept')).not.toBeNull();
  });

  it('renders a Marked badge for a kept marker whose actionApplied is mark', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      keptMarkers: [{ start: 127.8, end: 140.2, confidence: 0.9, category: 'sponsor', actionApplied: 'mark' }],
    }));
    expect(await screen.findByTestId('kept-segments-section')).not.toBeNull();
    expect(screen.getByText('Marked')).not.toBeNull();
    expect(screen.queryByText('Kept')).toBeNull();
  });

  it('titles the section "Marked segments (N)" when every marker is mark', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      keptMarkers: [
        { start: 127.8, end: 140.2, confidence: 0.9, category: 'sponsor', actionApplied: 'mark' },
        { start: 300.0, end: 330.0, confidence: 0.8, category: 'self_promo', actionApplied: 'mark' },
      ],
    }));
    expect(await screen.findByText('Marked segments (2)')).not.toBeNull();
  });

  it('titles the section "Kept and marked segments (N)" for a mix of both', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      keptMarkers: [
        { start: 127.8, end: 140.2, confidence: 0.9, category: 'intro', actionApplied: 'keep' },
        { start: 300.0, end: 330.0, confidence: 0.8, category: 'sponsor', actionApplied: 'mark' },
      ],
    }));
    expect(await screen.findByText('Kept and marked segments (2)')).not.toBeNull();
  });

  it('offers a play button per row when the original audio is retained', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      hasOriginalAudio: true,
      adMarkers: [],
      keptMarkers: [
        { start: 127.8, end: 140.2, confidence: 0.9, category: 'intro', actionApplied: 'keep' },
        { start: 300.0, end: 330.0, confidence: 0.8, category: 'self_promo', actionApplied: 'keep' },
      ],
    }));
    await screen.findByTestId('kept-segments-section');

    expect(screen.getAllByRole('button', { name: /play|audition/i }).length).toBeGreaterThanOrEqual(2);
  });

  it('omits the play button when the original audio is gone', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      hasOriginalAudio: false,
      adMarkers: [],
      keptMarkers: [{ start: 127.8, end: 140.2, confidence: 0.9, category: 'intro', actionApplied: 'keep' }],
    }));
    const section = await screen.findByTestId('kept-segments-section');

    expect(within(section).queryAllByRole('button', { name: /play|audition/i })).toHaveLength(0);
  });

  it('renders nothing when keptMarkers is empty', async () => {
    renderDetail(makeEpisode({ pendingReviewMarkers: [], keptMarkers: [] }));
    await waitFor(() => {
      expect(screen.getByText('Test Episode')).not.toBeNull();
    });
    expect(screen.queryByTestId('kept-segments-section')).toBeNull();
    expect(screen.queryByText(/^Kept segments/)).toBeNull();
  });

  it('renders nothing when keptMarkers is absent', async () => {
    renderDetail(makeEpisode({ pendingReviewMarkers: [], keptMarkers: undefined }));
    await waitFor(() => {
      expect(screen.getByText('Test Episode')).not.toBeNull();
    });
    expect(screen.queryByTestId('kept-segments-section')).toBeNull();
  });

  it('does not also render kept segments under Detections not cut', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      keptMarkers: [{ start: 1562.5, end: 1600.0, confidence: 0.9, category: 'self_promo', actionApplied: 'keep' }],
      rejectedAdMarkers: [],
    }));
    expect(await screen.findByTestId('kept-segments-section')).not.toBeNull();
    expect(screen.queryByText(/Detections not cut/)).toBeNull();
  });
});

describe('Correction submit error toast (#565)', () => {
  beforeEach(() => {
    mockSubmitCorrection.mockReset();
    mockReprocessEpisode.mockReset();
  });

  it('surfaces the backend 409 message when a kept marker is corrected', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ hasOriginalAudio: true }));

    await waitFor(() => {
      expect(screen.getByTestId('dismiss-0')).toBeDefined();
    });

    mockSubmitCorrection.mockRejectedValueOnce(
      new Error('This segment is kept for this feed and cannot be corrected'),
    );
    await user.click(screen.getByTestId('dismiss-0'));

    expect(await screen.findByText(
      'This segment is kept for this feed and cannot be corrected',
    )).not.toBeNull();
  });

  it('dismissing the toast clears it', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ hasOriginalAudio: true }));

    await waitFor(() => {
      expect(screen.getByTestId('dismiss-0')).toBeDefined();
    });
    mockSubmitCorrection.mockRejectedValueOnce(new Error('Conflict'));
    await user.click(screen.getByTestId('dismiss-0'));
    await screen.findByText('Conflict');

    await user.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(screen.queryByText('Conflict')).toBeNull();
  });
});

describe('Partial detection (degraded pass-1)', () => {
  beforeEach(() => {
    mockReprocessEpisode.mockReset();
    mockReprocessEpisode.mockResolvedValue({});
  });

  it('shows the Partial detection pill and banner when partialDetection is set', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      partialDetection: { reason: 'Ad detection failed: Overloaded', windowsFailed: 2, windowsTotal: 5 },
    }));
    await waitFor(() => {
      expect(screen.getByText('Partial detection')).toBeDefined();
    });
    expect(screen.getByText(
      'AI detection failed. Ads were removed using pattern and cross-fetch evidence only, so some may remain.',
    )).toBeDefined();
  });

  it('does not show the pill or banner when partialDetection is null', async () => {
    renderDetail(makeEpisode({ pendingReviewMarkers: [], partialDetection: null }));
    await waitFor(() => {
      expect(screen.getByText('Test Episode')).toBeDefined();
    });
    expect(screen.queryByText('Partial detection')).toBeNull();
    expect(screen.queryByText(/AI detection failed/)).toBeNull();
  });

  it('the Re-detect ads button fires reprocess with mode llm', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      partialDetection: { reason: 'Ad detection failed: Overloaded', windowsFailed: 2, windowsTotal: 5 },
    }));
    await waitFor(() => {
      expect(screen.getByText('Partial detection')).toBeDefined();
    });
    await user.click(screen.getByRole('button', { name: 'Re-detect ads' }));
    await waitFor(() => {
      expect(mockReprocessEpisode).toHaveBeenCalledWith('test-feed', 'ep-1', 'llm');
    });
  });
});

describe('Incomplete window coverage', () => {
  it('names both passes and their counts when windows were lost', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      incompleteCoverage: {
        detection: { failed: 3, total: 13 },
        verification: { failed: 1, total: 12 },
      },
    }));
    await waitFor(() => {
      expect(screen.getByText(
        '3 of 13 detection windows failed and 1 of 12 verification windows failed; '
        + 'that part of the episode was not examined for ads.',
      )).toBeDefined();
    });
  });

  it('says nothing when coverage was complete', async () => {
    renderDetail(makeEpisode({ pendingReviewMarkers: [], incompleteCoverage: null }));
    await waitFor(() => {
      expect(screen.getByText('Test Episode')).toBeDefined();
    });
    expect(screen.queryByText(/windows failed/)).toBeNull();
  });
});

describe('Thinking setting fallback', () => {
  it('shows affected stages from the latest completed run without provider details', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      processingRuns: [
        {
          runNumber: 1,
          processedAt: '2026-01-01T00:00:00Z',
          status: 'completed',
          adsDetected: 0,
          processingDurationSeconds: null,
          errorMessage: null,
          inputTokens: 0,
          outputTokens: 0,
          llmCost: 0,
          stats: {
            thinkingNotices: [
              {
                pass: 'ad_detection_pass_1',
                provider: 'openai-compatible',
                model: 'private-model-name',
                requested: 'high',
                compatibility: 'unsupported',
                fallback: { maxTokens: 4096, temperature: 0, reasoningEffort: null },
              },
              {
                pass: 'ad_detection_pass_2',
                provider: 'openai-compatible',
                model: 'private-model-name',
                requested: 'high',
                compatibility: 'incompatible',
                fallback: { maxTokens: 4096, temperature: 0, reasoningEffort: null },
              },
            ],
          },
        },
      ],
    }));

    const notice = await screen.findByRole('status');
    expect(notice.textContent).toContain(
      'The requested thinking setting was not accepted for ad detection and verification. This run used provider defaults.',
    );
    expect(notice.textContent).not.toContain('openai-compatible');
    expect(notice.textContent).not.toContain('private-model-name');
  });

  it('uses the latest completed run and omits the notice when no completed run has one', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      processingRuns: [
        {
          runNumber: 1,
          processedAt: '2026-01-01T00:00:00Z',
          status: 'completed',
          adsDetected: 0,
          processingDurationSeconds: null,
          errorMessage: null,
          inputTokens: 0,
          outputTokens: 0,
          llmCost: 0,
          stats: {
            thinkingNotices: [
              {
                pass: 'ad_detection_pass_1',
                provider: 'unknown',
                model: 'redacted',
                requested: 'medium',
                compatibility: 'required',
                fallback: { maxTokens: 4096, temperature: 0, reasoningEffort: null },
              },
            ],
          },
        },
        {
          runNumber: 2,
          processedAt: '2026-01-02T00:00:00Z',
          status: 'completed',
          adsDetected: 0,
          processingDurationSeconds: null,
          errorMessage: null,
          inputTokens: 0,
          outputTokens: 0,
          llmCost: 0,
          stats: null,
        },
        {
          runNumber: 3,
          processedAt: '2026-01-03T00:00:00Z',
          status: 'failed',
          adsDetected: 0,
          processingDurationSeconds: null,
          errorMessage: 'failure',
          inputTokens: 0,
          outputTokens: 0,
          llmCost: 0,
          stats: {
            thinkingNotices: [
              {
                pass: 'chapter_generation',
                provider: 'unknown',
                model: 'redacted',
                requested: 1024,
                compatibility: 'required',
                fallback: { maxTokens: 300, temperature: 0.1, reasoningEffort: null },
              },
            ],
          },
        },
      ],
    }));

    await screen.findByText('Test Episode');
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('keeps audio verification and thinking notices when a chapter run is newer', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      processingRuns: [
        {
          runNumber: 1,
          processedAt: '2026-01-01T00:00:00Z',
          status: 'completed',
          adsDetected: 1,
          processingDurationSeconds: 30,
          errorMessage: null,
          inputTokens: 100,
          outputTokens: 20,
          llmCost: 0,
          stats: {
            mode: 'auto',
            verificationAdsCut: 2,
            thinkingNotices: [{
              pass: 'ad_detection_pass_1',
              provider: 'unknown',
              model: 'redacted',
              requested: 'high',
              compatibility: 'unsupported',
              fallback: { maxTokens: 4096, temperature: 0, reasoningEffort: null },
            }],
          },
        },
        {
          runNumber: 2,
          processedAt: '2026-01-02T00:00:00Z',
          status: 'completed',
          adsDetected: 0,
          processingDurationSeconds: 5,
          errorMessage: null,
          inputTokens: 0,
          outputTokens: 0,
          llmCost: 0,
          stats: { mode: 'chapters' },
        },
      ],
    }));

    expect(await screen.findByText(
      'Verified: a second scan found 2 more ads and cut them.',
    )).toBeTruthy();
    expect((await screen.findByRole('status')).textContent).toContain(
      'The requested thinking setting was not accepted for ad detection. This run used provider defaults.',
    );
  });
});

describe('Regenerate chapters: progress and result feedback', () => {
  beforeEach(() => {
    mockRegenerateChapters.mockReset();
  });

  async function openMenuAndRegenerate(user: ReturnType<typeof userEvent.setup>) {
    await screen.findByText('Test Episode');
    await user.click(screen.getByRole('button', { name: 'Reprocess' }));
    await user.click(screen.getByText('Regenerate chapters'));
  }

  it('disables native chapter regeneration and offers the settings route', async () => {
    vi.mocked(getSettings).mockResolvedValue({
      llmProvider: { value: 'typesafe' }, claudeModel: { value: 'jev-latest' },
    } as Settings);
    const user = userEvent.setup();
    renderDetail(makeEpisode({ transcriptAvailable: true, transcriptVttAvailable: true }));
    await screen.findByText('System One cannot generate chapters. Select a chat provider and model.');
    expect(screen.getByRole('link', { name: 'Open settings' }).getAttribute('href')).toBe('/settings');
    await user.click(screen.getByRole('button', { name: 'Reprocess' }));
    expect((screen.getByText('Regenerate chapters').closest('button') as HTMLButtonElement).disabled).toBe(true);
    await user.click(screen.getByText('Regenerate chapters'));
    expect(mockRegenerateChapters).not.toHaveBeenCalled();
  });

  it('keeps manual regeneration disabled while chapter settings load', async () => {
    let resolveSettings!: (value: Settings) => void;
    vi.mocked(getSettings).mockReturnValue(new Promise((resolve) => { resolveSettings = resolve; }));
    const user = userEvent.setup();
    renderDetail(makeEpisode({ transcriptVttAvailable: true }));
    await screen.findByText('Test Episode');
    await user.click(screen.getByRole('button', { name: 'Reprocess' }));
    const item = screen.getByText('Regenerate chapters').closest('button') as HTMLButtonElement;
    expect(item.disabled).toBe(true);
    expect(item.title).toBe('Loading chapter settings...');
    resolveSettings({ llmProvider: { value: 'anthropic' }, claudeModel: { value: 'claude-sonnet' } } as Settings);
    await waitFor(() => expect(item.disabled).toBe(false));
  });

  it('explains failed chapter settings and recovers through Retry', async () => {
    vi.mocked(getSettings).mockRejectedValue(new Error('Chapter settings unavailable'));
    const user = userEvent.setup();
    renderDetail(makeEpisode({ transcriptVttAvailable: true }));
    await screen.findByRole('alert');
    await user.click(screen.getByRole('button', { name: 'Reprocess' }));
    const item = screen.getByText('Regenerate chapters').closest('button') as HTMLButtonElement;
    expect(item.disabled).toBe(true);
    expect(item.title).toBe('Load chapter settings before regenerating chapters.');
    vi.mocked(getSettings).mockResolvedValue({ llmProvider: { value: 'anthropic' }, claudeModel: { value: 'claude-sonnet' } } as Settings);
    await user.click(screen.getByRole('button', { name: 'Retry chapter settings' }));
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
    await user.click(screen.getByRole('button', { name: 'Reprocess' }));
    expect((screen.getByText('Regenerate chapters').closest('button') as HTMLButtonElement).disabled).toBe(false);
  });

  it('shows the progress text once the menu closes while the call is pending', async () => {
    const user = userEvent.setup();
    let resolveRegenerate: () => void = () => {};
    mockRegenerateChapters.mockImplementation(
      () => new Promise<void>((resolve) => { resolveRegenerate = resolve; }),
    );
    renderDetail(makeEpisode({ pendingReviewMarkers: [], transcriptVttAvailable: true }));

    await openMenuAndRegenerate(user);

    // The menu (and its "Regenerate chapters" item) unmounted; the progress
    // text renders outside it, so this is the only remaining match.
    expect(await screen.findByText('Regenerating chapters...')).not.toBeNull();

    resolveRegenerate();
  });

  it('shows a confirmation once regeneration succeeds', async () => {
    const user = userEvent.setup();
    mockRegenerateChapters.mockResolvedValue({});
    renderDetail(makeEpisode({ pendingReviewMarkers: [], transcriptVttAvailable: true }));

    await openMenuAndRegenerate(user);

    expect(await screen.findByText('Chapters regenerated.')).not.toBeNull();
  });

  it('surfaces the API error message when regeneration fails', async () => {
    const user = userEvent.setup();
    mockRegenerateChapters.mockRejectedValueOnce(new Error('LLM request timed out'));
    renderDetail(makeEpisode({ pendingReviewMarkers: [], transcriptVttAvailable: true }));

    await openMenuAndRegenerate(user);

    expect(await screen.findByText('LLM request timed out')).not.toBeNull();
  });

  it('keeps the dropdown item disabled while regeneration is pending', async () => {
    const user = userEvent.setup();
    let resolveRegenerate: () => void = () => {};
    mockRegenerateChapters.mockImplementation(
      () => new Promise<void>((resolve) => { resolveRegenerate = resolve; }),
    );
    renderDetail(makeEpisode({ pendingReviewMarkers: [], transcriptVttAvailable: true }));

    await openMenuAndRegenerate(user);
    await screen.findByText('Regenerating chapters...');

    // Reopen the menu; a user who reopens it mid-flight should see it's busy.
    await user.click(screen.getByRole('button', { name: 'Reprocess' }));
    const menuItem = screen.getByText('Regenerate chapters').closest('button');
    expect(menuItem).toHaveProperty('disabled', true);

    resolveRegenerate();
  });
});

describe('Regenerate chapters: background run reported by the episode', () => {
  beforeEach(() => {
    mockRegenerateChapters.mockReset();
  });

  it('shows progress and disables the item while the episode reports a run in flight', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({
      pendingReviewMarkers: [], transcriptVttAvailable: true, chaptersRegenerating: true,
    }));

    expect(await screen.findByText('Regenerating chapters...')).not.toBeNull();
    await user.click(screen.getByRole('button', { name: 'Reprocess' }));
    const menuItem = screen.getByText('Regenerate chapters').closest('button');
    expect(menuItem).toHaveProperty('disabled', true);
  });

  it('shows the last failure the episode carries', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [], transcriptVttAvailable: true,
      chaptersRegenError: 'Failed to generate chapters',
    }));

    expect(await screen.findByText('Could not regenerate chapters: Failed to generate chapters')).not.toBeNull();
  });

  it('refetches the episode when the start is refused', async () => {
    const user = userEvent.setup();
    mockRegenerateChapters.mockRejectedValueOnce(new Error('Chapters are already being regenerated'));
    renderDetail(makeEpisode({ pendingReviewMarkers: [], transcriptVttAvailable: true }));
    await screen.findByText('Test Episode');
    // The 409 came from a run the cache did not know about; the refetch shows it.
    setupEpisodeMock(makeEpisode({
      pendingReviewMarkers: [], transcriptVttAvailable: true, chaptersRegenerating: true,
    }));

    await user.click(screen.getByRole('button', { name: 'Reprocess' }));
    await user.click(screen.getByText('Regenerate chapters'));

    expect(await screen.findByText('Regenerating chapters...')).not.toBeNull();
  });

  it('confirms only once a run started here has finished', async () => {
    const user = userEvent.setup();
    mockRegenerateChapters.mockResolvedValue({ status: 'started' });
    renderDetail(makeEpisode({ pendingReviewMarkers: [], transcriptVttAvailable: true }));
    await screen.findByText('Test Episode');
    // The refetch after the POST still reports the run in flight.
    setupEpisodeMock(makeEpisode({
      pendingReviewMarkers: [], transcriptVttAvailable: true, chaptersRegenerating: true,
    }));

    await user.click(screen.getByRole('button', { name: 'Reprocess' }));
    await user.click(screen.getByText('Regenerate chapters'));

    expect(await screen.findByText('Regenerating chapters...')).not.toBeNull();
    expect(screen.queryByText('Chapters regenerated.')).toBeNull();

    // The next poll sees it finished.
    setupEpisodeMock(makeEpisode({ pendingReviewMarkers: [], transcriptVttAvailable: true }));
    expect(await screen.findByText('Chapters regenerated.', {}, { timeout: 5000 })).not.toBeNull();
    expect(screen.queryByText('Regenerating chapters...')).toBeNull();
  });
});

// ---- Local feed episode metadata: season/episode seed from the API
// payload, not from parsing the episode id (#625)
// ----

// Local-feed episode edit is only rendered when the parent feed is local;
// renderDetail's shared getFeed stub omits feedType, so this describe block
// needs its own render helper that supplies one.
function renderLocalDetail(ep: EpisodeDetailType) {
  const client = makeClient();
  (getEpisode as ReturnType<typeof vi.fn>).mockResolvedValue(ep);
  (getFeed as ReturnType<typeof vi.fn>).mockResolvedValue({
    slug: 'test-feed', title: 'Feed', artworkUrl: null, feedType: 'local',
  });
  return render(
    <QueryClientProvider client={client}>
      <EpisodeDetail />
    </QueryClientProvider>,
  );
}

describe('Local feed episode metadata: season/episode seed from the API payload', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('seeds Season/Episode from seasonNumber/episodeNumber (not the id), and a title-only save posts those seeded values', async () => {
    const user = userEvent.setup();
    // id parses to season=1/episode=1; the payload says season=2/episode=7.
    // Before the fix, get_episode never echoed seasonNumber/episodeNumber,
    // so the form fell back to parsing the id and would show 1/1 here.
    const ep = makeEpisode({
      id: 's01e01',
      seasonNumber: 2,
      episodeNumber: 7,
      pendingReviewMarkers: [],
    });
    mockUpdateLocalEpisode.mockResolvedValue(ep);
    renderLocalDetail(ep);

    await screen.findByText('Edit metadata');

    const seasonInput = await screen.findByLabelText('Season') as HTMLInputElement;
    const episodeInput = screen.getByLabelText('Episode') as HTMLInputElement;
    expect(seasonInput.value).toBe('2');
    expect(episodeInput.value).toBe('7');

    // Title-only edit: season/episode inputs are left untouched.
    const titleInput = screen.getByLabelText('Title') as HTMLInputElement;
    await user.clear(titleInput);
    await user.type(titleInput, 'Renamed Episode');

    await user.click(screen.getByRole('button', { name: /Save metadata/ }));

    await waitFor(() => expect(mockUpdateLocalEpisode).toHaveBeenCalledTimes(1));
    const [, , payload] = mockUpdateLocalEpisode.mock.calls[0] as [string, string, { season?: number; episode?: number; title?: string }];
    // Must echo the payload-seeded values (2/7), not the id-parsed ones (1/1).
    expect(payload.season).toBe(2);
    expect(payload.episode).toBe(7);
    expect(payload.title).toBe('Renamed Episode');
  });
});

// ---- Original-audio player for unprocessed local episodes: the admin
// route (original.mp3) works since 2.93.2, but the detail page showed no
// player until a run completed. ----
describe('Original audio player for unprocessed local episodes', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders a player sourced from the original-audio route for a discovered local episode', async () => {
    const ep = makeEpisode({
      status: 'discovered', processedAt: null, hasOriginalAudio: true, pendingReviewMarkers: [],
    });
    renderLocalDetail(ep);
    await waitFor(() => expect(screen.getByText('Test Episode')).toBeDefined());

    const players = document.querySelectorAll('audio');
    const originalPlayer = Array.from(players).find(
      (el) => el.getAttribute('src') === '/api/v1/feeds/test-feed/episodes/ep-1/original.mp3',
    );
    expect(originalPlayer).toBeDefined();
    expect(screen.getByText(/ad removal hasn't run yet/i)).toBeDefined();
  });

  it('renders no player for a discovered episode on a subscribed (non-local) feed', async () => {
    const ep = makeEpisode({
      status: 'discovered', processedAt: null, hasOriginalAudio: true, pendingReviewMarkers: [],
    });
    renderDetail(ep);
    await waitFor(() => expect(screen.getByText('Test Episode')).toBeDefined());

    expect(document.querySelector('audio[src*="original.mp3"]')).toBeNull();
    expect(screen.queryByText(/ad removal hasn't run yet/i)).toBeNull();
  });

  it('renders no player for a once-processed local episode that is mid-reprocess (status back to pending, processedAt still set)', async () => {
    // Status cycles through pending/processing on reprocess but processedAt is never cleared, so
    // !processedAt stops this player claiming ad removal "hasn't run yet" for an already-processed copy.
    const ep = makeEpisode({
      status: 'pending', processedAt: '2025-06-01T00:00:00Z', hasOriginalAudio: true, pendingReviewMarkers: [],
    });
    renderLocalDetail(ep);
    await waitFor(() => expect(screen.getByText('Test Episode')).toBeDefined());

    expect(document.querySelector('audio[src*="original.mp3"]')).toBeNull();
    expect(screen.queryByText(/ad removal hasn't run yet/i)).toBeNull();
  });

  it('renders no player for a once-processed local episode that failed reprocessing', async () => {
    const ep = makeEpisode({
      status: 'failed', processedAt: '2025-06-01T00:00:00Z', hasOriginalAudio: true, pendingReviewMarkers: [],
    });
    renderLocalDetail(ep);
    await waitFor(() => expect(screen.getByText('Test Episode')).toBeDefined());

    expect(document.querySelector('audio[src*="original.mp3"]')).toBeNull();
    expect(screen.queryByText(/ad removal hasn't run yet/i)).toBeNull();
  });
});

describe('Process vs Reprocess label (single episode)', () => {
  beforeEach(() => {
    mockSubmitCorrection.mockReset();
    mockReprocessEpisode.mockReset();
  });

  it('labels the action button "Process" for a never-processed (discovered) episode', async () => {
    renderDetail(makeEpisode({ status: 'discovered', processedAt: null, pendingReviewMarkers: [] }));
    await waitFor(() => expect(screen.getByText('Test Episode')).toBeDefined());
    expect(screen.getByRole('button', { name: 'Process' })).toBeDefined();
    expect(screen.queryByRole('button', { name: 'Reprocess' })).toBeNull();
  });

  it('labels the action button "Process" for a never-processed (pending) episode', async () => {
    renderDetail(makeEpisode({ status: 'pending', processedAt: null, pendingReviewMarkers: [] }));
    await waitFor(() => expect(screen.getByText('Test Episode')).toBeDefined());
    expect(screen.getByRole('button', { name: 'Process' })).toBeDefined();
  });

  it('labels the action button "Process" for a never-processed episode deferred to the offline queue', async () => {
    // 'deferred' can happen before an episode's first run too, so status alone can't tell it from a
    // reprocess-queued episode; only processedAt can.
    renderDetail(makeEpisode({ status: 'deferred', processedAt: null, pendingReviewMarkers: [] }));
    await waitFor(() => expect(screen.getByText('Test Episode')).toBeDefined());
    expect(screen.getByRole('button', { name: 'Process' })).toBeDefined();
  });

  it('labels the action button "Reprocess" for an already-processed (completed) episode', async () => {
    renderDetail(makeEpisode({ status: 'completed', pendingReviewMarkers: [] }));
    await waitFor(() => expect(screen.getByText('Test Episode')).toBeDefined());
    expect(screen.getByRole('button', { name: 'Reprocess' })).toBeDefined();
    expect(screen.queryByRole('button', { name: 'Process' })).toBeNull();
  });

  it('labels the action button "Reprocess" for a failed episode (it was processed once)', async () => {
    renderDetail(makeEpisode({ status: 'failed', pendingReviewMarkers: [] }));
    await waitFor(() => expect(screen.getByText('Test Episode')).toBeDefined());
    expect(screen.getByRole('button', { name: 'Reprocess' })).toBeDefined();
  });

  it('labels the action button "Reprocess" for a reprocess-queued episode (status back to pending, processedAt still set)', async () => {
    // Reprocess flips status to pending/processing but never clears processedAt, so the episode must
    // keep reading "Reprocess" throughout, not regress to "Process".
    renderDetail(makeEpisode({ status: 'pending', processedAt: '2025-06-01T00:00:00Z', pendingReviewMarkers: [] }));
    await waitFor(() => expect(screen.getByText('Test Episode')).toBeDefined());
    expect(screen.getByRole('button', { name: 'Reprocess' })).toBeDefined();
    expect(screen.queryByRole('button', { name: 'Process' })).toBeNull();
  });

  it('carries the "Process" label into the dropdown menu\'s first entry for a never-processed episode', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ status: 'discovered', processedAt: null, pendingReviewMarkers: [] }));
    await waitFor(() => expect(screen.getByText('Test Episode')).toBeDefined());
    await user.click(screen.getByRole('button', { name: 'Process' }));
    expect(screen.getAllByText('Process').length).toBeGreaterThanOrEqual(2);
  });
});

describe('Download menu', () => {
  beforeEach(() => {
    mockDownloadEpisodeAudio.mockReset();
    mockDownloadEpisodeAudio.mockResolvedValue(undefined);
  });

  it('offers cut and original audio and downloads the chosen one', async () => {
    renderDetail(makeEpisode());
    await userEvent.click(await screen.findByRole('button', { name: 'Download' }));
    expect(screen.getByText('Cut audio')).toBeTruthy();
    await userEvent.click(screen.getByText('Original audio'));
    await waitFor(() => expect(mockDownloadEpisodeAudio).toHaveBeenCalledWith('test-feed', 'ep-1', 'original'));
  });

  it('keeps the last cut available while a reprocess is in flight', async () => {
    renderDetail(makeEpisode({ status: 'processing' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Download' }));
    expect(screen.getByText('Cut audio')).toBeTruthy();
  });

  it('shows the API error instead of leaving the page', async () => {
    mockDownloadEpisodeAudio.mockRejectedValueOnce(new Error('Original audio not retained for this episode'));
    renderDetail(makeEpisode());
    await userEvent.click(await screen.findByRole('button', { name: 'Download' }));
    await userEvent.click(screen.getByText('Original audio'));
    expect(await screen.findByText('Original audio not retained for this episode')).toBeTruthy();
  });

  it('hides the button when nothing is downloadable', async () => {
    renderDetail(makeEpisode({ hasOriginalAudio: false, processedAt: null, status: 'pending' }));
    await screen.findByText('Test Episode');
    expect(screen.queryByRole('button', { name: 'Download' })).toBeNull();
  });
});

describe('EpisodeDetail loading state', () => {
  it('shows a layout skeleton while loading, not a page spinner', () => {
    (getEpisode as ReturnType<typeof vi.fn>).mockReturnValue(new Promise(() => {}));
    (getFeed as ReturnType<typeof vi.fn>).mockReturnValue(new Promise(() => {}));
    const { container } = render(
      <QueryClientProvider client={makeClient()}>
        <EpisodeDetail />
      </QueryClientProvider>,
    );
    expect(screen.getByTestId('skeleton-page-header')).toBeDefined();
    // Both shapes: the file stubs LoadingSpinner, so check the stub and the real class.
    expect(screen.queryByTestId('spinner')).toBeNull();
    expect(container.querySelector('.animate-spin')).toBeNull();
  });
});

const LATEST_RUN_SPEND = {
  runId: 'run-1', inputTokens: 5000, outputTokens: 800, costUsd: '0.05',
  breakdownAvailable: true, hasUnknownCost: false,
};

describe('EpisodeDetail: run spend vs cumulative spend', () => {
  it('renders the latest run and the lifetime total as distinct figures', async () => {
    renderDetail(makeEpisode({
      latestRunSpend: LATEST_RUN_SPEND,
      cumulativeSpend: { inputTokens: 20000, outputTokens: 3000, costUsd: '0.21', hasUnknownCost: false },
    }));
    await screen.findByText('Test Episode');
    expect(screen.getByText(/Latest run:\s*\$0\.0500/)).toBeTruthy();
    expect(screen.getByText(/Total spend:\s*\$0\.2100/)).toBeTruthy();
    expect(screen.queryByText('Incomplete')).toBeNull();
  });

  it('shows the in-flight run separately from the last attempted one', async () => {
    renderDetail(makeEpisode({
      status: 'processing',
      jobState: 'processing',
      activeRunSpend: {
        runId: 'run-2', inputTokens: 100, outputTokens: 20, costUsd: '0.01',
        breakdownAvailable: true, hasUnknownCost: false,
      },
      latestRunSpend: LATEST_RUN_SPEND,
    }));
    await screen.findByText('Test Episode');
    expect(screen.getByText(/Active run:\s*\$0\.0100/)).toBeTruthy();
    expect(screen.getByText(/Latest run:\s*\$0\.0500/)).toBeTruthy();
  });

  it('labels a run amount as a known floor when part of it is unpriced', async () => {
    renderDetail(makeEpisode({
      latestRunSpend: { ...LATEST_RUN_SPEND, hasUnknownCost: true },
      cumulativeSpend: { inputTokens: 20000, outputTokens: 3000, costUsd: '0.21', hasUnknownCost: true },
    }));
    await screen.findByText('Test Episode');
    const latest = screen.getByTitle('The last attempted run, a failed one included');
    expect(latest.textContent).toMatch(/Latest run:\s*Known\s*\$0\.0500/);
    expect(screen.getAllByText('Incomplete').length).toBe(2);
  });

  it('labels the cumulative total "Recorded so far" while the episode is still processing', async () => {
    renderDetail(makeEpisode({
      status: 'processing',
      jobState: 'processing',
      latestRunSpend: LATEST_RUN_SPEND,
      cumulativeSpend: { inputTokens: 20000, outputTokens: 3000, costUsd: '0.21', hasUnknownCost: false },
    }));
    await screen.findByText('Test Episode');
    expect(screen.getByText(/Recorded so far:\s*\$0\.2100/)).toBeTruthy();
    expect(screen.queryByText(/Total spend:/)).toBeNull();
  });
});

describe('EpisodeDetail: stable Process vs Reprocess label', () => {
  it('reads "Reprocess" for a processed episode that is queued again', async () => {
    renderDetail(makeEpisode({
      status: 'pending', jobState: 'queued', processedAt: null, hasBeenProcessed: true,
    }));
    await screen.findByText('Test Episode');
    expect(screen.getAllByText('Reprocess').length).toBeGreaterThan(0);
    expect(screen.queryByText('Process')).toBeNull();
  });

  it('reads "Reprocess" after a failed reprocess of a processed episode', async () => {
    renderDetail(makeEpisode({
      status: 'failed', jobState: 'idle', processedAt: null, hasBeenProcessed: true,
    }));
    await screen.findByText('Test Episode');
    expect(screen.getAllByText('Reprocess').length).toBeGreaterThan(0);
  });

  it('reads "Process" for an episode that has never been processed', async () => {
    renderDetail(makeEpisode({
      status: 'pending', jobState: 'idle', processedAt: null, hasBeenProcessed: false,
    }));
    await screen.findByText('Test Episode');
    expect(screen.getAllByText('Process').length).toBeGreaterThan(0);
  });
});

describe('Held for review: correction that lands while the episode query is in error', () => {
  beforeEach(() => {
    mockSubmitCorrection.mockReset();
    mockReprocessEpisode.mockReset();
    mockReprocessEpisode.mockResolvedValue({});
  });

  it('still queues the recut when a failed poll re-renders the page mid-save', async () => {
    const user = userEvent.setup();
    const client = makeClient();
    setupEpisodeMock(makeEpisode({ hasOriginalAudio: true }));
    render(
      <QueryClientProvider client={client}>
        <EpisodeDetail />
      </QueryClientProvider>,
    );
    await waitFor(() => {
      expect(screen.getByTestId('approve-recut-0')).toBeDefined();
    });

    let releaseCorrection = () => {};
    mockSubmitCorrection.mockImplementation(
      () => new Promise((resolve) => { releaseCorrection = () => resolve({}); }),
    );
    await user.click(screen.getByTestId('approve-recut-0'));
    await waitFor(() => {
      expect(mockSubmitCorrection).toHaveBeenCalledTimes(1);
    });

    // The poll fails while the correction POST is still in flight.
    (getEpisode as ReturnType<typeof vi.fn>).mockRejectedValue(new Error('poll failed'));
    await client.invalidateQueries({ queryKey: ['episode', 'test-feed', 'ep-1'] });
    await screen.findByText('Could not load this episode.');

    releaseCorrection();
    await waitFor(() => {
      expect(mockReprocessEpisode).toHaveBeenCalledWith('test-feed', 'ep-1', 'recut');
    });

    // Back on a healthy poll: the saved correction must not have raised a toast.
    (getEpisode as ReturnType<typeof vi.fn>).mockResolvedValue(makeEpisode({ hasOriginalAudio: true }));
    await client.invalidateQueries({ queryKey: ['episode', 'test-feed', 'ep-1'] });
    await screen.findByText('Test Episode');
    expect(screen.queryByRole('button', { name: 'Dismiss' })).toBeNull();
  });
});

describe('Run controls while a job is in flight', () => {
  beforeEach(() => {
    mockSubmitCorrection.mockReset();
    mockReprocessEpisode.mockReset();
    mockSubmitCorrection.mockResolvedValue({});
    mockReprocessEpisode.mockResolvedValue({});
  });

  it('disables "Not ad" once the episode is queued, like its siblings', async () => {
    renderDetail(makeEpisode({ jobState: 'queued' }));
    await waitFor(() => {
      expect(screen.getByTestId('dismiss-0')).toHaveProperty('disabled', true);
    });
    expect(screen.getByTestId('approve-recut-0')).toHaveProperty('disabled', true);
  });

  it('explains on the reprocess trigger why it is disabled', async () => {
    renderDetail(makeEpisode({ jobState: 'queued', pendingReviewMarkers: [] }));
    const trigger = await screen.findByRole('button', { name: 'Reprocess' });
    expect(trigger.getAttribute('title')).toBe('This episode is already queued.');
  });

  it('reads "Reprocessing..." while the request is in flight', async () => {
    const user = userEvent.setup();
    mockReprocessEpisode.mockImplementation(() => new Promise(() => {}));
    renderDetail(makeEpisode({ pendingReviewMarkers: [] }));
    await user.click(await screen.findByRole('button', { name: 'Reprocess' }));
    await user.click(screen.getByRole('menuitem', { name: /^Reprocess/ }));
    expect(await screen.findByRole('button', { name: 'Reprocessing...' })).toBeDefined();
  });

  it('says why a chained recut was dropped when a run starts mid-save', async () => {
    const user = userEvent.setup();
    const ep = makeEpisode({ hasOriginalAudio: true });
    const client = makeClient();
    setupEpisodeMock(ep);
    let resolveCorrection: (value: unknown) => void = () => {};
    mockSubmitCorrection.mockImplementation(() => new Promise((resolve) => { resolveCorrection = resolve; }));
    render(
      <QueryClientProvider client={client}>
        <EpisodeDetail />
      </QueryClientProvider>,
    );

    await user.click(await screen.findByTestId('approve-recut-0'));
    await waitFor(() => expect(mockSubmitCorrection).toHaveBeenCalledTimes(1));

    (getEpisode as ReturnType<typeof vi.fn>).mockResolvedValue({ ...ep, jobState: 'processing' });
    await client.invalidateQueries({ queryKey: ['episode', 'test-feed', 'ep-1'] });
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Reprocess' })).toHaveProperty('disabled', true);
    });

    resolveCorrection({});
    await waitFor(() => {
      expect(screen.getByText('This episode is already processing.')).toBeDefined();
    });
    expect(mockReprocessEpisode).not.toHaveBeenCalled();
  });

  it('keys the cumulative spend label on jobState, not the stale status', async () => {
    const spend = { costUsd: '1.25', inputTokens: 100, outputTokens: 20, hasUnknownCost: false };
    renderDetail(makeEpisode({
      pendingReviewMarkers: [], jobState: 'processing', status: 'completed', cumulativeSpend: spend,
    }));
    expect(await screen.findByText(/Recorded so far/)).toBeDefined();
  });

  it('shows the total spend label when only the cached status still says processing', async () => {
    const spend = { costUsd: '1.25', inputTokens: 100, outputTokens: 20, hasUnknownCost: false };
    renderDetail(makeEpisode({
      pendingReviewMarkers: [], jobState: 'idle', status: 'processing', cumulativeSpend: spend,
    }));
    expect(await screen.findByText(/Total spend/)).toBeDefined();
  });
});

describe('Correction badges', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  const confirm = (origin?: 'user' | 'auto_pass2') => ({
    id: 1,
    correction_type: 'confirm' as const,
    original_bounds: { start: 10, end: 40 },
    created_at: '2026-01-01T00:00:00Z',
    origin,
  });

  it('labels a pass-2 auto-filed confirm Auto-approved', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [{ start: 10, end: 40, confidence: 0.9, detection_stage: 'claude' }],
      corrections: [confirm('auto_pass2')],
    }));
    await waitFor(() => expect(screen.getByText('Auto-approved')).toBeDefined());
    expect(screen.queryByText('Confirmed')).toBeNull();
  });

  it('labels a user confirm Confirmed', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [{ start: 10, end: 40, confidence: 0.9, detection_stage: 'claude' }],
      corrections: [confirm('user')],
    }));
    await waitFor(() => expect(screen.getByText('Confirmed')).toBeDefined());
    expect(screen.queryByText('Auto-approved')).toBeNull();
  });
});

describe('Detected ads: overlapping markers grouped into one block', () => {
  const overlapping: AdSegment[] = [
    { start: 1839.0, end: 2032.0, confidence: 0.9, detection_stage: 'claude', category: 'sponsor' },
    { start: 1992.8, end: 2160.3, confidence: 0.9, detection_stage: 'claude', category: 'self_promo' },
    { start: 2097.1, end: 2334.9, confidence: 0.9, detection_stage: 'claude', category: 'sponsor' },
  ];

  it('shows one collapsed block and reveals the member cards on expand', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: overlapping,
      hasOriginalAudio: true,
      transcript: 'hello',
      status: 'completed',
    }));
    expect(await screen.findByText('Detected ads (1 block, 3 segments)')).not.toBeNull();
    const toggle = screen.getByRole('button', { name: /3 segments/ });
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(screen.getAllByRole('button', { name: 'Play this ad' })).toHaveLength(1);
    expect(screen.queryByRole('button', { name: 'Edit this ad' })).toBeNull();

    await user.click(toggle);
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    expect(screen.getAllByRole('button', { name: 'Edit this ad' })).toHaveLength(3);
    expect(screen.getAllByRole('button', { name: 'Play this ad' })).toHaveLength(4);
  });

  it('keeps the plain count when no markers are grouped', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [overlapping[0], { ...overlapping[2], start: 3000, end: 3100 }],
      hasOriginalAudio: true,
    }));
    expect(await screen.findByText('Detected ads (2)')).not.toBeNull();
    expect(screen.queryByRole('button', { name: /segments/ })).toBeNull();
  });
});

describe('SponsorBlock submission line', () => {
  const sb = (submissions: unknown[]) => makeEpisode({
    sponsorBlock: {
      state: 'llm', attempts: 0, nextCheckAt: null, segmentCount: 0, note: null, lastError: null,
      submissions, submitAllowed: false,
    },
  } as Partial<EpisodeDetailType>);
  const seg = { start: 10, end: 40, category: 'sponsor', at: '2026-10-30T10:00:00Z' };

  it('shows the submitted count', async () => {
    renderDetail(sb([{ ...seg, status: 'submitted' }, { ...seg, start: 90, end: 120, status: 'submitted' }]));
    expect(await screen.findByText('Submitted to SponsorBlock: 2 segments')).not.toBeNull();
  });

  it('shows a failure with its detail', async () => {
    renderDetail(sb([{ ...seg, status: 'rate_limited', detail: 'HTTP 429' }]));
    expect(await screen.findByText('SponsorBlock submission rate limited: HTTP 429')).not.toBeNull();
  });
});

describe('Episode rating', () => {
  beforeEach(() => {
    mockRateEpisode.mockReset().mockResolvedValue({ rating: { value: 'down', notes: 'missed one', ratedAt: '2026-10-31T10:00:00Z' }, confirmedMarkers: 0, dismissedMarkers: 0 });
    mockClearRating.mockReset().mockResolvedValue(undefined);
  });

  it('saves a thumbs down with a comment', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode());
    expect(screen.queryByPlaceholderText(/What was wrong/)).toBeNull();
    await user.click(await screen.findByRole('radio', { name: 'Thumbs down' }));
    await user.type(screen.getByPlaceholderText(/What was wrong/), 'missed one');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mockRateEpisode).toHaveBeenCalledWith('test-feed', 'ep-1', 'down', 'missed one'));
    expect(await screen.findByText('Rating saved.')).not.toBeNull();
  });

  it('drops the comment on thumbs up and shows the confirmed count', async () => {
    const user = userEvent.setup();
    mockRateEpisode.mockResolvedValue({ rating: { value: 'up', notes: null, ratedAt: '2026-10-31T10:00:00Z' }, confirmedMarkers: 4, dismissedMarkers: 0 });
    renderDetail(makeEpisode({ rating: { value: 'down', notes: 'old note', ratedAt: '2026-10-30T10:00:00Z' } }));
    await user.click(await screen.findByRole('radio', { name: 'Thumbs up' }));
    expect(screen.queryByPlaceholderText(/What was wrong/)).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mockRateEpisode).toHaveBeenCalledWith('test-feed', 'ep-1', 'up', null));
    expect(await screen.findByText('Saved. 4 cut segments confirmed.')).not.toBeNull();
  });

  it('refreshes the pattern lists after a thumbs up that confirmed cuts, which can upvote AdSieve patterns', async () => {
    const invalidateSpy = vi.spyOn(QueryClient.prototype, 'invalidateQueries');
    const user = userEvent.setup();
    mockRateEpisode.mockResolvedValue({ rating: { value: 'up', notes: null, ratedAt: '2026-10-31T10:00:00Z' }, confirmedMarkers: 2, dismissedMarkers: 0 });
    renderDetail(makeEpisode({ rating: null }));
    await user.click(await screen.findByRole('radio', { name: 'Thumbs up' }));
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => {
      const keys = invalidateSpy.mock.calls.map((c) => (c[0] as { queryKey?: unknown[] })?.queryKey?.[0]);
      expect(keys).toContain('patterns');
      expect(keys).toContain('patternStats');
    });
    invalidateSpy.mockRestore();
  });

  it('shows the confirm option ticked on thumbs up and saves exactly as before', async () => {
    const user = userEvent.setup();
    mockRateEpisode.mockResolvedValue({ rating: { value: 'up', notes: null, ratedAt: '2026-10-31T10:00:00Z' }, confirmedMarkers: 2, dismissedMarkers: 0 });
    renderDetail(makeEpisode({ rating: null }));
    expect(screen.queryByRole('checkbox', { name: 'Confirm all cuts and dismiss held ones' })).toBeNull();
    await user.click(await screen.findByRole('radio', { name: 'Thumbs up' }));
    const box = screen.getByRole('checkbox', { name: 'Confirm all cuts and dismiss held ones' }) as HTMLInputElement;
    expect(box.checked).toBe(true);
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mockRateEpisode).toHaveBeenCalledWith('test-feed', 'ep-1', 'up', null));
    expect(await screen.findByText('Saved. 2 cut segments confirmed.')).not.toBeNull();
  });

  it('re-arms the confirm option when the thumb changes and hides it for a stored 5', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ rating: null }));
    await user.click(await screen.findByRole('radio', { name: 'Thumbs up' }));
    await user.click(screen.getByRole('checkbox', { name: 'Confirm all cuts and dismiss held ones' }));
    await user.click(screen.getByRole('radio', { name: 'Thumbs down' }));
    await user.click(screen.getByRole('radio', { name: 'Thumbs up' }));
    expect((screen.getByRole('checkbox', { name: 'Confirm all cuts and dismiss held ones' }) as HTMLInputElement).checked).toBe(true);
  });

  it('shows no confirm option while the stored rating is already up', async () => {
    renderDetail(makeEpisode({ rating: { value: 'up', notes: null, ratedAt: '2026-10-30T10:00:00Z' } }));
    await screen.findByRole('radio', { name: 'Thumbs up' });
    expect(screen.queryByRole('checkbox', { name: 'Confirm all cuts and dismiss held ones' })).toBeNull();
  });

  it('stores a thumbs up without confirming when the box is unticked', async () => {
    const user = userEvent.setup();
    mockRateEpisode.mockResolvedValue({ rating: { value: 'up', notes: null, ratedAt: '2026-10-31T10:00:00Z' }, confirmedMarkers: 0, dismissedMarkers: 0 });
    renderDetail(makeEpisode({ rating: null }));
    await user.click(await screen.findByRole('radio', { name: 'Thumbs up' }));
    await user.click(screen.getByRole('checkbox', { name: 'Confirm all cuts and dismiss held ones' }));
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mockRateEpisode).toHaveBeenCalledWith('test-feed', 'ep-1', 'up', null, false));
    expect(await screen.findByText('Rating saved.')).not.toBeNull();
  });

  it('reports dismissed held segments after a thumbs up', async () => {
    const user = userEvent.setup();
    mockRateEpisode.mockResolvedValue({ rating: { value: 'up', notes: null, ratedAt: '2026-10-31T10:00:00Z' }, confirmedMarkers: 2, dismissedMarkers: 1 });
    renderDetail(makeEpisode({ rating: { value: 'down', notes: 'old note', ratedAt: '2026-10-30T10:00:00Z' } }));
    await user.click(await screen.findByRole('radio', { name: 'Thumbs up' }));
    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Saved. 2 cut segments confirmed, 1 held segment dismissed.')).not.toBeNull();
  });

  it('omits the zero confirmed count when only held segments were dismissed', async () => {
    const user = userEvent.setup();
    mockRateEpisode.mockResolvedValue({ rating: { value: 'up', notes: null, ratedAt: '2026-10-31T10:00:00Z' }, confirmedMarkers: 0, dismissedMarkers: 2 });
    renderDetail(makeEpisode({ rating: null }));
    await user.click(await screen.findByRole('radio', { name: 'Thumbs up' }));
    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Saved. 2 held segments dismissed.')).not.toBeNull();
  });

  describe('?rate= from a feed link', () => {
    const FIVE = { rating: { value: 'up', notes: null, ratedAt: '2026-10-31T10:00:00Z' }, confirmedMarkers: 1, dismissedMarkers: 0 };

    beforeEach(() => { routeSearch.value = 'rate=up'; });
    afterEach(() => { routeSearch.value = ''; });

    it('applies the rating once with no notes, confirms with Undo and strips the parameter', async () => {
      mockRateEpisode.mockResolvedValue(FIVE);
      renderDetail(makeEpisode({ rating: null }));
      expect(await screen.findByText('Rated thumbs up from the feed link')).not.toBeNull();
      expect(mockRateEpisode).toHaveBeenCalledTimes(1);
      expect(mockRateEpisode).toHaveBeenCalledWith('test-feed', 'ep-1', 'up', null);
      expect(routeSearch.value).toBe('');
      expect(screen.getByRole('button', { name: 'Undo' })).not.toBeNull();
    });

    it('Undo restores the rating the episode had before the link', async () => {
      const user = userEvent.setup();
      const THREE = { rating: { value: 'down', notes: 'missed one', ratedAt: '2026-10-31T11:00:00Z' }, confirmedMarkers: 0, dismissedMarkers: 0 };
      mockRateEpisode.mockResolvedValueOnce(FIVE).mockResolvedValueOnce(THREE);
      renderDetail(makeEpisode({ rating: { value: 'down', notes: 'missed one', ratedAt: '2026-10-30T10:00:00Z' } }));
      await user.click(await screen.findByRole('button', { name: 'Undo' }));
      await waitFor(() => expect(mockRateEpisode).toHaveBeenLastCalledWith('test-feed', 'ep-1', 'down', 'missed one'));
      expect(await screen.findByText('Restored thumbs down')).not.toBeNull();
      expect(mockClearRating).not.toHaveBeenCalled();
      expect(screen.queryByRole('button', { name: 'Undo' })).toBeNull();
    });

    it('Undo clears the rating when there was none', async () => {
      const user = userEvent.setup();
      mockRateEpisode.mockResolvedValue(FIVE);
      renderDetail(makeEpisode({ rating: null }));
      await user.click(await screen.findByRole('button', { name: 'Undo' }));
      await waitFor(() => expect(mockClearRating).toHaveBeenCalledWith('test-feed', 'ep-1'));
      expect(await screen.findByText('Rating cleared.')).not.toBeNull();
      expect(screen.queryByRole('button', { name: 'Undo' })).toBeNull();
    });

    it('only reports when the episode already has that rating', async () => {
      renderDetail(makeEpisode({ rating: { value: 'up', notes: null, ratedAt: '2026-10-30T10:00:00Z' } }));
      expect(await screen.findByText('Already rated thumbs up')).not.toBeNull();
      expect(mockRateEpisode).not.toHaveBeenCalled();
      expect(routeSearch.value).toBe('');
    });

    it('does nothing while the episode is not completed', async () => {
      renderDetail(makeEpisode({ status: 'processing', rating: null }));
      await screen.findByText('Test Episode');
      expect(mockRateEpisode).not.toHaveBeenCalled();
      expect(routeSearch.value).toBe('rate=up');
    });

    it('accepts the legacy 5 as up and 1 to 4 as down', async () => {
      routeSearch.value = 'rate=5';
      mockRateEpisode.mockResolvedValue(FIVE);
      renderDetail(makeEpisode({ rating: null }));
      await waitFor(() => expect(mockRateEpisode).toHaveBeenCalledWith('test-feed', 'ep-1', 'up', null));
    });

    it('applies ?rate=down, focuses the comment box and offers Undo', async () => {
      routeSearch.value = 'rate=down';
      mockRateEpisode.mockResolvedValue({ rating: { value: 'down', notes: null, ratedAt: '2026-10-31T10:00:00Z' }, confirmedMarkers: 0, dismissedMarkers: 0 });
      renderDetail(makeEpisode({ rating: null }));
      expect(await screen.findByText('Rated thumbs down from the feed link')).not.toBeNull();
      expect(mockRateEpisode).toHaveBeenCalledWith('test-feed', 'ep-1', 'down', null);
      await waitFor(() => expect(document.activeElement).toBe(screen.getByPlaceholderText(/What was wrong/)));
      expect(screen.getByRole('button', { name: 'Undo' })).not.toBeNull();
    });

    it('treats legacy ?rate=3 as thumbs down', async () => {
      routeSearch.value = 'rate=3';
      mockRateEpisode.mockResolvedValue({ rating: { value: 'down', notes: null, ratedAt: '2026-10-31T10:00:00Z' }, confirmedMarkers: 0, dismissedMarkers: 0 });
      renderDetail(makeEpisode({ rating: null }));
      await waitFor(() => expect(mockRateEpisode).toHaveBeenCalledWith('test-feed', 'ep-1', 'down', null));
    });

    it('ignores an unknown value', async () => {
      routeSearch.value = 'rate=9';
      renderDetail(makeEpisode({ rating: null }));
      await screen.findByText('Not rated yet');
      expect(mockRateEpisode).not.toHaveBeenCalled();
    });
  });

  it('marks the chosen thumb with aria-checked and moves with the arrow keys', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ rating: null }));
    const up = await screen.findByRole('radio', { name: 'Thumbs up' });
    up.focus();
    await user.keyboard('{ArrowRight}');
    expect(up.getAttribute('aria-checked')).toBe('true');
    await user.keyboard('{ArrowRight}');
    const down = screen.getByRole('radio', { name: 'Thumbs down' });
    expect(down.getAttribute('aria-checked')).toBe('true');
    expect(up.getAttribute('aria-checked')).toBe('false');
    expect(document.activeElement).toBe(down);
  });

  it('shows the current rating and clears it', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ rating: { value: 'down', notes: 'bad cut', ratedAt: '2026-10-30T10:00:00Z' } }));
    expect(await screen.findByText('Current rating: thumbs down')).not.toBeNull();
    expect((screen.getByPlaceholderText(/What was wrong/) as HTMLTextAreaElement).value).toBe('bad cut');
    await user.click(screen.getByRole('button', { name: 'Clear' }));
    await waitFor(() => expect(mockClearRating).toHaveBeenCalledWith('test-feed', 'ep-1'));
  });
});

describe('Submit to SponsorBlock dialog', () => {
  const sbEpisode = makeEpisode({
    sponsorBlock: {
      state: 'llm', attempts: 0, nextCheckAt: null, segmentCount: 0, note: null, lastError: null,
      submissions: [], submitAllowed: true,
    },
  } as Partial<EpisodeDetailType>);
  const candidates = {
    allowed: true,
    reason: null,
    segments: [
      { start: 10, end: 40, category: 'sponsor', sbCategory: 'sponsor', evidence: ['fingerprint', 'text pattern'], submission: null },
      { start: 125, end: 150, category: 'sponsor', sbCategory: 'sponsor', evidence: ['llm'], submission: null },
      { start: 300, end: 330, category: 'sponsor', sbCategory: 'sponsor', evidence: [],
        submission: { start: 300, end: 330, category: 'sponsor', status: 'submitted', at: '2026-10-30T10:00:00Z' } },
    ],
  };

  beforeEach(() => {
    mockGetCandidates.mockReset().mockResolvedValue(candidates);
    mockSubmitSb.mockReset().mockResolvedValue({ results: [] });
  });

  it('hides the button when submissions are not allowed', async () => {
    renderDetail(makeEpisode());
    await screen.findByText('Rate this episode');
    expect(screen.queryByRole('button', { name: 'Submit to SponsorBlock' })).toBeNull();
  });

  it('renders a disabled button with the block reason on a blocked YouTube episode', async () => {
    renderDetail(makeEpisode({
      sponsorBlock: {
        state: 'llm', attempts: 0, nextCheckAt: null, segmentCount: 0, note: null, lastError: null,
        submissions: [], submitAllowed: false, submitBlockReason: 'disabled',
      },
    } as Partial<EpisodeDetailType>));
    const btn = await screen.findByRole('button', { name: 'Submit to SponsorBlock' }) as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
    expect(await screen.findByText(/SponsorBlock submissions are turned off/)).not.toBeNull();
  });

  it('lists segments unchecked, gates the submit button and posts the chosen ones', async () => {
    const user = userEvent.setup();
    renderDetail(sbEpisode);
    await user.click(await screen.findByRole('button', { name: 'Submit to SponsorBlock' }));
    const dialog = await screen.findByRole('dialog');
    expect(await within(dialog).findByText('0:10 - 0:40')).not.toBeNull();
    expect(within(dialog).getByText('fingerprint, text pattern')).not.toBeNull();
    const boxes = within(within(dialog).getByRole('list')).getAllByRole('checkbox') as HTMLInputElement[];
    expect(boxes.map((b) => b.checked)).toEqual([false, false, false]);
    expect(boxes[2].disabled).toBe(true);
    expect(within(dialog).getByText('Submitted')).not.toBeNull();
    const submit = within(dialog).getByRole('button', { name: 'Submit 0 segments' });
    expect((submit as HTMLButtonElement).disabled).toBe(true);
    await user.click(boxes[1]);
    const ready = within(dialog).getByRole('button', { name: 'Submit 1 segment' });
    expect((ready as HTMLButtonElement).disabled).toBe(false);
    mockSubmitSb.mockResolvedValue({ results: [{ start: 125, end: 150, category: 'sponsor', status: 'submitted', at: 'x' }] });
    await user.click(ready);
    await waitFor(() => expect(mockSubmitSb).toHaveBeenCalledWith('test-feed', 'ep-1', [{ start: 125, end: 150 }]));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('shows the reason in words when the server disallows submission', async () => {
    const user = userEvent.setup();
    mockGetCandidates.mockResolvedValue({ allowed: false, reason: 'community_marks', segments: [] });
    renderDetail(sbEpisode);
    await user.click(await screen.findByRole('button', { name: 'Submit to SponsorBlock' }));
    const dialog = await screen.findByRole('dialog');
    expect(await within(dialog).findByText(/already has community SponsorBlock marks/)).not.toBeNull();
    expect(within(dialog).queryByRole('button', { name: /^Submit \d/ })).toBeNull();
  });

  it('says SponsorBlock is unreachable on service_down', async () => {
    const user = userEvent.setup();
    mockGetCandidates.mockResolvedValue({ allowed: false, reason: 'service_down', segments: [] });
    renderDetail(sbEpisode);
    await user.click(await screen.findByRole('button', { name: 'Submit to SponsorBlock' }));
    const dialog = await screen.findByRole('dialog');
    expect(await within(dialog).findByText('SponsorBlock is unreachable right now. Try again later.')).not.toBeNull();
  });
});

describe('SponsorBlock voting notice and EpisodeRating copy', () => {
  const sbMarker = {
    start: 100, end: 160, confidence: 1, category: 'sponsor' as const, reason: 'SponsorBlock sponsor',
    detection_stage: 'sponsorblock' as const, source: 'sponsorblock' as const, sb_uuid: 'sb-1', sbOwn: false, sbVote: null,
  };

  it('hides per-segment vote buttons and renders the section notice when voting is disabled', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [sbMarker],
      sponsorBlock: {
        state: 'done', attempts: 1, nextCheckAt: null, segmentCount: 1, note: null, lastError: null,
        voteAllowed: false, voteBlockReason: 'disabled',
      },
    }));
    expect(await screen.findByText(/SponsorBlock voting is off\./)).not.toBeNull();
    const link = screen.getByRole('link', { name: 'Enable in YouTube settings' });
    expect(link.getAttribute('href')).toBe('/settings#youtube');
    expect(screen.queryByRole('button', { name: 'Upvote this segment' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Downvote this segment' })).toBeNull();
    expect(screen.queryByText(/Also upvotes this episode's SponsorBlock segments/)).toBeNull();
  });

  it('notes SponsorBlock auto-upvote on EpisodeRating when voting is allowed and votable segments exist', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [sbMarker],
      sponsorBlock: {
        state: 'done', attempts: 1, nextCheckAt: null, segmentCount: 1, note: null, lastError: null,
        voteAllowed: true, voteBlockReason: null,
      },
    }));
    expect(await screen.findByText(/Also upvotes this episode's SponsorBlock segments\./)).not.toBeNull();
    expect(screen.getByRole('button', { name: 'Upvote this segment' })).not.toBeNull();
  });
});

describe('Reprocess menu wording follows the feed type', () => {
  it('describes the YouTube modes on a YouTube feed', async () => {
    const user = userEvent.setup();
    setupEpisodeMock(makeEpisode({ transcriptAvailable: true }));
    (getFeed as ReturnType<typeof vi.fn>).mockResolvedValue({
      slug: 'test-feed', title: 'Feed', artworkUrl: null, feedType: 'youtube',
    });
    render(
      <QueryClientProvider client={makeClient()}>
        <EpisodeDetail />
      </QueryClientProvider>,
    );
    await screen.findByTestId('dismiss-0');
    await user.click(screen.getByRole('button', { name: 'Reprocess' }));
    expect(await screen.findByText('SponsorBlock marks + patterns')).toBeTruthy();
    expect(screen.getByText('Marks + AI, skip patterns')).toBeTruthy();
    expect(screen.getByText('Keep transcript, add AI detection')).toBeTruthy();
    expect(screen.queryByText('Use patterns + AI')).toBeNull();
  });

  it('keeps the patterns + AI wording on a normal feed', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ transcriptAvailable: true }));
    await screen.findByTestId('dismiss-0');
    await user.click(screen.getByRole('button', { name: 'Reprocess' }));
    expect(await screen.findByText('Use patterns + AI')).toBeTruthy();
    expect(screen.getByText('Skip patterns, AI only')).toBeTruthy();
    expect(screen.getByText('Keep transcript, re-cut')).toBeTruthy();
  });
});

describe('Awaiting approval', () => {
  beforeEach(() => {
    mockApproveEpisode.mockReset();
    mockApproveEpisode.mockResolvedValue({});
  });

  it('shows the badge and Approve and publish button only while awaiting', async () => {
    renderDetail(makeEpisode({ awaitingApproval: true, pendingReviewMarkers: [] }));
    expect(await screen.findByText('Awaiting approval')).toBeDefined();
    expect(screen.getByRole('button', { name: 'Approve and publish' })).toBeDefined();
  });

  it('hides both once the episode is approved', async () => {
    renderDetail(makeEpisode({ awaitingApproval: false, pendingReviewMarkers: [] }));
    await screen.findByText('Test Episode');
    expect(screen.queryByText('Awaiting approval')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Approve and publish' })).toBeNull();
  });

  it('calls the approve route and refetches the episode', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ awaitingApproval: true, pendingReviewMarkers: [] }));
    await user.click(await screen.findByRole('button', { name: 'Approve and publish' }));
    await waitFor(() => expect(mockApproveEpisode).toHaveBeenCalledWith('test-feed', 'ep-1'));
    await waitFor(() => expect((getEpisode as ReturnType<typeof vi.fn>).mock.calls.length).toBeGreaterThan(1));
  });

  it('gives the held section an anchor id', async () => {
    renderDetail(makeEpisode());
    const section = await screen.findByTestId('held-for-review-section');
    expect(section.id).toBe('held-for-review-section');
  });
});

describe('Regenerate chapters: LLM provider None', () => {
  beforeEach(() => {
    mockRegenerateChapters.mockReset();
    vi.mocked(getSettings).mockResolvedValue({
      llmProvider: { value: 'none' }, llmEnabled: false,
    } as Settings);
  });

  it('disables the action and says why, without calling the API', async () => {
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [], transcriptVttAvailable: true }));
    await screen.findByText('Test Episode');
    expect(screen.queryByText(/Regenerate chapters is unavailable/)).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Reprocess' }));
    const item = await waitFor(() => {
      const el = screen.getByText('Regenerate chapters').closest('button') as HTMLButtonElement;
      expect(el.disabled).toBe(true);
      return el;
    });
    expect(item.title).toBe('LLM provider is set to None.');
    const subtitleId = item.getAttribute('aria-describedby');
    expect(document.getElementById(subtitleId!)?.textContent).toBe('LLM provider is set to None.');
    expect(screen.queryByText('Use existing transcript')).toBeNull();
    await user.click(item);
    expect(mockRegenerateChapters).not.toHaveBeenCalled();
  });

  it('shows the reason, not a failure, when a stale page gets 409 llm_disabled', async () => {
    vi.mocked(getSettings).mockResolvedValue({
      llmProvider: { value: 'anthropic' }, claudeModel: { value: 'claude-sonnet' }, llmEnabled: true,
    } as Settings);
    mockRegenerateChapters.mockRejectedValueOnce(new ApiError('LLM disabled', 409, { code: 'llm_disabled' }));
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [], transcriptVttAvailable: true }));
    await screen.findByText('Test Episode');
    await user.click(screen.getByRole('button', { name: 'Reprocess' }));
    await user.click(await screen.findByText('Regenerate chapters'));
    const note = await screen.findByText('Regenerate chapters is unavailable. LLM provider is set to None.');
    expect(note.className).not.toContain('text-destructive');
    expect(screen.queryByText('Could not regenerate chapters.')).toBeNull();
  });

  it('leaves the action enabled when the provider is set', async () => {
    vi.mocked(getSettings).mockResolvedValue({
      llmProvider: { value: 'anthropic' }, claudeModel: { value: 'claude-sonnet' }, llmEnabled: true,
    } as Settings);
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [], transcriptVttAvailable: true }));
    await screen.findByText('Test Episode');
    await user.click(screen.getByRole('button', { name: 'Reprocess' }));
    await waitFor(() => expect((screen.getByText('Regenerate chapters').closest('button') as HTMLButtonElement).disabled).toBe(false));
  });
});

describe('Add audio to pattern on text-pattern detections', () => {
  const textMarker = {
    start: 100, end: 160, confidence: 0.95, detection_stage: 'text_pattern' as const,
    reason: 'Acme (pattern #7, intro)', pattern_id: 7, patternAudioState: 'none' as const,
  };

  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('adds audio from the span the row shows, then confirms with a status', async () => {
    mockRebuildPatternAudio.mockResolvedValue({ fingerprintStored: true });
    const user = userEvent.setup();
    renderDetail(makeEpisode({ pendingReviewMarkers: [], adMarkers: [textMarker] }));
    await user.click(await screen.findByRole('button', { name: 'Add audio to pattern' }));
    expect(mockRebuildPatternAudio).toHaveBeenCalledWith(7, { podcastSlug: 'test-feed', episodeId: 'ep-1', start: 100, end: 160 });
    expect(await screen.findByText('Audio added to pattern.')).toBeDefined();
    expect(screen.queryByRole('button', { name: 'Add audio to pattern' })).toBeNull();
  });

  it('is absent for a fingerprint detection and for a pattern that already has audio', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [{ ...textMarker, detection_stage: 'fingerprint' }, { ...textMarker, start: 300, end: 360, pattern_id: 8, patternAudioState: 'active' as const, reason: 'Beta (pattern #8)' },
        { ...textMarker, start: 400, end: 460, pattern_id: 9, patternAudioState: undefined, reason: 'Gone (pattern #9)' }],
    }));
    await screen.findByText('Detected ads (3)');
    expect(screen.queryByRole('button', { name: 'Add audio to pattern' })).toBeNull();
  });

  it('shows no action when pattern_id is present but patternAudioState is absent', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [{ ...textMarker, patternAudioState: undefined }],
    }));
    await screen.findByText('Detected ads (1)');
    expect(screen.queryByRole('button', { name: 'Add audio to pattern' })).toBeNull();
  });

  it('is disabled and says why when the episode has no original', async () => {
    renderDetail(makeEpisode({ pendingReviewMarkers: [], hasOriginalAudio: false, adMarkers: [textMarker] }));
    const button = await screen.findByRole('button', { name: 'Add audio to pattern' }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(screen.getByText('Source audio expired')).toBeDefined();
  });
});

describe('EpisodeDetail section tabs and player time-saved pill', () => {
  it('renders the section tabs with count pills when multiple sections exist', async () => {
    renderDetail(makeEpisode({
      timeSaved: 125,
      originalDuration: 1800,
      adMarkers: [{ start: 10, end: 40, confidence: 0.95, reason: 'Sponsor A' }],
      pendingReviewMarkers: [heldMarker],
      transcript: 'Hello world',
    }));
    const tabs = await screen.findByRole('tablist', { name: 'Episode sections' });
    expect(within(tabs).getAllByRole('tab').map((tab) => tab.textContent))
      .toEqual(['Ads1', 'Transcript']);
    const jump = screen.getByRole('navigation', { name: 'Ad sections' });
    expect(within(jump).getAllByRole('link').map((link) => link.getAttribute('href')))
      .toEqual(['#detected-ads-section', '#held-for-review-section']);
    expect(screen.getByTestId('player-time-saved').textContent).toContain('2m 5s of ads removed');
  });

  it('omits the section tabs when fewer than two sections exist', async () => {
    renderDetail(makeEpisode({
      pendingReviewMarkers: [],
      adMarkers: [],
      transcript: undefined,
    }));
    await screen.findByText('Test Episode');
    expect(screen.queryByRole('tablist', { name: 'Episode sections' })).toBeNull();
  });
});

describe('Zero-ads note without an LLM', () => {
  const zeroAds = (over: Partial<EpisodeDetailType> = {}) =>
    makeEpisode({ pendingReviewMarkers: [], adMarkers: [], transcript: 'hello', ...over });

  it('shows when the instance has no LLM and a regular episode found nothing', async () => {
    vi.mocked(getSettings).mockResolvedValue({ llmProvider: { value: 'none' }, llmEnabled: false } as Settings);
    renderDetail(zeroAds());
    const note = await screen.findByTestId('no-llm-zero-ads');
    expect(note.textContent).toContain('No known pattern matched');
    expect(within(note).getByRole('link').getAttribute('href')).toContain('#running-without-an-llm');
  });

  it('is absent when an LLM is configured', async () => {
    renderDetail(zeroAds());
    await screen.findByText('No ads detected');
    expect(screen.queryByTestId('no-llm-zero-ads')).toBeNull();
  });

  it('is absent on a YouTube feed', async () => {
    vi.mocked(getSettings).mockResolvedValue({ llmProvider: { value: 'none' }, llmEnabled: false } as Settings);
    (getEpisode as ReturnType<typeof vi.fn>).mockResolvedValue(zeroAds());
    (getFeed as ReturnType<typeof vi.fn>).mockResolvedValue({ slug: 'test-feed', title: 'Feed', artworkUrl: null, feedType: 'youtube' });
    render(<QueryClientProvider client={makeClient()}><EpisodeDetail /></QueryClientProvider>);
    await screen.findByText('No ads detected');
    await waitFor(() => expect(getSettings).toHaveBeenCalled());
    expect(screen.queryByTestId('no-llm-zero-ads')).toBeNull();
  });

  it('is absent while the episode is processing', async () => {
    vi.mocked(getSettings).mockResolvedValue({ llmProvider: { value: 'none' }, llmEnabled: false } as Settings);
    renderDetail(zeroAds({ status: 'processing' }));
    await screen.findByText('Test Episode');
    await waitFor(() => expect(getSettings).toHaveBeenCalled());
    expect(screen.queryByTestId('no-llm-zero-ads')).toBeNull();
  });
});

describe('EpisodeDetail author and reviewer span typography', () => {
  it('renders episode.author in the hero header when present', async () => {
    renderDetail(makeEpisode({ author: 'Example Channel', pendingReviewMarkers: [] }));
    expect(await screen.findByText('Example Channel')).toBeTruthy();
  });

  it('keeps font-mono on timestamps only in Confirmed by you prose', async () => {
    const adjustedAd: AdSegment = {
      start: 65,
      end: 125,
      confidence: 0.9,
      reason: 'Sponsor',
      reviewer_verdict: 'adjust',
      reviewer_original_start: 60,
      reviewer_original_end: 130,
      validation: {
        decision: 'ACCEPT',
        adjusted_confidence: 0.9,
        flags: [],
        confirmed_span: { start: 65, end: 125 },
      },
    };
    renderDetail(makeEpisode({ pendingReviewMarkers: [], adMarkers: [adjustedAd] }));
    const prose = (await screen.findByText(/Confirmed by you:/)).closest('p')!;
    expect(prose.className).not.toContain('font-mono');
    const confirmedRange = within(prose).getByText(`${formatTimestamp(65)} - ${formatTimestamp(125)}`);
    expect(confirmedRange.className).toContain('font-mono');
    expect(confirmedRange.className).toContain('tabular-nums');
    const reviewerRange = within(prose).getByText(`${formatTimestamp(60)} - ${formatTimestamp(130)}`);
    expect(reviewerRange.className).toContain('font-mono');
    expect(reviewerRange.className).toContain('tabular-nums');
  });
});
