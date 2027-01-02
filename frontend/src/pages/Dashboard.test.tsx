// The Dashboard field is the mobile fix (#717): a real input the tap lands on
// directly, since iOS only raises the keyboard for focus inside the gesture.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, renderHook, screen, waitFor, fireEvent, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import Dashboard from './Dashboard';
import { useQuickSearchHotkey } from '../components/QuickSearch';
import type { Feed, EpisodeSummary } from '../api/types';
import { getUiPrefs, reloadUiPrefsFromStorage, setUiPref } from '../utils/uiPrefs';

// A different title than the search fixture below, so grid and results
// panel text never collide in a getByText query.
const FEED: Feed = {
  slug: 'existing-feed',
  title: 'Existing Feed',
  sourceUrl: 'https://example.com/feed.xml',
  feedUrl: 'https://example.com/feed.xml',
  episodeCount: 1,
};

function episodeSummary(overrides: Partial<EpisodeSummary> & { id: string }): EpisodeSummary {
  return {
    title: `Episode ${overrides.id}`,
    published: '2026-09-01T00:00:00Z',
    createdAt: '2026-09-01T00:00:00Z',
    status: 'completed',
    ...overrides,
  };
}

// Two podcasts (title-sortable as Alpha < Zulu) plus a Recents pseudo-feed
// whose latestEpisodes is always empty (#721 known gap): the grouped view
// must exclude it rather than render a broken, empty card for it.
const ZULU_FEED: Feed = {
  slug: 'zulu-show', title: 'Zulu Show',
  sourceUrl: 'https://example.com/zulu.xml', feedUrl: 'https://example.com/zulu.xml',
  episodeCount: 5, artworkUrl: 'https://example.com/zulu.jpg',
  latestEpisodes: [
    episodeSummary({ id: 'z1', jobState: 'queued', status: 'processing' }),
    episodeSummary({ id: 'z2', jobState: 'idle' }),
    episodeSummary({ id: 'z3', jobState: 'idle' }),
    episodeSummary({ id: 'z4', jobState: 'idle' }),
    episodeSummary({ id: 'z5', jobState: 'idle' }),
  ],
};
const ALPHA_FEED: Feed = {
  slug: 'alpha-show', title: 'Alpha Show',
  sourceUrl: 'https://example.com/alpha.xml', feedUrl: 'https://example.com/alpha.xml',
  episodeCount: 0,
  latestEpisodes: [],
};
const RECENTS_FEED: Feed = {
  slug: 'recents', title: 'Recents', feedType: 'recents',
  sourceUrl: '', feedUrl: 'https://example.com/recents.xml',
  episodeCount: 10,
  latestEpisodes: [],
};

function page<T>(feeds: T[]) {
  return { feeds, lastRefreshCompletedAt: null, total: feeds.length, totalPages: 1, page: 1, limit: 24 };
}

// Indirected through a mock so a test can leave the feeds query pending.
const mockFeedsQueryFn = vi.fn(async () => page([FEED]));
const mockEpisodesQueryFn = vi.fn(async () => page([ZULU_FEED, ALPHA_FEED, RECENTS_FEED]));
const mockReprocessEpisode = vi.fn(async () => ({ message: 'ok', mode: 'reprocess' as const }));
// Params of every options build, so a test can assert what the server was asked for.
const feedsQueryParams: Record<string, unknown>[] = [];

vi.mock('../api/feeds', () => ({
  feedsQueryOptions: {
    queryKey: ['feeds'],
    queryFn: () => mockFeedsQueryFn(),
  },
  // Dispatches the way the real endpoint does: the projected request is a
  // different query from the bare one, so the view gating is observable.
  feedsQueryOptionsFor: (params: Record<string, unknown>) => {
    feedsQueryParams.push(params);
    return {
      queryKey: ['feeds', params],
      queryFn: () => (params.includeLatestEpisodes ? mockEpisodesQueryFn() : mockFeedsQueryFn()),
    };
  },
  feedSortDirection: (sortBy: string) => (sortBy === 'title' ? 'asc' : 'desc'),
  refreshFeed: vi.fn(),
  refreshAllFeeds: vi.fn(),
  deleteFeed: vi.fn(),
  reprocessEpisode: () => mockReprocessEpisode(),
}));

const mockExportOpml = vi.fn<(mode?: string) => Promise<void>>(async () => {});
vi.mock('../api/settings', () => ({
  exportOpml: (mode?: string) => mockExportOpml(mode),
  getSettings: async () => ({ llmEnabled: true }),
}));

const mockSearch = vi.fn();
vi.mock('../api/search', () => ({
  search: (...a: unknown[]) => mockSearch(...a),
}));

vi.mock('../api/preferences', () => ({ putUiPreferences: () => Promise.resolve({ preferences: {} }) }));

function resetPrefs() {
  localStorage.clear();
  reloadUiPrefsFromStorage();
}

const mockNavigate = vi.fn();
vi.mock('react-router', async (importOriginal) => ({
  ...(await importOriginal<typeof import('react-router')>()),
  useNavigate: () => mockNavigate,
}));

function renderDashboard(entry = '/') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[entry]}>
        <Dashboard />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('Dashboard search field', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockSearch.mockResolvedValue({
      query: 'ba',
      shows: [{ slug: 'example-podcast', title: 'The Daily Tech Show', snippet: null }],
      episodes: [], transcripts: [], patterns: [], sponsors: [],
    });
  });

  it('renders a real, focusable input above the feed grid', async () => {
    renderDashboard();
    const input = await screen.findByRole('combobox', { name: /search shows, episodes and transcripts/i });
    expect(input.tagName).toBe('INPUT');
    await userEvent.click(input);
    expect(document.activeElement).toBe(input);
  });

  it('queries the unified endpoint at 2+ characters and shows grouped results', async () => {
    renderDashboard();
    const input = await screen.findByRole('combobox');
    await userEvent.type(input, 'ba');
    await waitFor(() => expect(mockSearch).toHaveBeenCalled());
    await waitFor(() => screen.getByText('The Daily Tech Show'));
    expect(screen.getByText('Shows')).toBeTruthy();
  });

  it('does not query below the 2-character minimum', async () => {
    renderDashboard();
    const input = await screen.findByRole('combobox');
    await userEvent.type(input, 'b');
    await waitFor(() => screen.getByText(/type two or more characters/i));
    expect(mockSearch).not.toHaveBeenCalled();
  });

  it('Advanced search link carries the typed query', async () => {
    renderDashboard();
    const input = await screen.findByRole('combobox');
    await userEvent.type(input, 'ba');
    await waitFor(() => screen.getByText('The Daily Tech Show'));
    const link = screen.getByRole('link', { name: 'Advanced search' });
    expect(link.getAttribute('href')).toBe('/search?q=ba');
  });

  it('leaves the global palette trigger inert while the field has focus', async () => {
    const onOpen = vi.fn();
    renderDashboard();
    renderHook(() => useQuickSearchHotkey(onOpen));
    const input = await screen.findByRole('combobox');
    await userEvent.type(input, 'b');
    expect(onOpen).not.toHaveBeenCalled();
    expect((input as HTMLInputElement).value).toBe('b');
  });

  // Rows are not focusable, so a click blurs the input: without the panel's
  // mousedown guard the container onBlur unmounts the row before its click fires.
  it('clicking a result row navigates', async () => {
    renderDashboard();
    const input = await screen.findByRole('combobox');
    await userEvent.type(input, 'ba');
    await waitFor(() => screen.getByText('The Daily Tech Show'));
    await userEvent.click(screen.getByText('The Daily Tech Show'));
    expect(mockNavigate).toHaveBeenCalledWith('/feeds/example-podcast');
  });

  it('Enter navigates to the active row', async () => {
    renderDashboard();
    const input = await screen.findByRole('combobox');
    await userEvent.type(input, 'ba');
    await waitFor(() => screen.getByText('The Daily Tech Show'));
    await userEvent.keyboard('{Enter}');
    expect(mockNavigate).toHaveBeenCalledWith('/feeds/example-podcast');
  });

  // Escape never blurs the input, so onFocus won't refire on its own: typing
  // must reopen the panel, and a stale Enter must not act on hidden rows.
  it('Escape closes the panel; Enter is inert until typing reopens it', async () => {
    renderDashboard();
    const input = await screen.findByRole('combobox');
    await userEvent.type(input, 'ba');
    await waitFor(() => screen.getByText('The Daily Tech Show'));
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByText('The Daily Tech Show')).toBeNull();
    await userEvent.keyboard('{ArrowDown}{Enter}');
    expect(mockNavigate).not.toHaveBeenCalled();
    await userEvent.type(input, 't');
    await waitFor(() => screen.getByText('The Daily Tech Show'));
  });

  // A mousedown outside the root must close the panel even without a blur:
  // iOS Safari does not reliably blur a focused input for a tap that lands
  // on a non-focusable element, so onBlur alone would miss this.
  it('a mousedown outside the search root closes the panel', async () => {
    renderDashboard();
    const input = await screen.findByRole('combobox');
    await userEvent.type(input, 'ba');
    await waitFor(() => screen.getByText('The Daily Tech Show'));
    fireEvent.mouseDown(document.body);
    expect(screen.queryByText('The Daily Tech Show')).toBeNull();
  });
});

describe('Dashboard delete confirmation', () => {
  it('warns that deleting stops the job when an episode is processing', async () => {
    mockFeedsQueryFn.mockResolvedValueOnce(page([{
      ...FEED,
      statusCounts: { discovered: 0, pending: 0, processing: 1, completed: 0, failed: 0, permanently_failed: 0, deferred: 0, streamed: 0 },
    }]));
    renderDashboard();
    await screen.findByText('Existing Feed');

    await userEvent.click(screen.getByRole('button', { name: 'Delete feed' }));

    expect(screen.getByText('An episode is processing right now. Deleting this podcast will stop it.')).toBeDefined();
  });

  it('does not warn about stopping a job when nothing is processing', async () => {
    renderDashboard();
    await screen.findByText('Existing Feed');

    await userEvent.click(screen.getByRole('button', { name: 'Delete feed' }));

    expect(screen.getByRole('dialog', { name: 'Delete Existing Feed?' })).toBeDefined();
    expect(screen.queryByText(/Deleting this podcast will stop/)).toBeNull();
  });
});

describe('Dashboard OPML export', () => {
  beforeEach(() => vi.clearAllMocks());

  it('opens the feed picker from the responsive toolbar button', async () => {
    renderDashboard();
    await screen.findByText('Existing Feed');
    await userEvent.click(screen.getByRole('button', { name: 'Export OPML' }));

    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('heading', { name: 'Export OPML' })).toBeDefined();
  });
});

describe('Dashboard mobile view menu', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    resetPrefs();
  });

  afterEach(resetPrefs);

  it('switches and persists the selected dashboard view', async () => {
    renderDashboard();
    await screen.findByText('Existing Feed');

    const trigger = screen.getByRole('button', { name: 'View by Feeds' });
    await userEvent.click(trigger);
    expect(screen.getByRole('menuitemradio', { name: 'Feeds' }).getAttribute('aria-checked')).toBe('true');
    await userEvent.click(screen.getByRole('menuitemradio', { name: 'Episodes' }));

    expect(screen.getByRole('button', { name: 'View by Episodes' })).toBeDefined();
    await waitFor(() => expect(getUiPrefs().dashboardView).toBe('episodes'));
    await userEvent.click(screen.getByRole('button', { name: 'View by Episodes' }));
    expect(screen.getByRole('menuitemradio', { name: 'Episodes' }).getAttribute('aria-checked')).toBe('true');
  });
});

describe('Dashboard loading state', () => {
  afterEach(resetPrefs);

  it('shows a card-grid skeleton in grid view, not a page spinner', () => {
    setUiPref('dashboardViewMode', 'grid');
    mockFeedsQueryFn.mockReturnValueOnce(new Promise<never>(() => {}));
    renderDashboard();
    expect(screen.getByTestId('skeleton-stat-cards')).toBeDefined();
    expect(screen.queryByTestId('skeleton-page-header')).toBeNull();
  });

  it('shows a list skeleton when the persisted view mode is list', () => {
    setUiPref('dashboardViewMode', 'list');
    mockFeedsQueryFn.mockReturnValueOnce(new Promise<never>(() => {}));
    renderDashboard();
    expect(screen.getByTestId('skeleton-rows')).toBeDefined();
    expect(screen.queryByTestId('skeleton-page-header')).toBeNull();
  });
});

describe('Dashboard Episodes view', () => {
  afterEach(() => {
    resetPrefs();
  });

  it('groups by podcast at the default cap and excludes the Recents pseudo-feed', async () => {
    renderDashboard();
    await userEvent.click(await screen.findByRole('button', { name: 'Episodes' }));

    await screen.findByRole('heading', { name: 'Zulu Show' });
    screen.getByRole('heading', { name: 'Alpha Show' });
    expect(screen.queryByRole('heading', { name: 'Recents' })).toBeNull();

    // Default N=3: only the first 3 of Zulu's 5 latestEpisodes render.
    expect(screen.getByText('Episode z1')).toBeTruthy();
    expect(screen.getByText('Episode z2')).toBeTruthy();
    expect(screen.getByText('Episode z3')).toBeTruthy();
    expect(screen.queryByText('Episode z4')).toBeNull();
    expect(screen.queryByText('Episode z5')).toBeNull();
  });

  it('group header links to the podcast', async () => {
    renderDashboard();
    await userEvent.click(await screen.findByRole('button', { name: 'Episodes' }));
    const heading = await screen.findByRole('heading', { name: 'Zulu Show' });
    const link = heading.querySelector('a');
    expect(link?.getAttribute('href')).toBe('/feeds/zulu-show');
  });

  it('disables a queued Actions menu while a sibling row stays actionable', async () => {
    const user = userEvent.setup();
    renderDashboard();
    await user.click(await screen.findByRole('button', { name: 'Episodes' }));
    await screen.findByText('Episode z1');
    const queuedRow = screen.getByText('Episode z1').closest('div.relative') as HTMLElement;
    const queuedButton = within(queuedRow).getByRole('button', { name: 'Actions' }) as HTMLButtonElement;
    expect(queuedButton.disabled).toBe(true);
    const siblingRow = screen.getByText('Episode z2').closest('div.relative') as HTMLElement;
    const idleButton = within(siblingRow).getByRole('button', { name: 'Actions' }) as HTMLButtonElement;
    expect(idleButton.disabled).toBe(false);
    await user.click(idleButton);
    expect(screen.getByRole('menuitem', { name: /Reprocess/ })).toBeTruthy();
    await user.keyboard('{Escape}');
  });

  it('renders a feed with no episodes cleanly instead of a broken card', async () => {
    renderDashboard();
    await userEvent.click(await screen.findByRole('button', { name: 'Episodes' }));
    await screen.findByRole('heading', { name: 'Alpha Show' });
    expect(screen.getByText('No episodes yet.')).toBeTruthy();
  });

  it('sends the sort to the server and renders the page in the order it came back', async () => {
    renderDashboard();
    await userEvent.click(await screen.findByRole('button', { name: 'View options' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Sort by title' }));
    await userEvent.click(screen.getByRole('button', { name: 'Episodes' }));

    await screen.findByRole('heading', { name: 'Zulu Show' });
    const projected = feedsQueryParams.filter((p) => p.includeLatestEpisodes);
    expect(projected[projected.length - 1]).toMatchObject({ sortBy: 'title', sortDir: 'asc', page: 1 });
    // Server order is kept verbatim: the page is not re-sorted in the browser.
    const headings = await screen.findAllByRole('heading', { level: 2 });
    expect(headings.map((h) => h.textContent)).toEqual(['Zulu Show', 'Alpha Show']);

    await userEvent.click(screen.getByRole('button', { name: 'Feeds' }));
    expect(getUiPrefs().dashboardSortBy).toBe('title');
  });
});

describe('Dashboard feed pagination', () => {
  beforeEach(() => {
    mockFeedsQueryFn.mockClear();
    mockEpisodesQueryFn.mockClear();
    feedsQueryParams.length = 0;
  });

  afterEach(() => {
    resetPrefs();
    feedsQueryParams.length = 0;
  });

  it('requests a bounded page with the active sort', async () => {
    renderDashboard();
    await screen.findByText('Existing Feed');

    expect(feedsQueryParams.some((p) => p.limit === 24 && p.page === 1 && p.sortBy === 'recent'))
      .toBe(true);
  });

  it('does not fetch the episode projection in Podcasts view', async () => {
    renderDashboard();
    await screen.findByText('Existing Feed');

    expect(mockEpisodesQueryFn).not.toHaveBeenCalled();
  });

  it('does not fetch the bare feed list in Episodes view', async () => {
    renderDashboard();
    await screen.findByText('Existing Feed');
    mockFeedsQueryFn.mockClear();

    await userEvent.click(screen.getByRole('button', { name: 'Episodes' }));
    await screen.findByRole('heading', { name: 'Zulu Show' });

    expect(mockFeedsQueryFn).not.toHaveBeenCalled();
  });

  it('asks for the next page when the pager advances', async () => {
    mockFeedsQueryFn.mockResolvedValue({ ...page([FEED]), total: 50, totalPages: 3 });
    renderDashboard();
    await screen.findByText('Existing Feed');

    await userEvent.click(screen.getByRole('button', { name: 'Next' }));

    await waitFor(() => {
      expect(feedsQueryParams.some((p) => p.page === 2)).toBe(true);
    });
    mockFeedsQueryFn.mockResolvedValue(page([FEED]));
  });
});

describe('Dashboard episodes view: list continuity', () => {
  const episodesResponse = page([ZULU_FEED, ALPHA_FEED, RECENTS_FEED]);

  afterEach(() => {
    resetPrefs();
    mockEpisodesQueryFn.mockImplementation(async () => episodesResponse);
  });

  it('keeps the current groups on screen while a new episode count loads', async () => {
    renderDashboard();
    await userEvent.click(await screen.findByRole('button', { name: 'Episodes' }));
    await screen.findByRole('heading', { name: 'Zulu Show' });

    const before = mockEpisodesQueryFn.mock.calls.length;
    mockEpisodesQueryFn.mockReturnValue(new Promise(() => {}) as never);
    await userEvent.click(screen.getByRole('button', { name: 'View options' }));
    await userEvent.selectOptions(
      screen.getByRole('combobox', { name: 'Episodes per podcast' }), '5');

    await waitFor(() => {
      expect(mockEpisodesQueryFn.mock.calls.length).toBeGreaterThan(before);
    });
    expect(screen.getByRole('heading', { name: 'Zulu Show' })).toBeTruthy();
    expect(screen.queryAllByTestId('skeleton-rows')).toHaveLength(0);
  });
});

describe('Dashboard toolbar heights', () => {
  afterEach(() => {
    resetPrefs();
  });

  it('sizes the Feeds/Episodes switch like the buttons beside it', async () => {
    renderDashboard();
    const group = await screen.findByRole('group', { name: 'Feeds view' });
    expect(group.className).not.toContain('h-11');
    const feedsButton = screen.getByRole('button', { name: 'Feeds' });
    expect(feedsButton.className).toContain('py-1.5');
    expect(feedsButton.className).toContain('text-sm');
    expect(feedsButton.className).toContain('inline-flex');
    expect(feedsButton.className).toContain('items-center');
    expect(feedsButton.className).toContain('justify-center');
  });

  it('gives the grid/list icon buttons a 44px wrapper height and matching min-width', async () => {
    renderDashboard();
    await userEvent.click(await screen.findByRole('button', { name: 'View options' }));
    const gridButton = await screen.findByRole('button', { name: 'Grid' });
    const wrapper = gridButton.closest('div');
    expect(wrapper?.className).toContain('h-11');
    expect(gridButton.className).toContain('min-w-11');
    expect(gridButton.className).toContain('inline-flex');
    expect(gridButton.className).toContain('items-center');
    expect(gridButton.className).toContain('justify-center');
  });

  it('gives the sort icon buttons a 44px wrapper height and matching min-width', async () => {
    renderDashboard();
    await userEvent.click(await screen.findByRole('button', { name: 'View options' }));
    const sortButton = await screen.findByRole('button', { name: 'Sort by recent' });
    const wrapper = sortButton.closest('div');
    expect(wrapper?.className).toContain('h-11');
    expect(sortButton.className).toContain('min-w-11');
  });

  it('puts Refresh all, Export OPML and Add feed on one button recipe', async () => {
    renderDashboard();
    const refreshAll = await screen.findByRole('button', { name: 'Refresh all feeds' });
    const exportOpml = screen.getByRole('button', { name: 'Export OPML' });
    const viewOptions = screen.getByRole('button', { name: 'View options' });
    for (const el of [refreshAll, exportOpml, viewOptions]) {
      expect(el.className).toContain('px-3 py-1.5');
      expect(el.className).toContain('text-sm');
    }

    const addFeed = screen.getByRole('link', { name: 'Add feed' });
    expect(addFeed.className).toContain('px-3 py-1.5');
    expect(addFeed.className).toContain('text-sm');
  });

  it('gives the episodes-per-podcast select a matching 44px height', async () => {
    renderDashboard();
    await userEvent.click(await screen.findByRole('button', { name: 'Episodes' }));
    await userEvent.click(await screen.findByRole('button', { name: 'View options' }));
    const select = await screen.findByRole('combobox', { name: 'Episodes per podcast' });
    expect(select.className).toContain('min-h-10');
  });
});

describe('Dashboard page in the URL', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    feedsQueryParams.length = 0;
    resetPrefs();
    mockFeedsQueryFn.mockImplementation(async () => ({ ...page([FEED]), total: 48, totalPages: 2 }));
  });

  afterEach(() => {
    mockFeedsQueryFn.mockImplementation(async () => page([FEED]));
  });

  it('requests the page named by ?page=2', async () => {
    renderDashboard('/?page=2');
    await screen.findByText('Existing Feed');
    expect(feedsQueryParams.some((p) => p.page === 2)).toBe(true);
    expect(feedsQueryParams.some((p) => p.page === 1)).toBe(false);
  });

  it('resets to page 1 when the sort changes', async () => {
    renderDashboard('/?page=2');
    await screen.findByText('Existing Feed');
    feedsQueryParams.length = 0;
    await userEvent.click(screen.getByRole('button', { name: 'View options' }));
    await userEvent.click(await screen.findByRole('button', { name: /sort by title/i }));
    await waitFor(() => expect(feedsQueryParams.some((p) => p.page === 1)).toBe(true));
    expect(feedsQueryParams[feedsQueryParams.length - 1]?.page).toBe(1);
  });
});

describe('Dashboard followers filter', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    feedsQueryParams.length = 0;
    resetPrefs();
  });

  it('asks the server for feeds with no followers and keeps the filter in the URL', async () => {
    renderDashboard();
    await screen.findByText('Existing Feed');
    expect(feedsQueryParams.every((p) => p.followers === undefined)).toBe(true);
    await userEvent.click(screen.getByRole('button', { name: 'View options' }));
    await userEvent.click(await screen.findByRole('button', { name: 'No followers' }));
    await waitFor(() => expect(feedsQueryParams.some((p) => p.followers === 'none')).toBe(true));
    expect(screen.getByText('Showing feeds with no followers')).toBeTruthy();
  });

  it('reads the filter from ?followers=none and resets to page 1', async () => {
    renderDashboard('/?followers=none&page=2');
    await screen.findByText('Existing Feed');
    expect(feedsQueryParams.some((p) => p.followers === 'none')).toBe(true);
    feedsQueryParams.length = 0;
    await userEvent.click(screen.getByRole('button', { name: 'View options' }));
    await userEvent.click(await screen.findByRole('button', { name: 'All feeds' }));
    await waitFor(() => expect(feedsQueryParams.some((p) => p.followers === undefined && p.page === 1)).toBe(true));
  });

  it('says so when no feed matches and offers all feeds', async () => {
    mockFeedsQueryFn.mockImplementationOnce(async () => page([]));
    renderDashboard('/?followers=none');
    expect(await screen.findByText('Every feed has at least one follower.')).toBeTruthy();
    expect(screen.queryByText('No feeds yet.')).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'Show all feeds' }));
    await waitFor(() => expect(feedsQueryParams[feedsQueryParams.length - 1]?.followers).toBeUndefined());
  });

  it('keeps the first-run empty state when nothing is filtered', async () => {
    mockFeedsQueryFn.mockImplementationOnce(async () => page([]));
    renderDashboard();
    expect(await screen.findByText('No feeds yet.')).toBeTruthy();
  });
});
