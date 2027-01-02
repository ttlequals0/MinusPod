/**
 * Podping coverage metadata line on FeedDetail; the heavy feature panels are stubbed.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor, fireEvent, within, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import FeedDetail from './FeedDetail';
import { refreshFeed, updateFeed } from '../api/feeds';
import type { Episode, Feed } from '../api/types';

const mockNavigate = vi.fn();
let mockInitialSearch = '';
let mockLocationState: { notice?: string } | null = null;
let mockLocationHash = '';

vi.mock('react-router', async (importOriginal) => ({
  ...(await importOriginal<typeof import('react-router')>()),
  useParams: () => ({ slug: 'test-feed' }),
  useNavigate: () => mockNavigate,
  useLocation: () => ({ pathname: '/feeds/test-feed', state: mockLocationState, hash: mockLocationHash, key: 'k' }),
}));

const mockGetSettings = vi.hoisted(() => vi.fn());
vi.mock('../api/settings', () => ({ getSettings: mockGetSettings }));
vi.mock('./feeds/FeedSettingsPanel', () => ({ default: () => <div data-testid="feed-settings-panel" /> }));
vi.mock('./feeds/FeedStatsCards', () => ({ default: () => <div data-testid="feed-stats-cards" /> }));
vi.mock('./feeds/PodcastAdDistributionPanel', () => ({ default: () => <div data-testid="ad-distribution-panel" /> }));
vi.mock('./feeds/CueTemplatesPanel', () => ({ default: () => <div data-testid="cue-templates-panel" /> }));
vi.mock('../components/Artwork', () => ({ default: ({ alt, src }: { alt: string; src?: string }) => <img alt={alt} src={src} /> }));

let mockYoutubeEnabled = true;
vi.mock('../api/youtube', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/youtube')>()),
  getYouTubeSettings: () => Promise.resolve({ enabled: mockYoutubeEnabled }),
}));

const mockGetFeed = vi.fn();
const mockGetFeedsResponse = vi.fn();
const mockGetEpisodes = vi.fn();
const mockBulkEpisodeAction = vi.fn();
const mockDeleteFeedEpisode = vi.fn();
const mockSetEpisodesPassthrough = vi.fn();

vi.mock('../api/feeds', () => ({
  getFeed: (...a: unknown[]) => mockGetFeed(...a),
  feedsQueryOptions: {
    queryKey: ['feeds'],
    queryFn: (...a: unknown[]) => mockGetFeedsResponse(...a),
  },
  getEpisodes: (...a: unknown[]) => mockGetEpisodes(...a),
  refreshFeed: vi.fn(),
  updateFeed: vi.fn(),
  bulkEpisodeAction: (...a: unknown[]) => mockBulkEpisodeAction(...a),
  deleteFeedEpisode: (...a: unknown[]) => mockDeleteFeedEpisode(...a),
  setEpisodesPassthrough: (...a: unknown[]) => mockSetEpisodesPassthrough(...a),
}));

function makeFeed(overrides: Partial<Feed> = {}): Feed {
  return {
    slug: 'test-feed',
    title: 'Test Feed',
    sourceUrl: 'https://example.com/feed.xml',
    feedUrl: 'https://minuspod.example.com/feeds/test-feed.xml',
    episodeCount: 0,
    ...overrides,
  };
}

function makeClient() {
  return new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
}

function renderFeedDetail(feed: Feed, episodes: Episode[] = []) {
  mockGetFeed.mockResolvedValue(feed);
  mockGetFeedsResponse.mockResolvedValue({ feeds: [feed], lastRefreshCompletedAt: null });
  mockGetEpisodes.mockResolvedValue({ episodes, total: episodes.length });
  return render(
    <QueryClientProvider client={makeClient()}>
      <MemoryRouter initialEntries={[`/feeds/test-feed?${mockInitialSearch}`]}>
        <FeedDetail />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mockLocationState = null;
  mockLocationHash = '';
  mockInitialSearch = '';
  mockGetSettings.mockResolvedValue({ llmEnabled: true });
});

describe('FeedDetail: podping metadata line', () => {
  it('shows the last ping time when one arrived', async () => {
    renderFeedDetail(makeFeed({
      podpingCoverage: 'received',
      lastPodpingAt: '2026-07-20T12:00:00Z',
    }));
    await waitFor(() => {
      expect(screen.getByText('Test Feed')).toBeDefined();
    });
    expect(screen.getByText(/^Podping: last ping at /)).toBeDefined();
  });

  it('says never when no podping has arrived', async () => {
    renderFeedDetail(makeFeed({ podpingCoverage: 'unseen', lastPodpingAt: null }));
    await waitFor(() => {
      expect(screen.getByText('Test Feed')).toBeDefined();
    });
    expect(screen.getByText('Podping: never')).toBeDefined();
  });

  it('shows the opt-in when the feed declares podping', async () => {
    renderFeedDetail(makeFeed({ podpingCoverage: 'declared', lastPodpingAt: null }));
    await waitFor(() => {
      expect(screen.getByText('Test Feed')).toBeDefined();
    });
    expect(screen.getByText('Podping: enabled, none received yet')).toBeDefined();
  });

  it('hides the line when the listener is disabled', async () => {
    renderFeedDetail(makeFeed({ podpingCoverage: null, lastPodpingAt: null }));
    await waitFor(() => {
      expect(screen.getByText('Test Feed')).toBeDefined();
    });
    expect(screen.queryByText(/Podping/)).toBeNull();
  });

  it('hides the line when coverage is absent', async () => {
    renderFeedDetail(makeFeed());
    await waitFor(() => {
      expect(screen.getByText('Test Feed')).toBeDefined();
    });
    expect(screen.queryByText(/Podping/)).toBeNull();
  });
});

describe('FeedDetail: local feed visibility matrix', () => {
  it('hides Refresh Feed and shows the Local badge for a local feed', async () => {
    renderFeedDetail(makeFeed({ feedType: 'local' }));
    await waitFor(() => {
      expect(screen.getByText('Test Feed')).toBeDefined();
    });
    expect(screen.getByText('Local')).toBeDefined();
    expect(screen.queryByTitle('Refresh feed')).toBeNull();
  });

  it('still shows Refresh Feed and no Local badge for a subscribed feed', async () => {
    renderFeedDetail(makeFeed({}));
    await waitFor(() => {
      expect(screen.getByText('Test Feed')).toBeDefined();
    });
    expect(screen.queryByText('Local')).toBeNull();
    expect(screen.getByTitle('Refresh feed')).toBeDefined();
  });
});

describe('FeedDetail: artwork URL', () => {
  it('uses the versioned artworkUrl from the API as the header cover', async () => {
    renderFeedDetail(makeFeed({ artworkUrl: '/api/v1/feeds/test-feed/artwork?v=5' }));
    const cover = await screen.findByAltText(/Test Feed/);
    expect(cover.getAttribute('src')).toBe('/api/v1/feeds/test-feed/artwork?v=5');
  });
});

// #718: the copy control shrinks to an icon below sm to stay in the left group.
describe('FeedDetail: pending action labels', () => {
  it('keeps the full Refresh feed and Refreshing... labels', async () => {
    vi.mocked(refreshFeed).mockReturnValue(new Promise(() => {}));
    renderFeedDetail(makeFeed({}));
    const trigger = await screen.findByTitle('Refresh feed');
    expect(trigger.textContent).toBe('Refresh feed');
    fireEvent.click(trigger);
    fireEvent.click(await screen.findByText('Check for new episodes'));
    await waitFor(() => expect((trigger as HTMLButtonElement).disabled).toBe(true));
    expect(trigger.textContent).toBe('Refreshing...');
  });
});

describe('FeedDetail: header actions', () => {
  it('has no Reprocess all control and spans Copy feed URL when Refresh feed or QR shares the row', async () => {
    const { unmount } = renderFeedDetail(makeFeed());
    const copy = await screen.findByRole('button', { name: /Copy feed URL/ });
    expect(screen.queryByRole('button', { name: /Reprocess all/ })).toBeNull();
    expect(copy.parentElement?.className).toContain('max-sm:col-span-2');
    unmount();
    renderFeedDetail(makeFeed({ feedType: 'local' }));
    const localCopy = await screen.findByRole('button', { name: /Copy feed URL/ });
    expect(screen.queryByRole('button', { name: /Reprocess all/ })).toBeNull();
    expect(localCopy.parentElement?.className).not.toContain('max-sm:col-span-2');
    expect(screen.getByRole('button', { name: 'Delete feed' }).parentElement?.className).toContain('contents');
  });

  it('spans both the Copy+QR row and the Delete button on 320px when local or one-off has remoteFeedUrl', async () => {
    const { unmount } = renderFeedDetail(makeFeed({
      feedType: 'local',
      remoteFeedUrl: 'https://relay.example.com/t/test-feed/feed.xml?key=abc',
    }));
    const copyMenu = await screen.findByRole('button', { name: /Copy feed URL/ });
    const rowGroup = copyMenu.closest('.max-sm\\:col-span-2');
    expect(rowGroup).not.toBeNull();
    expect(within(rowGroup as HTMLElement).getByRole('button', { name: 'Show QR code for the remote feed' })).toBeTruthy();
    const deleteBtn = screen.getByRole('button', { name: 'Delete feed' });
    expect(deleteBtn.parentElement?.className).toContain('max-sm:col-span-2');

    unmount();
    renderFeedDetail(makeFeed({
      feedType: 'youtube',
      youtubeSourceKind: 'oneoff',
      remoteFeedUrl: 'https://relay.example.com/t/one-offs/feed.xml?key=abc',
    }));
    await screen.findByRole('button', { name: /Copy feed URL/ });
    expect(screen.queryByTitle('Refresh feed')).toBeNull();
    expect(screen.getByRole('button', { name: 'Delete feed' }).parentElement?.className).toContain('max-sm:col-span-2');
  });
});

describe('FeedDetail: episode list URL state', () => {
  it('requests the page named in the URL', async () => {
    mockInitialSearch = 'page=3';
    renderFeedDetail(makeFeed());
    await waitFor(() => {
      expect(mockGetEpisodes).toHaveBeenCalledWith('test-feed', expect.objectContaining({ offset: 50, limit: 25 }));
    });
  });

  it('writes the title search to the URL once typing pauses', async () => {
    mockInitialSearch = 'page=3';
    renderFeedDetail(makeFeed());
    await screen.findByText('Test Feed');
    await userEvent.type(screen.getByLabelText('Search episode titles'), 'rain');
    expect(mockGetEpisodes).not.toHaveBeenCalledWith('test-feed', expect.objectContaining({ search: 'rain' }));
    await waitFor(() => {
      expect(mockGetEpisodes).toHaveBeenLastCalledWith('test-feed', expect.objectContaining({ offset: 0, search: 'rain' }));
    });
  });

  it('resets to the first page when the status filter changes', async () => {
    mockInitialSearch = 'page=3';
    renderFeedDetail(makeFeed());
    await screen.findByText('Test Feed');
    await userEvent.selectOptions(screen.getByDisplayValue('All statuses'), 'failed');
    await waitFor(() => {
      expect(mockGetEpisodes).toHaveBeenLastCalledWith('test-feed', expect.objectContaining({ offset: 0, status: 'failed' }));
    });
  });

  it('offers a Filtered status that requests the episodes the feed rules match', async () => {
    renderFeedDetail(makeFeed());
    await screen.findByText('Test Feed');
    expect(screen.getByRole('option', { name: 'Filtered' })).toBeTruthy();
    await userEvent.selectOptions(screen.getByDisplayValue('All statuses'), 'filtered');
    await waitFor(() => {
      expect(mockGetEpisodes).toHaveBeenLastCalledWith('test-feed', expect.objectContaining({ offset: 0, status: 'filtered' }));
    });
  });
});

describe('FeedDetail: notice from router state', () => {
  it('surfaces a notice left in router state (e.g. from AddFeed local mode) as a toast', async () => {
    mockLocationState = { notice: 'Feed created. Artwork upload failed. Retry from the feed page.' };
    renderFeedDetail(makeFeed());
    await waitFor(() => {
      expect(screen.getByText('Feed created. Artwork upload failed. Retry from the feed page.')).toBeDefined();
    });
    // Consumed once: history state is cleared so a refresh/back doesn't replay it.
    expect(mockNavigate).toHaveBeenCalledWith('/feeds/test-feed', { replace: true, state: null });
  });

  it('shows no toast when router state carries no notice', async () => {
    renderFeedDetail(makeFeed());
    await waitFor(() => {
      expect(screen.getByText('Test Feed')).toBeDefined();
    });
    expect(mockNavigate).not.toHaveBeenCalled();
  });
});

describe('recents feed page', () => {
  it('shows the title, description and artwork controls and hides processing controls', async () => {
    renderFeedDetail(makeFeed({ slug: 'recents', feedType: 'recents', title: 'Recents', sourceUrl: 'recents://' }));
    await userEvent.click(await screen.findByRole('button', { name: /Recents feed/ }));
    expect(await screen.findByLabelText('Feed title')).toBeTruthy();
    expect(screen.getByLabelText('Feed description')).toBeTruthy();
    expect(screen.getByLabelText('Artwork')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Refresh/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /Reprocess/ })).toBeNull();
    expect(screen.queryByRole('combobox', { name: 'Chapters' })).toBeNull();
    // Processed-only and newest-first by definition: no status or sort selects.
    expect(screen.queryByText('All statuses')).toBeNull();
  });
});

describe('FeedDetail loading state', () => {
  it('shows a layout skeleton while loading, not a page spinner', () => {
    mockGetFeed.mockReturnValue(new Promise(() => {}));
    mockGetFeedsResponse.mockReturnValue(new Promise(() => {}));
    mockGetEpisodes.mockReturnValue(new Promise(() => {}));
    const { container } = render(
      <QueryClientProvider client={makeClient()}>
        <MemoryRouter><FeedDetail /></MemoryRouter>
      </QueryClientProvider>,
    );
    expect(screen.getByTestId('skeleton-page-header')).toBeDefined();
    expect(container.querySelector('.animate-spin')).toBeNull();
  });

  it('shows skeleton rows while only the episode list is loading', async () => {
    mockGetFeed.mockResolvedValue(makeFeed());
    mockGetFeedsResponse.mockResolvedValue({ feeds: [], lastRefreshCompletedAt: null });
    mockGetEpisodes.mockReturnValue(new Promise(() => {}));
    render(
      <QueryClientProvider client={makeClient()}>
        <MemoryRouter><FeedDetail /></MemoryRouter>
      </QueryClientProvider>,
    );
    // Wait out the feedLoading branch, which renders skeleton rows of its own.
    await screen.findByText('Test Feed');
    expect(screen.queryByTestId('skeleton-page-header')).toBeNull();
    expect(screen.getByTestId('skeleton-rows')).toBeDefined();
  });
});

describe('FeedDetail: pending bulk processing', () => {
  it('offers Process now for a pending row and explains an active queue skip', async () => {
    const user = userEvent.setup();
    mockBulkEpisodeAction.mockResolvedValue({
      queued: 0,
      skipped: 1,
      freedMb: 0,
      errors: [],
      skippedEpisodes: [{ episodeId: 'aa11bb22cc33', reason: 'Already queued' }],
    });
    renderFeedDetail(makeFeed(), [{
      id: 'aa11bb22cc33',
      title: 'Pending episode',
      published: '2026-09-11T00:00:00Z',
      status: 'pending',
    }]);

    await user.click(await screen.findByRole('checkbox', { name: 'Select Pending episode' }));
    expect(screen.getByRole('button', { name: 'Process now (1)' })).toBeTruthy();
    expect(screen.queryByText(/No actionable items/)).toBeNull();

    await user.click(screen.getByRole('button', { name: 'Process now (1)' }));
    await waitFor(() => {
      expect(mockBulkEpisodeAction).toHaveBeenCalledWith(
        'test-feed', ['aa11bb22cc33'], 'process');
    });
    expect(await screen.findByText('Episodes already queued or processing were skipped.')).toBeTruthy();
  });
});

describe('FeedDetail: bulk result note for deferred deletes', () => {
  it('says processing episodes will be deleted when their jobs stop', async () => {
    const user = userEvent.setup();
    mockBulkEpisodeAction.mockResolvedValue({
      queued: 0,
      skipped: 1,
      freedMb: 0,
      errors: [],
      skippedEpisodes: [{ episodeId: 'aa11bb22cc33', reason: 'Deleting when processing stops' }],
    });
    renderFeedDetail(makeFeed(), [{
      id: 'aa11bb22cc33',
      title: 'Pending episode',
      published: '2026-09-11T00:00:00Z',
      status: 'pending',
    }]);

    await user.click(await screen.findByRole('checkbox', { name: 'Select Pending episode' }));
    await user.click(screen.getByRole('button', { name: 'Process now (1)' }));
    expect(await screen.findByText('Episodes still processing will be deleted when their jobs stop.')).toBeTruthy();
    expect(screen.queryByText('Episodes already queued or processing were skipped.')).toBeNull();
  });
});

describe('FeedDetail: bulk pass-through (#746)', () => {
  it('sets pass-through on the selected episodes and clears selection on success', async () => {
    const user = userEvent.setup();
    mockSetEpisodesPassthrough.mockResolvedValue({ updated: 1, queued: 1 });
    renderFeedDetail(makeFeed(), [{
      id: 'ep-set-1',
      title: 'Completed episode',
      published: '2026-09-11T00:00:00Z',
      status: 'completed',
    }]);

    await user.click(await screen.findByRole('checkbox', { name: 'Select Completed episode' }));
    await user.click(screen.getByRole('button', { name: 'Pass-through (1)' }));
    await user.click(screen.getByRole('menuitem', { name: /^Set pass-through/ }));

    await waitFor(() => {
      expect(mockSetEpisodesPassthrough).toHaveBeenCalledWith('test-feed', ['ep-set-1'], true);
    });
    expect(await screen.findByText('Pass-through set')).toBeTruthy();
    // Selection clears: the bulk toolbar (and its buttons) disappear.
    expect(screen.queryByRole('button', { name: /^Pass-through \(/ })).toBeNull();
  });

  it('clears pass-through with enabled=false', async () => {
    const user = userEvent.setup();
    mockSetEpisodesPassthrough.mockResolvedValue({ updated: 1, queued: 0 });
    renderFeedDetail(makeFeed(), [{
      id: 'ep-clear-1',
      title: 'Completed episode',
      published: '2026-09-11T00:00:00Z',
      status: 'completed',
      passthroughEnabled: true,
    }]);

    await user.click(await screen.findByRole('checkbox', { name: 'Select Completed episode' }));
    await user.click(screen.getByRole('button', { name: 'Pass-through (1)' }));
    await user.click(screen.getByRole('menuitem', { name: /^Clear pass-through/ }));

    await waitFor(() => {
      expect(mockSetEpisodesPassthrough).toHaveBeenCalledWith('test-feed', ['ep-clear-1'], false);
    });
    expect(await screen.findByText('Pass-through cleared')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /^Pass-through \(/ })).toBeNull();
  });
});

describe('FeedDetail: bulk toolbar', () => {
  it('sends only process-eligible rows from a mixed selection', async () => {
    const user = userEvent.setup();
    mockBulkEpisodeAction.mockResolvedValue({ queued: 1, skipped: 1, freedMb: 0, errors: [] });
    renderFeedDetail(makeFeed(), [
      {
        id: 'ep-processable', title: 'Discovered', published: '2026-09-11T00:00:00Z',
        status: 'discovered', jobState: 'idle',
      },
      {
        id: 'ep-completed', title: 'Completed', published: '2026-09-10T00:00:00Z',
        status: 'completed', jobState: 'idle',
      },
    ]);

    await user.click(await screen.findByRole('checkbox', { name: 'Select all on page' }));
    await user.click(screen.getByRole('button', { name: 'Process now (1)' }));
    await waitFor(() => {
      expect(mockBulkEpisodeAction).toHaveBeenCalledWith(
        'test-feed', ['ep-processable'], 'process');
    });
  });

  it('excludes title-skipped discovered and pending rows from Process', async () => {
    const user = userEvent.setup();
    renderFeedDetail(makeFeed(), [
      {
        id: 'ep-title-skipped-discovered', title: 'Skipped discovered',
        published: '2026-09-11T00:00:00Z', status: 'discovered', jobState: 'idle',
        titleSkipped: true,
      },
      {
        id: 'ep-title-skipped-pending', title: 'Skipped pending',
        published: '2026-09-10T00:00:00Z', status: 'pending', jobState: 'idle',
        titleSkipped: true,
      },
    ]);

    await user.click(await screen.findByRole('checkbox', { name: 'Select all on page' }));
    expect(screen.getByText('2 episodes selected')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Process now/ })).toBeNull();
  });

  it('excludes description-skipped discovered and pending rows from Process', async () => {
    const user = userEvent.setup();
    renderFeedDetail(makeFeed(), [
      {
        id: 'ep-description-skipped-discovered', title: 'Skipped discovered',
        published: '2026-09-11T00:00:00Z', status: 'discovered', jobState: 'idle',
        descriptionSkipped: true,
      },
      {
        id: 'ep-description-skipped-pending', title: 'Skipped pending',
        published: '2026-09-10T00:00:00Z', status: 'pending', jobState: 'idle',
        descriptionSkipped: true,
      },
    ]);

    await user.click(await screen.findByRole('checkbox', { name: 'Select all on page' }));
    expect(screen.getByText('2 episodes selected')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Process now/ })).toBeNull();
  });

  it('keeps title-skipped rows selectable for manual actions but excludes processing', async () => {
    const user = userEvent.setup();
    renderFeedDetail(makeFeed(), [{
      id: 'ep-title-skipped',
      title: 'Skipped episode',
      published: '2026-09-11T00:00:00Z',
      status: 'completed',
      jobState: 'idle',
      titleSkipped: true,
    }]);

    await user.click(await screen.findByRole('checkbox', { name: 'Select Skipped episode' }));
    expect(screen.queryByRole('button', { name: /Process now/ })).toBeNull();
    expect(screen.getByRole('button', { name: /^Reprocess \(1\)/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /^Delete selected \(1\)/ })).toBeTruthy();
  });

  it('gives every bulk button the 44px tap floor', async () => {
    const user = userEvent.setup();
    renderFeedDetail(makeFeed(), [{
      id: 'ep-tap-1',
      title: 'Completed episode',
      published: '2026-09-11T00:00:00Z',
      status: 'completed',
      jobState: 'idle',
    }]);

    await user.click(await screen.findByRole('checkbox', { name: 'Select Completed episode' }));
    for (const name of [/^Reprocess \(/, /^Pass-through \(/, /^Delete selected \(/]) {
      expect(screen.getByRole('button', { name }).className).toContain('px-3 py-1.5');
    }
    expect(screen.getByRole('button', { name: 'Clear selection' }).className).toContain('touch-target');
  });

  it('does not call the selection processing while offering pass-through on it', async () => {
    const user = userEvent.setup();
    renderFeedDetail(makeFeed(), [{
      id: 'ep-odd-1',
      title: 'Episode with a stale status',
      published: '2026-09-11T00:00:00Z',
      status: 'processing',
      jobState: 'idle',
    }]);

    await user.click(await screen.findByRole('checkbox', { name: 'Select Episode with a stale status' }));
    expect(screen.getByRole('button', { name: /^Pass-through \(/ })).toBeTruthy();
    expect(screen.queryByText(/already processing/i)).toBeNull();
    expect(screen.getByText('No run actions apply to this selection.')).toBeTruthy();
  });
});

describe('FeedDetail: select-all eligibility', () => {
  const EPISODES: Episode[] = [
    { id: 'ep-idle', title: 'Idle episode', published: '2026-09-11T00:00:00Z', status: 'completed', jobState: 'idle' },
    { id: 'ep-queued', title: 'Queued episode', published: '2026-09-10T00:00:00Z', status: 'completed', jobState: 'queued' },
    { id: 'ep-running', title: 'Running episode', published: '2026-09-09T00:00:00Z', status: 'processing', jobState: 'processing' },
  ];

  it('selects only the episodes whose own control is available', async () => {
    const user = userEvent.setup();
    mockBulkEpisodeAction.mockResolvedValue({ queued: 1, skipped: 0, freedMb: 0, errors: [] });
    renderFeedDetail(makeFeed(), EPISODES);

    await user.click(await screen.findByRole('checkbox', { name: 'Select all on page' }));

    expect(screen.getByText('1 episode selected')).toBeTruthy();
  });

  it('drops a selected episode from the bulk action once the server reports it queued', async () => {
    const user = userEvent.setup();
    const client = makeClient();
    mockGetFeed.mockResolvedValue(makeFeed());
    mockGetFeedsResponse.mockResolvedValue({ feeds: [makeFeed()], lastRefreshCompletedAt: null });
    mockGetEpisodes.mockResolvedValue({ episodes: EPISODES, total: EPISODES.length });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter><FeedDetail /></MemoryRouter>
      </QueryClientProvider>,
    );

    await user.click(await screen.findByRole('checkbox', { name: 'Select all on page' }));
    expect(screen.getByText('1 episode selected')).toBeTruthy();

    // The episode gets queued elsewhere and the next fetch says so.
    client.setQueriesData({ queryKey: ['episodes', 'test-feed'] }, {
      episodes: EPISODES.map(ep => (ep.id === 'ep-idle' ? { ...ep, jobState: 'queued' as const } : ep)),
      total: EPISODES.length,
    });

    await waitFor(() => {
      expect(screen.queryByText('1 episode selected')).toBeNull();
    });
  });
});

describe('FeedDetail: shift-click range selection', () => {
  const rows: Episode[] = [
    { id: 'a1', title: 'Ep 1', published: '2026-09-04T00:00:00Z', status: 'completed' },
    { id: 'a2', title: 'Ep 2', published: '2026-09-03T00:00:00Z', status: 'processing', jobState: 'processing' },
    { id: 'a3', title: 'Ep 3', published: '2026-09-02T00:00:00Z', status: 'completed' },
    { id: 'a4', title: 'Ep 4', published: '2026-09-01T00:00:00Z', status: 'completed' },
  ];

  it('selects the range between the anchor and a shift-click, skipping blocked rows', async () => {
    const user = userEvent.setup();
    renderFeedDetail(makeFeed(), rows);
    // Blocked row (a2) renders no checkbox, so only a1, a3, a4 are selectable.
    const boxes = await screen.findAllByRole('checkbox', { name: /^Select Ep / });
    expect(boxes).toHaveLength(3);
    await user.click(boxes[0]); // anchor a1
    expect(screen.getByText('1 episode selected')).toBeTruthy();
    await user.keyboard('{Shift>}');
    await user.click(boxes[1]); // shift-click a3
    await user.keyboard('{/Shift}');
    // a1 and a3 selected; a2 (blocked) skipped.
    expect(screen.getByText('2 episodes selected')).toBeTruthy();
  });

  it('deselects a range when the clicked row is turned off', async () => {
    const user = userEvent.setup();
    renderFeedDetail(makeFeed(), rows);
    await user.click(await screen.findByRole('checkbox', { name: 'Select all on page' }));
    expect(screen.getByText('3 episodes selected')).toBeTruthy();
    const boxes = screen.getAllByRole('checkbox', { name: /^Deselect Ep / });
    await user.click(boxes[0]); // plain click a1 off -> anchor a1
    expect(screen.getByText('2 episodes selected')).toBeTruthy();
    await user.keyboard('{Shift>}');
    await user.click(screen.getByRole('checkbox', { name: 'Deselect Ep 3' })); // shift-click a3 (now a deselect target)
    await user.keyboard('{/Shift}');
    // Range a1..a3 turned off (a2 blocked/absent); a4, outside the range,
    // stays selected.
    expect(screen.getByText('1 episode selected')).toBeTruthy();
  });
});

describe('FeedDetail: live episode search', () => {
  const first: Episode = {
    id: 'match-first', title: 'Full episode', published: '2026-10-10T00:00:00Z',
    status: 'completed', jobState: 'idle',
  };

  it('requests matching episodes as the title changes and clears old selections', async () => {
    const user = userEvent.setup();
    renderFeedDetail(makeFeed(), [first]);
    await user.click(await screen.findByRole('checkbox', { name: 'Select Full episode' }));
    expect(screen.getByText('1 episode selected')).toBeTruthy();
    await user.type(screen.getByRole('searchbox', { name: 'Search episode titles' }), 'clip');
    await waitFor(() => expect(mockGetEpisodes).toHaveBeenCalledWith('test-feed',
      expect.objectContaining({ search: 'clip', offset: 0 })));
    expect(screen.queryByText('1 episode selected')).toBeNull();
    expect(screen.queryByRole('button', { name: /^Delete \(/ })).toBeNull();
  });

  it('selects matches from other pages and preserves the delete confirmation', async () => {
    const user = userEvent.setup();
    renderFeedDetail(makeFeed(), [first]);
    mockGetEpisodes.mockImplementation((_slug, params) => Promise.resolve(params.selection
      ? { episodes: [], total: 30, selection: [first, { ...first, id: 'match-off-page' }] }
      : { episodes: [first], total: 30 }));
    await user.type(await screen.findByRole('searchbox', { name: 'Search episode titles' }), 'full');
    await user.click(await screen.findByRole('button', { name: 'Select all 30 matches' }));
    expect(await screen.findByText('2 episodes selected')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Delete selected (2)' }));
    expect(screen.getByRole('heading', { name: 'Delete 2 episodes?' })).toBeTruthy();
    expect(mockBulkEpisodeAction).not.toHaveBeenCalled();
    mockBulkEpisodeAction.mockResolvedValue({ queued: 0, skipped: 0, freedMb: 0, errors: [] });
    await user.click(screen.getByRole('button', { name: 'Delete 2 episodes' }));
    await waitFor(() => expect(mockBulkEpisodeAction).toHaveBeenCalledWith(
      'test-feed', ['match-first', 'match-off-page'], 'delete'));
  });

  it('ignores a late select-all response after the search changes', async () => {
    const user = userEvent.setup();
    renderFeedDetail(makeFeed(), [first]);
    let finish: (value: unknown) => void = () => {};
    mockGetEpisodes.mockImplementation((_slug, params) => params.selection
      ? new Promise(resolve => { finish = resolve; })
      : Promise.resolve({ episodes: [first], total: 1 }));
    await user.click(await screen.findByRole('button', { name: 'Select all 1 matches' }));
    await user.type(screen.getByRole('searchbox', { name: 'Search episode titles' }), 'new');
    finish({ episodes: [], total: 1, selection: [first] });
    await waitFor(() => expect(mockGetEpisodes).toHaveBeenCalledWith('test-feed',
      expect.objectContaining({ search: 'new' })));
    expect(screen.queryByText('1 episode selected')).toBeNull();
  });

  it('shows the bulk limit without truncating a large matching selection', async () => {
    const user = userEvent.setup();
    renderFeedDetail(makeFeed(), [first]);
    mockGetEpisodes.mockImplementation((_slug, params) => Promise.resolve(params.selection
      ? { episodes: [], total: 501, selection: Array.from({ length: 501 }, (_, i) => ({ ...first, id: `match-${i}` })) }
      : { episodes: [first], total: 501 }));
    await user.type(await screen.findByRole('searchbox', { name: 'Search episode titles' }), 'all');
    await user.click(await screen.findByRole('button', { name: 'Select all 501 matches' }));
    expect(await screen.findByText('501 episodes selected')).toBeTruthy();
    expect(screen.getByText('Select 500 episodes or fewer.')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Delete selected (501)' })).toHaveProperty('disabled', true);
    expect(screen.getByRole('button', { name: 'Pass-through (501)' })).toHaveProperty('disabled', true);
    await user.click(screen.getByRole('button', { name: 'Clear selection' }));
    expect(screen.queryByText('501 episodes selected')).toBeNull();
  });

  it('shows the capped wording when the backend truncates the selection fetch', async () => {
    const user = userEvent.setup();
    renderFeedDetail(makeFeed(), [first]);
    mockGetEpisodes.mockImplementation((_slug, params) => Promise.resolve(params.selection
      ? {
        episodes: [], total: 600, truncated: true,
        selection: Array.from({ length: 501 }, (_, i) => ({ ...first, id: `match-${i}` })),
      }
      : { episodes: [first], total: 600 }));
    await user.type(await screen.findByRole('searchbox', { name: 'Search episode titles' }), 'all');
    await user.click(await screen.findByRole('button', { name: 'Select all 600 matches' }));
    expect(await screen.findByText('501 episodes selected')).toBeTruthy();
    expect(screen.getByText('More than 500 episodes matched. Narrow the search or select 500 or fewer.')).toBeTruthy();
  });

  it('keeps duration-filtered episodes selectable for manual actions', async () => {
    const user = userEvent.setup();
    renderFeedDetail(makeFeed(), [{ ...first, status: 'discovered', durationSkipped: true }]);
    await user.click(await screen.findByRole('checkbox', { name: 'Select Full episode' }));
    expect(screen.getByText('1 episode selected')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Process now/ })).toBeNull();
    expect(screen.getByRole('button', { name: 'Pass-through (1)' })).toBeTruthy();
  });
});

it('titles the bulk full-reprocess item like the row menu on a YouTube feed', async () => {
  const user = userEvent.setup();
  renderFeedDetail(makeFeed({ feedType: 'youtube' }), [{
    id: 'yt-done', title: 'Clip', published: '2026-10-10T00:00:00Z',
    status: 'completed', jobState: 'idle',
  }]);
  await user.click(await screen.findByRole('checkbox', { name: 'Select Clip' }));
  await user.click(screen.getByRole('button', { name: /^Reprocess \(1\)/ }));
  expect(await screen.findByRole('menuitem', { name: /^Reprocess with AI/ })).toBeTruthy();
});

it('allows explicit bulk reprocessing of duration-filtered matching episodes', async () => {
  const user = userEvent.setup();
  mockBulkEpisodeAction.mockResolvedValue({ queued: 1, skipped: 0, freedMb: 0, errors: [] });
  renderFeedDetail(makeFeed(), [{
    id: 'filtered-completed', title: 'Clip', published: '2026-10-10T00:00:00Z',
    status: 'completed', jobState: 'idle', durationSkipped: true,
  }]);
  await user.click(await screen.findByRole('checkbox', { name: 'Select Clip' }));
  await user.click(screen.getByRole('button', { name: /^Reprocess \(1\)/ }));
  await user.click(screen.getByRole('menuitem', { name: /^Full reprocess/ }));
  await waitFor(() => expect(mockBulkEpisodeAction).toHaveBeenCalledWith(
    'test-feed', ['filtered-completed'], 'reprocess_full'));
});

describe('FeedDetail: selection after a bulk action', () => {
  const eps: Episode[] = [
    { id: 'ep-1', title: 'First', published: '2026-10-10T00:00:00Z', status: 'completed', jobState: 'idle' },
    { id: 'ep-2', title: 'Second', published: '2026-10-09T00:00:00Z', status: 'completed', jobState: 'idle' },
  ];
  const reprocessSelected = async (user: ReturnType<typeof userEvent.setup>) => {
    renderFeedDetail(makeFeed(), eps);
    await user.click(await screen.findByRole('checkbox', { name: 'Select all on page' }));
    await user.click(screen.getByRole('button', { name: /^Reprocess \(2\)/ }));
    await user.click(screen.getByRole('menuitem', { name: /^Full reprocess/ }));
    const resultDialog = await screen.findByRole('dialog', { name: 'Bulk action complete' });
    await user.click(within(resultDialog).getByRole('button', { name: 'Close' }));
  };

  it('keeps only the skipped episode selected after a reprocess', async () => {
    const user = userEvent.setup();
    mockBulkEpisodeAction.mockResolvedValue({
      queued: 1, skipped: 1, freedMb: 0, errors: [],
      skippedEpisodes: [{ episodeId: 'ep-2', reason: 'Already processing' }],
    });
    await reprocessSelected(user);
    expect(screen.getByText('1 episode selected')).toBeTruthy();
    expect(screen.getByRole('checkbox', { name: 'Deselect Second' })).toBeTruthy();
    expect(screen.getByRole('checkbox', { name: 'Select First' })).toBeTruthy();
  });

  it('clears the selection after a reprocess with nothing skipped', async () => {
    const user = userEvent.setup();
    mockBulkEpisodeAction.mockResolvedValue({ queued: 2, skipped: 0, freedMb: 0, errors: [] });
    await reprocessSelected(user);
    expect(screen.queryByText(/episodes? selected/)).toBeNull();
  });
});

describe('FeedDetail: description override', () => {
  it('saves an edited description as descriptionOverride', async () => {
    vi.mocked(updateFeed).mockResolvedValue({} as never);
    renderFeedDetail(makeFeed({ description: 'Source text' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Edit feed description' }));
    const box = screen.getByLabelText('Feed description override');
    await userEvent.type(box, 'Hand written');
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(updateFeed).toHaveBeenCalledWith('test-feed', { descriptionOverride: 'Hand written' }));
  });

  it('sends null when the text is cleared', async () => {
    vi.mocked(updateFeed).mockResolvedValue({} as never);
    renderFeedDetail(makeFeed({ description: 'Source text', descriptionOverride: 'Mine' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Edit feed description' }));
    await userEvent.clear(screen.getByLabelText('Feed description override'));
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(updateFeed).toHaveBeenCalledWith('test-feed', { descriptionOverride: null }));
  });

  it('Reset to source saves null', async () => {
    vi.mocked(updateFeed).mockResolvedValue({} as never);
    renderFeedDetail(makeFeed({ description: 'Source text', descriptionOverride: 'Mine' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Edit feed description' }));
    await userEvent.click(screen.getByRole('button', { name: 'Reset to source' }));
    await waitFor(() => expect(updateFeed).toHaveBeenCalledWith('test-feed', { descriptionOverride: null }));
  });

  it('shows the override with a Custom badge, and the source text without one', async () => {
    const { unmount } = renderFeedDetail(makeFeed({ description: 'Source text', descriptionOverride: 'Mine' }));
    expect(await screen.findByText('Mine')).toBeTruthy();
    expect(screen.queryByText('Source text')).toBeNull();
    expect(screen.getByText('Custom')).toBeTruthy();
    unmount();
    renderFeedDetail(makeFeed({ description: 'Source text' }));
    expect(await screen.findByText('Source text')).toBeTruthy();
    expect(screen.queryByText('Custom')).toBeNull();
  });

  it('renders Feed sections tabs and clears episode search and status filters', async () => {
    const user = userEvent.setup();
    renderFeedDetail(makeFeed({ episodeCount: 12 }));
    const tablist = await screen.findByRole('tablist', { name: 'Feed sections' });
    expect(within(tablist).getAllByRole('tab').map((tab) => tab.textContent))
      .toEqual(['Episodes12', 'Feed settings', 'Ad distribution', 'Audio cues']);

    expect(screen.queryByRole('button', { name: 'Clear filters' })).toBeNull();
    const search = screen.getByRole('searchbox', { name: 'Search episode titles' }) as HTMLInputElement;
    await user.type(search, 'intro');
    expect(screen.getByRole('button', { name: 'Clear episode search' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Clear filters' })).toBeTruthy();

    await user.click(screen.getByRole('button', { name: 'Clear filters' }));
    expect(search.value).toBe('');
    expect(screen.queryByRole('button', { name: 'Clear episode search' })).toBeNull();
  });
});

describe('FeedDetail: bulk reprocess on a pass-through feed', () => {
  const completed = {
    id: 'ep-done', title: 'Done', published: '2026-10-10T00:00:00Z', status: 'completed', jobState: 'idle',
  } as Episode;

  it('asks first and says every selected episode will be processed', async () => {
    const user = userEvent.setup();
    mockBulkEpisodeAction.mockResolvedValue({ queued: 1, skipped: 0, freedMb: 0, errors: [] });
    renderFeedDetail(makeFeed({ processingMode: 'passthrough' }), [completed]);
    await user.click(await screen.findByRole('checkbox', { name: 'Select Done' }));
    await user.click(screen.getByRole('button', { name: /^Reprocess \(1\)/ }));
    await user.click(screen.getByRole('menuitem', { name: /^Reprocess$/ }));
    expect(screen.getByText(/Each episode will be processed instead/)).toBeTruthy();
    expect(mockBulkEpisodeAction).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Process' }));
    await waitFor(() => expect(mockBulkEpisodeAction).toHaveBeenCalledWith('test-feed', ['ep-done'], 'reprocess'));
  });

  it('cancel sends nothing', async () => {
    const user = userEvent.setup();
    renderFeedDetail(makeFeed({ processingMode: 'passthrough' }), [completed]);
    await user.click(await screen.findByRole('checkbox', { name: 'Select Done' }));
    await user.click(screen.getByRole('button', { name: /^Reprocess \(1\)/ }));
    await user.click(screen.getByRole('menuitem', { name: /^Full reprocess/ }));
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(mockBulkEpisodeAction).not.toHaveBeenCalled();
  });

  it('does not ask on a standard feed', async () => {
    const user = userEvent.setup();
    mockBulkEpisodeAction.mockResolvedValue({ queued: 1, skipped: 0, freedMb: 0, errors: [] });
    renderFeedDetail(makeFeed({ processingMode: 'standard' }), [completed]);
    await user.click(await screen.findByRole('checkbox', { name: 'Select Done' }));
    await user.click(screen.getByRole('button', { name: /^Reprocess \(1\)/ }));
    await user.click(screen.getByRole('menuitem', { name: /^Reprocess$/ }));
    await waitFor(() => expect(mockBulkEpisodeAction).toHaveBeenCalledWith('test-feed', ['ep-done'], 'reprocess'));
    expect(screen.queryByText(/Each episode will be processed instead/)).toBeNull();
  });
});

describe('FeedDetail: add one-off row', () => {
  beforeEach(() => { mockYoutubeEnabled = true; });

  it('shows above the filters and the episode list on the one-offs feed', async () => {
    renderFeedDetail(makeFeed({ feedType: 'youtube', youtubeSourceKind: 'oneoff' }), [{
      id: 'e1', title: 'Clip', published: '2026-10-10T00:00:00Z', status: 'completed', jobState: 'idle',
    }]);
    const input = await screen.findByLabelText('Add a YouTube link');
    expect(screen.getByRole('button', { name: 'Add video' })).toBeTruthy();
    const clip = await screen.findByText('Clip');
    expect(input.compareDocumentPosition(clip) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const filter = screen.getByLabelText('Filter episodes by status');
    expect(input.compareDocumentPosition(filter) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('is disabled when YouTube is off', async () => {
    mockYoutubeEnabled = false;
    renderFeedDetail(makeFeed({ feedType: 'youtube', youtubeSourceKind: 'oneoff' }));
    const input = await screen.findByLabelText('Add a YouTube link') as HTMLInputElement;
    await waitFor(() => expect(input.disabled).toBe(true));
    expect(screen.getByRole('link', { name: 'Settings' }).getAttribute('href')).toBe('/settings#youtube');
  });

  it('is absent on a channel feed and an RSS feed', async () => {
    renderFeedDetail(makeFeed({ feedType: 'youtube', youtubeSourceKind: 'channel' }));
    await screen.findByText('Test Feed');
    expect(screen.queryByLabelText('Add a YouTube link')).toBeNull();
    cleanup();
    renderFeedDetail(makeFeed());
    await screen.findByText('Test Feed');
    expect(screen.queryByLabelText('Add a YouTube link')).toBeNull();
  });
});

describe('FeedDetail: one-offs bulk hard delete', () => {
  it('sends one bulk delete request and keeps skipped IDs selected for retry', async () => {
    const user = userEvent.setup();
    mockYoutubeEnabled = true;
    const oneOffFeed = makeFeed({
      feedType: 'youtube', youtubeSourceKind: 'oneoff', ownsEpisodeRows: true, bulkDeleteRemovesEpisodes: true,
    });
    const eps: Episode[] = [
      { id: 'ep-1', title: 'Discovered one', published: '2026-10-10T00:00:00Z', status: 'discovered', jobState: 'idle' },
      { id: 'ep-2', title: 'Running one', published: '2026-10-09T00:00:00Z', status: 'completed', jobState: 'idle' },
      { id: 'ep-3', title: 'Failing one', published: '2026-10-08T00:00:00Z', status: 'completed', jobState: 'idle' },
    ];
    mockBulkEpisodeAction.mockResolvedValue({
      queued: 2, skipped: 1, freedMb: 0, errors: [],
      skippedEpisodes: [{ episodeId: 'ep-3', reason: 'Already processing' }],
    });

    renderFeedDetail(oneOffFeed, eps);
    await user.click(await screen.findByRole('checkbox', { name: 'Select all on page' }));
    const deleteSelected = screen.getByRole('button', { name: 'Delete selected (3)' });
    await user.click(deleteSelected);

    const dialog = screen.getByRole('dialog', { name: 'Delete 3 episodes?' });
    expect(within(dialog).getByText('Removes the selected episodes and their audio, transcript and markers from this feed.')).toBeTruthy();
    expect(within(dialog).getByRole('button', { name: 'Cancel' }).className).toContain('max-sm:flex-1');
    expect(within(dialog).getByRole('button', { name: 'Delete 3 episodes' }).className).toContain('max-sm:flex-1');

    await user.click(within(dialog).getByRole('button', { name: 'Delete 3 episodes' }));

    await waitFor(() => {
      expect(mockBulkEpisodeAction).toHaveBeenCalledTimes(1);
    });
    expect(mockBulkEpisodeAction).toHaveBeenCalledWith('test-feed', ['ep-1', 'ep-2', 'ep-3'], 'delete');
    expect(mockDeleteFeedEpisode).not.toHaveBeenCalled();

    const resultDialog = await screen.findByRole('dialog', { name: 'Bulk action complete' });
    expect(within(resultDialog).getByText('Actioned').previousElementSibling?.textContent).toBe('2');
    expect(within(resultDialog).getByText('Skipped').previousElementSibling?.textContent).toBe('1');
    expect(within(resultDialog).getByText('Episodes already queued or processing were skipped.')).toBeTruthy();
    await user.click(within(resultDialog).getByRole('button', { name: 'Close' }));

    expect(screen.getByText('1 episode selected')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Delete selected (1)' })).toBeTruthy();
  });
});

describe('FeedDetail: direct feed', () => {
  const episode = {
    id: 'ep-1', title: 'Example episode', published: '2026-10-10T00:00:00Z', status: 'discovered', jobState: 'idle',
  } as Episode;

  it('says the feed is not processed and hides the actions the server refuses', async () => {
    const user = userEvent.setup();
    renderFeedDetail(makeFeed({ processingMode: 'direct', followerCount: 2 }), [episode]);
    expect(await screen.findByText('This feed is in direct mode, so its episodes are not processed.')).toBeTruthy();
    expect(screen.getByText('2 followers')).toBeTruthy();
    await user.click(await screen.findByRole('checkbox', { name: 'Select Example episode' }));
    expect(screen.getByText('1 episode selected')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /^Process now/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /^Reprocess/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /^Pass-through/ })).toBeNull();
  });

  it('counts one follower in the singular and zero as none', async () => {
    renderFeedDetail(makeFeed({ followerCount: 1 }), [episode]);
    expect(await screen.findByText('1 follower')).toBeTruthy();
  });

  it('shows no direct note on a standard feed and keeps its actions', async () => {
    const user = userEvent.setup();
    renderFeedDetail(makeFeed({ processingMode: 'standard', followerCount: 0 }), [episode]);
    expect(await screen.findByText('No followers')).toBeTruthy();
    expect(screen.queryByText(/direct mode/)).toBeNull();
    await user.click(await screen.findByRole('checkbox', { name: 'Select Example episode' }));
    expect(screen.getByRole('button', { name: /^Process now/ })).toBeTruthy();
  });
});
