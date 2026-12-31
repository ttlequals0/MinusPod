import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Routes, Route } from 'react-router';
import EpisodeDetail from './EpisodeDetail';
import { getEpisode, getFeed, getOriginalSegments } from '../api/feeds';
import { getStreamingStreams } from '../api/streaming';
import type { EpisodeDetail as EpisodeDetailType } from '../api/types';

vi.mock('../components/AdEditor', () => ({
  default: () => <input data-testid="ad-draft" aria-label="Ad draft" />,
}));
vi.mock('../components/PatternLink', () => ({ default: () => null }));
vi.mock('../components/CueDetectionsSection', () => ({ default: () => null }));
vi.mock('../components/CueCandidatesSection', () => ({ default: () => null }));
vi.mock('../components/PrevNextLink', () => ({ default: () => null }));
vi.mock('../components/Artwork', () => ({ default: ({ alt }: { alt: string }) => <img alt={alt} /> }));
vi.mock('../components/ProcessingRunsTable', () => ({ default: () => null }));
vi.mock('../components/EpisodeLogsCard', () => ({ default: () => null }));
vi.mock('../components/EpisodePlayer', () => ({
  default: ({ src, live }: { src: string | null; live?: boolean }) => (
    <div data-testid="stream-player" data-src={src ?? ''} data-live={String(!!live)} />
  ),
}));
vi.mock('../hooks/useLocalStorageState', () => ({
  useLocalStorageState: (_key: string, initial: unknown) => [initial, vi.fn()],
  readStoredValue: (_key: string, fallback: unknown) => fallback,
}));
vi.mock('../api/feeds', () => ({
  getEpisode: vi.fn(),
  getFeed: vi.fn(),
  getOriginalSegments: vi.fn(),
  getFinalSegments: vi.fn(),
  getOriginalTranscript: vi.fn(),
  rateEpisode: vi.fn().mockResolvedValue({ rating: 'up' }),
  clearEpisodeRating: vi.fn(),
  reprocessEpisode: vi.fn(),
  episodeOriginalUrl: (slug: string, id: string) => `/api/v1/feeds/${slug}/episodes/${id}/original.mp3`,
}));
vi.mock('../api/streaming', () => ({
  getStreamingStreams: vi.fn(),
}));
vi.mock('../api/patterns', () => ({
  submitCorrection: vi.fn(),
  deleteEpisodeCorrection: vi.fn(),
  getPatterns: vi.fn(),
  rebuildPatternAudio: vi.fn(),
  describeFingerprintSkip: (reason: string) => reason,
  invalidatePatternAudio: () => {},
}));
vi.mock('../api/settings', async (importActual) => ({
  APPROVAL_INVALIDATE_KEYS: (await importActual<typeof import('../api/settings')>()).APPROVAL_INVALIDATE_KEYS,
  getSettings: vi.fn().mockResolvedValue({
    llmProvider: { value: 'anthropic' },
    episodeStreamPlayerEnabled: { value: true },
    streamJitEnabled: { value: true },
    defaults: { episodeStreamPlayerEnabled: true, streamJitEnabled: true },
  }),
}));

const episode = {
  id: 'ep-1', title: 'Test Episode', published: '2026-01-01T00:00:00Z',
  status: 'processing', processedAt: null, hasOriginalAudio: true,
  corrections: [], adMarkers: [], pendingReviewMarkers: [], transcript: undefined,
  originalTranscriptAvailable: false, processingRuns: [],
} as EpisodeDetailType;

function streamRun(state: 'fetching' | 'streaming' | 'waiting' | 'paused' | 'done') {
  return {
    slug: 'test-feed', episodeId: 'ep-1', title: 'Test Episode',
    feed: 'Feed', state, duration: 120, outputSeconds: state === 'done' ? 120 : 30,
    adsRemoved: 0, adsSeconds: 0, error: null,
  };
}

function renderPage(run: ReturnType<typeof streamRun>, overrides: Partial<EpisodeDetailType> = {}, feedExtra: Record<string, unknown> = {}) {
  vi.mocked(getEpisode).mockResolvedValue({ ...episode, ...overrides });
  vi.mocked(getFeed).mockResolvedValue({
    slug: 'test-feed', title: 'Feed', artworkUrl: null, feedType: 'subscribed', ...feedExtra,
  } as never);
  vi.mocked(getOriginalSegments).mockResolvedValue({ episodeId: 'ep-1', segments: [] } as never);
  vi.mocked(getStreamingStreams).mockResolvedValue({ streams: [run] });
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/feeds/test-feed/episodes/ep-1']}>
        <Routes>
          <Route path="/feeds/:slug/episodes/:episodeId" element={<EpisodeDetail />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('EpisodeDetail stream player src', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('keeps the same stream src when the run transitions from streaming to done', async () => {
    const live = renderPage(streamRun('streaming'));
    const livePlayer = await screen.findByTestId('stream-player');
    await vi.waitFor(() => {
      expect(livePlayer.getAttribute('data-src')).toContain(
        '/api/v1/streaming/test-feed/ep-1/audio');
    });
    const liveSrc = livePlayer.getAttribute('data-src');
    expect(liveSrc).not.toContain('final=1');
    expect(livePlayer.getAttribute('data-live')).toBe('true');
    live.unmount();

    renderPage(streamRun('done'));
    const donePlayer = await screen.findByTestId('stream-player');
    await vi.waitFor(() => {
      expect(donePlayer.getAttribute('data-src')).toBe(liveSrc);
    });
    const doneSrc = donePlayer.getAttribute('data-src');
    expect(doneSrc).not.toContain('final=1');
    expect(donePlayer.getAttribute('data-live')).toBe('false');
  });
});

const preview = {
  state: 'done',
  adMarkers: [{ start: 10, end: 40, confidence: 0.9, reason: 'Sponsor read' }],
  adsRemoved: 1,
  adsSeconds: 30,
  endedAt: null,
};

describe('EpisodeDetail streamed preview', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('plays the preview of a streamed episode and shows provisional markers without editing', async () => {
    renderPage(streamRun('done'), { status: 'streamed', streamPreview: preview, transcript: 'words' });
    const player = await screen.findByTestId('stream-player');
    expect(player.getAttribute('data-live')).toBe('false');
    expect(await screen.findByText(/Provisional\. Full processing replaces these markers/)).toBeDefined();
    expect(screen.getByText('Corrections open after full processing.')).toBeDefined();
    expect(screen.getByText(/1 ad removed/)).toBeDefined();
    expect(screen.getByText(/ads? removed, 0:30 saved/)).toBeDefined();
    expect(screen.queryByRole('button', { name: 'Edit ads' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Add ad' })).toBeNull();
  });

  it('plays the preview of a processing episode that carries one', async () => {
    renderPage(streamRun('paused'), { streamPreview: { ...preview, state: 'paused' } });
    const player = await screen.findByTestId('stream-player');
    expect(player.getAttribute('data-src')).toContain('/api/v1/streaming/test-feed/ep-1/audio');
    expect(player.getAttribute('data-live')).toBe('false');
    expect(screen.queryByText(/Streaming while processing/)).toBeNull();
  });

  it('shows the live note only while streaming or starting', async () => {
    renderPage(streamRun('streaming'));
    expect(await screen.findByText(/Streaming while processing/)).toBeDefined();
  });

  it('does not promise a full run when the feed keeps the preview', async () => {
    renderPage(streamRun('done'), { status: 'streamed', streamPreview: preview }, { streamFollowupOverride: false });
    expect(await screen.findByText('Provisional. These come from the streamed preview.')).toBeDefined();
    expect(screen.queryByText(/Full processing replaces/)).toBeNull();
    expect(screen.getByText('Process the episode to open corrections.')).toBeDefined();
  });

  it('says the stream is waiting to resume', async () => {
    renderPage(streamRun('waiting'), { status: 'streamed', streamPreview: { ...preview, state: 'waiting' } });
    expect(await screen.findByText('Waiting for the stream to resume.')).toBeDefined();
    expect(screen.queryByText(/Streaming while processing/)).toBeNull();
  });

  it('shows the failure of the normal run on a streamed episode', async () => {
    renderPage(streamRun('done'), {
      status: 'streamed', streamPreview: preview, error: 'transcription failed',
    } as Partial<EpisodeDetailType>);
    expect(await screen.findByText('Processing failed')).toBeDefined();
    expect(screen.getByText('transcription failed')).toBeDefined();
  });
});
