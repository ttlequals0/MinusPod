import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, useLocation } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import StatsPage from './StatsPage';
import { setDisplayPrefs } from '../utils/displayPrefs';
import { act } from '@testing-library/react';
import type {
  AddressingStats, CleanupStats, DashboardStats, EpisodeCostResponse, Feed, LedgerFilterOptions,
  ModelUsageResponse, ReviewerStats,
  SystemOneStats,
  LlmStats,
} from '../api/types';

// vi.mock factories are hoisted above module-scope const declarations, so
// fixture data referenced inside them has to be built via vi.hoisted too.
const {
  DASHBOARD, REVIEWER_STATS, FEED, FILTER_OPTIONS, CLEANUP_STATS, SYSTEMONE_STATS, LLM_STATS,
  mockGetAddressingStats, mockGetDashboardStats, mockGetStatsByDay,
  mockGetModelUsageStats, mockGetEpisodeCostStats, mockGetLedgerFilterOptions,
  mockGetEpisodeCostRuns, mockGetStatsByPodcast, mockGetSpendAttempts,
  mockGetReviewerStats,
  mockGetCleanupStats,
  mockGetSystemOneStats,
  mockGetLlmStats,
  mockGetAudioMatchingStats,
  mockGetAdSieveStats,
  mockGetSponsorBlockStats,
  mockGetNetworkStats,
  ADSIEVE_STATS,
  mockGetSettings,
} = vi.hoisted(() => {
  const dashboard: DashboardStats = {
    totalEpisodesProcessed: 0,
    totalRuns: 0,
    episodesWithTimeSaved: 0,
    avgTimeSavedSeconds: 0,
    minTimeSavedSeconds: 0,
    maxTimeSavedSeconds: 0,
    totalTimeSavedSeconds: 0,
    avgAdsRemoved: 0,
    minAdsRemoved: 0,
    maxAdsRemoved: 0,
    totalAdsRemoved: 0,
    avgCostPerEpisode: 0,
    minCostPerEpisode: 0,
    maxCostPerEpisode: 0,
    avgProcessingTimeSeconds: 0,
    minProcessingTimeSeconds: 0,
    maxProcessingTimeSeconds: 0,
    avgEpisodeLengthSeconds: 0,
    minEpisodeLengthSeconds: 0,
    maxEpisodeLengthSeconds: 0,
    totalInputTokens: 0,
    totalOutputTokens: 0,
    totalLlmCost: 0,
    avgInputTokens: 0,
    avgOutputTokens: 0,
    avgAudioCuesDetected: 0,
    minAudioCuesDetected: 0,
    maxAudioCuesDetected: 0,
    totalAudioCuesDetected: 0,
  };
  const reviewerStats: ReviewerStats = {
    totalReviews: 0,
    verdictCounts: { confirmed: 0, adjust: 0, reject: 0, resurrect: 0, inconclusive: 0, failure: 0 },
    pass1AdjustmentCount: 0,
    pass2AdjustmentCount: 0,
    avgBoundaryShiftSeconds: 0,
    resurrectionCount: 0,
    failureCount: 0,
  };
  const addressingStats: AddressingStats = {
    modes: {
      timestamps: {
        runs: 4, windowsJudged: 20, windowsCompliant: 18, compliancePct: 90.0,
        yieldRuns: 0, adsProposed: 0, adsKept: 0, adsDroppedInvalidRef: 0,
        adsDroppedOutOfWindow: 0, adsDroppedTooLong: 0, keptPct: 0.0,
      },
      segment_ids: {
        runs: 2, windowsJudged: 10, windowsCompliant: 6, compliancePct: 60.0,
        yieldRuns: 2, adsProposed: 10, adsKept: 7, adsDroppedInvalidRef: 2,
        adsDroppedOutOfWindow: 1, adsDroppedTooLong: 0, keptPct: 70.0,
      },
    },
  };
  const feed: Feed = {
    slug: 'a-show', title: 'A Show', sourceUrl: 'https://example.com/feed.xml',
    feedUrl: 'https://example.com/feed.xml', episodeCount: 3,
  };
  const emptyModelUsage: ModelUsageResponse = { items: [], total: 0, totalPages: 1, page: 1, limit: 20 };
  const emptyEpisodeCosts: EpisodeCostResponse = { items: [], total: 0, totalPages: 1, page: 1, limit: 20 };
  const cleanupStats: CleanupStats = {
    runs: { total: 1, running: 0, completed: 1, failed: 0, exactAccounting: 1, legacy: 0 },
    patterns: { checked: 3, distinctChecked: 2, modelReviewed: 2, proposed: 1, changed: 1, legacyReportedReviews: 0 },
    actions: {
      trim: { proposed: 1, accepted: 1, applied: 1, reverted: 0 },
      split: { proposed: 1, accepted: 1, applied: 1, reverted: 0 },
      rename: { proposed: 1, accepted: 1, applied: 1, reverted: 0 },
      retire: { proposed: 1, accepted: 1, applied: 1, reverted: 0 },
      flag: { proposed: 1, accepted: 1, applied: 1, reverted: 0 },
      category: { proposed: 1, accepted: 1, applied: 1, reverted: 0 },
      unnamed_sponsor: { proposed: 2, accepted: 1, applied: 0, reverted: 1 },
    },
    usage: { requests: 2, inputTokens: 10, outputTokens: 5, knownCostUsd: '0.1', unknownUsageRequestCount: 0, unknownCostRequestCount: 0 },
    unattributedUsage: null,
    coverage: {
      historicalRunCountWithUnknownSpend: 0,
      proposalHistoryCompleteSince: '2026-01-01',
      unattributedProposalCount: 1,
    },
  };
  const systemOneStats: SystemOneStats = {
    calls: 0, requests: 0, dispatchLatencyMsTotal: 0, dispatchLatencyMsAverage: null, logicalLatencyMsTotal: 0,
    logicalLatencyMsAverage: null,
    tokens: { input: 0, output: 0, unknownRequestCount: 0 },
    costUsd: '0', unknownCostRequestCount: 0,
    outcomes: { completed: 0, failed: 0, inconclusive: 0 },
    reviewReasons: {},
  };
  const llmStats: LlmStats = {
    calls: 0, requests: 0,
    outcomes: { success: 0, failure: 0, inconclusive: 0, inFlight: 0 },
    callLatencyMsAverage: null, dispatchLatencyMsAverage: null,
    tokens: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, reasoning: 0, unknownRequestCount: 0 },
    costUsd: '0', unknownCostRequestCount: 0, byPhase: {},
  };
  const filterOptions: LedgerFilterOptions = {
    providers: ['anthropic', 'openrouter'],
    pairs: [
      { provider: 'anthropic', model: 'claude-sonnet' },
      { provider: 'openrouter', model: 'llama-3' },
    ],
  };
  const adsieveStats = {
    consent: 'contribute', enabled: true, contributing: true, adsCut: 12, secondsSaved: 1500.5, patternMatchedAds: 40,
    topSponsors: [{ sponsor: 'Acme', ads: 7 }, { sponsor: 'Globex', ads: 5 }],
    patternsHeld: 120, patternsByCategory: [{ category: 'sponsor', patterns: 90 }, { category: 'intro', patterns: 30 }],
    patternsMatched: 45, patternsNeverMatched: 60, upvotesSent: 9, downvotesSent: 2,
    downvoteReasons: [{ reason: 'not_an_ad', votes: 2 }], contributed: { created: 3, variant: 1, duplicate: 2, rejected: 1 },
    protectedPatterns: 14, editedPatterns: 2, removedAfterKeeping: 1, since: '2026-12-01T00:00:00Z',
  };
  return {
    ADSIEVE_STATS: adsieveStats,
    mockGetAdSieveStats: vi.fn().mockResolvedValue(adsieveStats),
    mockGetSponsorBlockStats: vi.fn().mockResolvedValue({
      votingEnabled: true, voteBlockReason: null, hasData: true, episodesWithMarks: 41, segmentsUsed: 97, secondsRemoved: 300,
      segmentsByCategory: [{ category: 'sponsor', segments: 97, seconds: 300 }], episodesWaiting: 11, episodesWatching: 12,
      episodesExhausted: 13, submissions: { submitted: 21, duplicate: 1, failed: 0 }, votes: { up: 51, down: 1, failed: 0 },
    }),
    mockGetNetworkStats: vi.fn().mockResolvedValue({ status: 'sync_off', fetchedAt: null, stats: null }),
    DASHBOARD: dashboard,
    REVIEWER_STATS: reviewerStats,
    FEED: feed,
    FILTER_OPTIONS: filterOptions,
    CLEANUP_STATS: cleanupStats,
    SYSTEMONE_STATS: systemOneStats,
    LLM_STATS: llmStats,
    mockGetLlmStats: vi.fn().mockResolvedValue(llmStats),
    mockGetAudioMatchingStats: vi.fn().mockResolvedValue({
      patternsWithAudio: 12, patternsTotal: 40, audioMatches: 130, foundByAudioOnly: 91, notThisAd: 47,
    }),
    mockGetAddressingStats: vi.fn().mockResolvedValue(addressingStats),
    mockGetDashboardStats: vi.fn().mockResolvedValue(dashboard),
    mockGetStatsByDay: vi.fn().mockResolvedValue({ days: [] }),
    mockGetModelUsageStats: vi.fn().mockResolvedValue(emptyModelUsage),
    mockGetEpisodeCostStats: vi.fn().mockResolvedValue(emptyEpisodeCosts),
    mockGetLedgerFilterOptions: vi.fn().mockResolvedValue(filterOptions),
    mockGetEpisodeCostRuns: vi.fn().mockResolvedValue({ runs: [] }),
    mockGetStatsByPodcast: vi.fn().mockResolvedValue({ podcasts: [] }),
    mockGetSpendAttempts: vi.fn().mockResolvedValue({
      runId: null, episodeId: 'ep1', provider: null, attempts: [], total: 0,
      unknownCostCount: 0, knownCostUsd: '0', truncated: false,
    }),
    mockGetReviewerStats: vi.fn().mockResolvedValue(reviewerStats),
    mockGetCleanupStats: vi.fn().mockResolvedValue(cleanupStats),
    mockGetSystemOneStats: vi.fn().mockResolvedValue(systemOneStats),
    mockGetSettings: vi.fn().mockResolvedValue({ llmEnabled: true }),
  };
});

vi.mock('../api/settings', () => ({
  getSettings: (...args: unknown[]) => mockGetSettings(...args),
}));
vi.mock('../api/stats', () => ({
  getDashboardStats: (...args: unknown[]) => mockGetDashboardStats(...args),
  getStatsByDay: (...args: unknown[]) => mockGetStatsByDay(...args),
  getStatsByPodcast: (...args: unknown[]) => mockGetStatsByPodcast(...args),
  getReviewerStats: (...args: unknown[]) => mockGetReviewerStats(...args),
  getAddressingStats: (...args: unknown[]) => mockGetAddressingStats(...args),
  getModelUsageStats: (...args: unknown[]) => mockGetModelUsageStats(...args),
  getEpisodeCostStats: (...args: unknown[]) => mockGetEpisodeCostStats(...args),
  getEpisodeCostRuns: (...args: unknown[]) => mockGetEpisodeCostRuns(...args),
  getLedgerFilterOptions: (...args: unknown[]) => mockGetLedgerFilterOptions(...args),
  getSpendAttempts: (...args: unknown[]) => mockGetSpendAttempts(...args),
  getCleanupStats: (...args: unknown[]) => mockGetCleanupStats(...args),
  getSystemOneStats: (...args: unknown[]) => mockGetSystemOneStats(...args),
  getLlmStats: (...args: unknown[]) => mockGetLlmStats(...args),
  getAudioMatchingStats: (...args: unknown[]) => mockGetAudioMatchingStats(...args),
  getAdSieveStats: (...args: unknown[]) => mockGetAdSieveStats(...args),
  getSponsorBlockStats: (...args: unknown[]) => mockGetSponsorBlockStats(...args),
  getDownloadStats: vi.fn().mockResolvedValue({
    enabled: true, retentionDays: 90, totals: { downloads: 0, requests: 0, uniqueClients: 0, uniqueEpisodes: 0 },
    bySubscriber: [], byPodcast: [], byClient: [], byBlockedClient: [], byDay: [],
  }),
}));
vi.mock('../api/communityNetwork', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/communityNetwork')>()),
  getNetworkStats: (...args: unknown[]) => mockGetNetworkStats(...args),
}));
vi.mock('../api/cueDetections', () => ({
  getCueAggregateStats: vi.fn().mockResolvedValue({
    total: 0, snapped: 0, paired: 0, unused: 0, confirmed: 0, rejected: 0,
    pending: 0, avgScore: null, minScore: null, maxScore: null, confirmRate: null,
    scoreHistogram: [], nearMissHistogram: [], nearMissTotal: 0, unusedReasons: {},
  }),
}));
// jsdom gives ResponsiveContainer no size, so charts render nothing; expose the by-day chart's category order instead.
vi.mock('recharts', async (importOriginal) => {
  const actual = await importOriginal<typeof import('recharts')>();
  return {
    ...actual,
    ResponsiveContainer: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
    BarChart: (props: { data?: Array<{ day?: string }> }) => {
      const days = props.data?.[0]?.day !== undefined ? props.data.map((d) => d.day).join(',') : undefined;
      return <div data-testid="bar-chart" data-days={days} />;
    },
  };
});
vi.mock('../api/feeds', () => ({
  feedsQueryOptions: { queryKey: ['feeds'], queryFn: () => Promise.resolve({ feeds: [FEED] }) },
}));

// Surfaces the in-memory router's query string, which window.location never
// reflects under MemoryRouter.
function LocationProbe() {
  return <span data-testid="location-search">{useLocation().search}</span>;
}

function renderPage(initialEntries: string[] = ['/stats']) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={initialEntries}>
        <StatsPage />
        <LocationProbe />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe('StatsPage addressing modes section', () => {
  it('renders both mode cards with fetched runs/judged/compliance values', async () => {
    renderPage();

    expect(await screen.findByText('Addressing modes')).toBeTruthy();
    expect(screen.getByText('Timestamps')).toBeTruthy();
    expect(screen.getByText('Segment IDs')).toBeTruthy();
    expect(screen.getByText('90.0%')).toBeTruthy();
    expect(screen.getByText('60.0%')).toBeTruthy();
    // Runs and windows-judged values per mode. '2' also appears as the
    // segment_ids Yield runs metric, so count rather than assert-single.
    expect(screen.getByText('4')).toBeTruthy();
    expect(screen.getByText('20')).toBeTruthy();
    expect(screen.getAllByText('2').length).toBeGreaterThan(0);
    expect(screen.getByText('10')).toBeTruthy();
  });

  it('passes the podcast filter through to getAddressingStats', async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByText('Addressing modes');
    // Initial mount: no filter selected yet.
    expect(mockGetAddressingStats).toHaveBeenCalledWith(undefined);

    await user.selectOptions(screen.getByRole('combobox', { name: /Filter summary cards/ }), 'a-show');

    await waitFor(() => {
      expect(mockGetAddressingStats).toHaveBeenCalledWith('a-show');
    });
  });
});

describe('StatsPage addressing yield', () => {
  it('shows kept rate and drop counts once yield data exists', async () => {
    renderPage();
    expect(await screen.findByText('70.0%')).toBeTruthy();
    expect(screen.getByText('7 / 10')).toBeTruthy();
    expect(screen.getByText(/2 invalid ref/)).toBeTruthy();
  });

  it('says yield has no data yet instead of showing a fake zero', async () => {
    renderPage();
    // The timestamps card in the fixture has yieldRuns 0.
    expect(await screen.findByText('No yield data yet')).toBeTruthy();
  });
});

describe('StatsPage loading placeholders', () => {
  beforeEach(() => {
    mockGetDashboardStats.mockReset();
    mockGetDashboardStats.mockResolvedValue(DASHBOARD);
    mockGetStatsByDay.mockReset();
    mockGetStatsByDay.mockResolvedValue({ days: [] });
  });

  it('shows summary card skeletons while the dashboard query is pending, not a page spinner', async () => {
    mockGetDashboardStats.mockReturnValue(new Promise(() => {}));
    renderPage();
    // The by-day chart heading proves the rest of the page rendered rather
    // than the whole page waiting behind one spinner.
    expect(await screen.findByText('Episodes processed by day')).toBeTruthy();
    expect(screen.getAllByTestId('skeleton-stat-cards').length).toBeGreaterThanOrEqual(1);
  });

  it('shows a chart skeleton while the by-day query is pending', async () => {
    mockGetStatsByDay.mockReturnValue(new Promise(() => {}));
    renderPage();
    expect(await screen.findByText('Total episodes')).toBeTruthy();
    expect(screen.getAllByTestId('skeleton-chart').length).toBeGreaterThanOrEqual(1);
  });

  it('points at AI and processing for enabling the reviewer', async () => {
    renderPage();
    expect(await screen.findByText(/Enable ad reviewer in Settings, AI and processing section/)).toBeTruthy();
  });

  it('says no reviews ran, not to enable the reviewer, when the LLM provider is None', async () => {
    mockGetSettings.mockResolvedValue({ llmEnabled: false });
    renderPage();
    expect(await screen.findByText('No reviews. LLM provider is set to None.')).toBeTruthy();
    expect(screen.queryByText(/Enable ad reviewer/)).toBeNull();
    mockGetSettings.mockResolvedValue({ llmEnabled: true });
  });

  it('shows zero inconclusive reviewer counts as abstentions', async () => {
    renderPage();
    const zeroCard = (await screen.findByText('Abstained')).parentElement;
    expect(zeroCard && within(zeroCard).getByText('0')).toBeTruthy();
  });

  it('shows nonzero inconclusive reviewer counts as abstentions', async () => {
    mockGetReviewerStats.mockResolvedValue({
      ...REVIEWER_STATS,
      verdictCounts: { ...REVIEWER_STATS.verdictCounts, inconclusive: 3 },
    });
    try {
      renderPage();
      const nonzeroCard = await screen.findByText('Abstained');
      expect(within(nonzeroCard.parentElement!).getByText('3')).toBeTruthy();
    } finally {
      mockGetReviewerStats.mockResolvedValue(REVIEWER_STATS);
    }
  });
});

describe('StatsPage LLM cost ledger', () => {
  const MODEL_USAGE_PAGE: ModelUsageResponse = {
    items: [{
      provider: 'anthropic', model: 'claude-sonnet', calls: 12, distinctEpisodes: 5,
      inputTokens: 40000, outputTokens: 8000, knownCostUsd: '1.234500', unknownCostCount: 0,
      cacheReadTokens: 30000, cacheWriteTokens: 2000,
    }],
    total: 40, totalPages: 2, page: 1, limit: 20,
  };
  const EPISODE_COST_PAGE: EpisodeCostResponse = {
    items: [{
      podcastSlug: 'a-show', podcastTitle: 'A Show', episodeId: 'ep-1', episodeTitle: 'Episode One',
      modelsUsed: ['claude-sonnet'], topModel: 'claude-sonnet', runCount: 2, latestRunCostUsd: '0.500000',
      latestRunUnknownCount: 0,
      cumulativeCostUsd: '0.900000', lastActivityAt: '2026-09-01T12:00:00Z',
      unknownCostCount: 0, hasUnknownCost: false,
    }],
    total: 1, totalPages: 1, page: 1, limit: 20,
  };

  it('shows the cache hit rate per model with the raw counts on hover', async () => {
    mockGetModelUsageStats.mockReset();
    mockGetModelUsageStats.mockResolvedValue(MODEL_USAGE_PAGE);
    renderPage();
    // Desktop table and mobile card both mount; each carries the hover title.
    const cells = [...await screen.findAllByText('75%'), await screen.findByText('Cache hit 75%')];
    expect(cells).toHaveLength(2);
    cells.forEach((c) => expect((c.closest('[title]') as HTMLElement).title).toContain('30.0K read'));
  });

  it('shows the three cache rows in the model usage detail panel', async () => {
    renderPage();
    const [open] = await screen.findAllByRole('button', { name: 'Show usage detail for anthropic claude-sonnet' });
    fireEvent.click(open);
    const dl = (await screen.findAllByText('Cache hit rate'))[0].closest('dl') as HTMLElement;
    const d = within(dl);
    expect(d.getByText('Cache read').nextElementSibling?.textContent).toBe('30.0K');
    expect(d.getByText('Cache write').nextElementSibling?.textContent).toBe('2.0K');
    expect(d.getByText('Cache hit rate').nextElementSibling?.textContent).toBe('75%');
  });

  it('adds the cache hit rate to the LLM token hint', async () => {
    mockGetLlmStats.mockResolvedValue({
      ...LLM_STATS, calls: 1, requests: 1,
      tokens: { ...LLM_STATS.tokens, input: 40000, cacheRead: 30000, cacheWrite: 2000 },
    });
    renderPage();
    expect(await screen.findByText(/75% cache hit/)).toBeTruthy();
  });

  function lastMainListParams() {
    const calls = mockGetModelUsageStats.mock.calls;
    return calls[calls.length - 1][0];
  }

  beforeEach(() => {
    // The "loading placeholders" describe above leaves a never-resolving
    // promise on these two mocks after its last test; restore them here so
    // this describe isn't left waiting on a query that never settles.
    mockGetDashboardStats.mockReset();
    mockGetDashboardStats.mockResolvedValue(DASHBOARD);
    mockGetStatsByDay.mockReset();
    mockGetStatsByDay.mockResolvedValue({ days: [] });
    mockGetModelUsageStats.mockReset();
    mockGetModelUsageStats.mockResolvedValue(MODEL_USAGE_PAGE);
    mockGetEpisodeCostStats.mockReset();
    mockGetEpisodeCostStats.mockResolvedValue(EPISODE_COST_PAGE);
    mockGetLedgerFilterOptions.mockReset();
    mockGetLedgerFilterOptions.mockResolvedValue(FILTER_OPTIONS);
    mockGetCleanupStats.mockReset();
    mockGetCleanupStats.mockResolvedValue(CLEANUP_STATS);
    mockGetSystemOneStats.mockReset();
    mockGetSystemOneStats.mockResolvedValue(SYSTEMONE_STATS);
    mockGetLlmStats.mockReset();
    mockGetLlmStats.mockResolvedValue(LLM_STATS);
  });

  it('paginates and sorts the model-usage list server-side, keyed by its params', async () => {
    const user = userEvent.setup();
    renderPage();
    const table = await screen.findByRole('table', { name: 'Provider and model usage' });
    await within(table).findByText('claude-sonnet');

    await user.click(within(table).getByRole('button', { name: /Calls/ }));
    await waitFor(() => {
      expect(lastMainListParams()).toMatchObject({ sortBy: 'calls', sortDir: 'desc', page: 1 });
    });

    await user.click(screen.getByRole('button', { name: 'Next' }));
    await waitFor(() => {
      expect(lastMainListParams()).toMatchObject({ page: 2 });
    });
  });

  it('sorts model usage from mobile controls and resets pagination', async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByRole('combobox', { name: 'Sort model usage by' });
    await user.click(screen.getByRole('button', { name: 'Next' }));
    await user.selectOptions(screen.getByRole('combobox', { name: 'Sort model usage by' }), 'calls');
    await waitFor(() => {
      expect(lastMainListParams()).toMatchObject({ page: 1, sortBy: 'calls', sortDir: 'desc' });
    });
    await user.click(screen.getByRole('button', { name: 'Descending, switch to ascending (model usage)' }));
    await waitFor(() => {
      expect(lastMainListParams()).toMatchObject({ sortBy: 'calls', sortDir: 'asc' });
    });
  });

  it('resets both ledger lists to page 1 when a filter changes', async () => {
    const user = userEvent.setup();
    renderPage();
    const table = await screen.findByRole('table', { name: 'Provider and model usage' });
    await within(table).findByText('claude-sonnet');

    await user.click(screen.getByRole('button', { name: 'Next' }));
    await waitFor(() => {
      expect(lastMainListParams()).toMatchObject({ page: 2 });
    });

    await user.selectOptions(screen.getByRole('combobox', { name: 'Filter spend by podcast' }), 'a-show');
    await waitFor(() => {
      expect(lastMainListParams()).toMatchObject({ page: 1, podcastSlug: 'a-show' });
    });
  });

  it('links each episode-cost row to the episode detail page', async () => {
    renderPage();
    const table = await screen.findByRole('table', { name: 'Episode costs' });
    const link = within(table).getByRole('link', { name: 'Episode One' });
    expect(link.getAttribute('href')).toBe('/feeds/a-show/episodes/ep-1');
  });

  it('labels spend as lifetime by default and interval once a date filter is set', async () => {
    renderPage();
    expect(await screen.findByText('Lifetime spend (all recorded runs)')).toBeTruthy();

    fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-01-01' } });
    fireEvent.blur(screen.getByLabelText('From'));
    await waitFor(() => {
      expect(screen.getByText(/Interval spend from 2026-01-01/)).toBeTruthy();
    });
  });

  it('commits a date picked while the field remains focused', async () => {
    renderPage();
    const from = await screen.findByLabelText('From');
    fireEvent.change(from, { target: { value: '2026-01-01' } });
    await waitFor(() => {
      expect(lastMainListParams()).toMatchObject({ from: '2026-01-01' });
    });
  });
});

describe('StatsPage ledger: incomplete cost display', () => {
  const UNPRICED_MODEL_USAGE: ModelUsageResponse = {
    items: [{
      provider: 'openrouter', model: 'llama-3', calls: 12, distinctEpisodes: 5,
      inputTokens: 40000, outputTokens: 8000, knownCostUsd: '1.234500', unknownCostCount: 3,
      cacheReadTokens: 0, cacheWriteTokens: 0,
    }],
    total: 1, totalPages: 1, page: 1, limit: 20,
  };
  const UNPRICED_EPISODE_COSTS: EpisodeCostResponse = {
    items: [{
      podcastSlug: 'a-show', podcastTitle: 'A Show', episodeId: 'ep-1', episodeTitle: 'Episode One',
      modelsUsed: ['llama-3'], topModel: 'llama-3', runCount: 2, latestRunCostUsd: '0.000000',
      latestRunUnknownCount: 2,
      cumulativeCostUsd: '0.900000', lastActivityAt: '2026-09-01T12:00:00Z',
      unknownCostCount: 4, hasUnknownCost: true,
    }],
    total: 1, totalPages: 1, page: 1, limit: 20,
  };

  beforeEach(() => {
    mockGetDashboardStats.mockReset();
    mockGetDashboardStats.mockResolvedValue(DASHBOARD);
    mockGetStatsByDay.mockReset();
    mockGetStatsByDay.mockResolvedValue({ days: [] });
    mockGetModelUsageStats.mockReset();
    mockGetModelUsageStats.mockResolvedValue(UNPRICED_MODEL_USAGE);
    mockGetEpisodeCostStats.mockReset();
    mockGetEpisodeCostStats.mockResolvedValue(UNPRICED_EPISODE_COSTS);
    mockGetLedgerFilterOptions.mockReset();
    mockGetLedgerFilterOptions.mockResolvedValue(FILTER_OPTIONS);
  });

  it('labels a partly unpriced model row as known spend, not as the total', async () => {
    renderPage();
    const table = await screen.findByRole('table', { name: 'Provider and model usage' });
    expect(within(table).getByText(/Known \$1\.2345/)).toBeTruthy();
    expect(within(table).getAllByText('Incomplete').length).toBeGreaterThan(0);
    expect(within(table).getByText('3 of 12 calls unpriced')).toBeTruthy();
  });

  it('says the breakdown is unavailable when an episode has no priced spend', async () => {
    renderPage();
    const table = await screen.findByRole('table', { name: 'Episode costs' });
    expect(within(table).getByText('Breakdown unavailable')).toBeTruthy();
    expect(within(table).getByText(/Known \$0\.9000/)).toBeTruthy();
    expect(within(table).getAllByText('Incomplete').length).toBe(1);
  });

  it('counts the unpriced calls in the badge title', async () => {
    renderPage();
    const table = await screen.findByRole('table', { name: 'Episode costs' });
    expect(within(table).getByText('Incomplete').getAttribute('title')).toMatch(/4 unpriced calls/);
  });
});

describe('StatsPage ledger: failed queries', () => {
  beforeEach(() => {
    mockGetDashboardStats.mockReset();
    mockGetDashboardStats.mockResolvedValue(DASHBOARD);
    mockGetStatsByDay.mockReset();
    mockGetStatsByDay.mockResolvedValue({ days: [] });
    mockGetModelUsageStats.mockReset();
    mockGetEpisodeCostStats.mockReset();
    mockGetEpisodeCostStats.mockResolvedValue({ items: [], total: 0, totalPages: 1, page: 1, limit: 20 });
    mockGetLedgerFilterOptions.mockReset();
    mockGetLedgerFilterOptions.mockResolvedValue(FILTER_OPTIONS);
  });

  it('tells a failed usage request apart from an absence of spend, and retries', async () => {
    const user = userEvent.setup();
    mockGetModelUsageStats.mockRejectedValueOnce(new Error('HTTP 500'));
    mockGetModelUsageStats.mockResolvedValue({ items: [], total: 0, totalPages: 1, page: 1, limit: 20 });
    renderPage();

    const alert = await screen.findByText(/Could not load provider and model usage/);
    expect(alert.textContent).toMatch(/not an absence of spend/);
    expect(screen.queryByRole('table', { name: 'Provider and model usage' })).toBeNull();

    await user.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('table', { name: 'Provider and model usage' })).toBeTruthy();
  });

  it('says the filter options are incomplete when their request fails', async () => {
    mockGetModelUsageStats.mockResolvedValue({ items: [], total: 0, totalPages: 1, page: 1, limit: 20 });
    mockGetLedgerFilterOptions.mockRejectedValue(new Error('HTTP 503'));
    renderPage();

    expect(await screen.findByText(/Could not load the provider and model filter options/)).toBeTruthy();
  });
});

describe('StatsPage ledger filters', () => {
  beforeEach(() => {
    mockGetDashboardStats.mockReset();
    mockGetDashboardStats.mockResolvedValue(DASHBOARD);
    mockGetStatsByDay.mockReset();
    mockGetStatsByDay.mockResolvedValue({ days: [] });
    mockGetModelUsageStats.mockReset();
    mockGetModelUsageStats.mockResolvedValue({ items: [], total: 0, totalPages: 1, page: 1, limit: 20 });
    mockGetEpisodeCostStats.mockReset();
    mockGetEpisodeCostStats.mockResolvedValue({ items: [], total: 0, totalPages: 1, page: 1, limit: 20 });
    mockGetLedgerFilterOptions.mockReset();
    mockGetLedgerFilterOptions.mockResolvedValue(FILTER_OPTIONS);
  });

  it('fills the filter selects from the dedicated options endpoint', async () => {
    renderPage();
    const providers = await screen.findByRole('combobox', { name: 'Filter spend by provider' });
    await waitFor(() => {
      expect(within(providers).getByRole('option', { name: 'openrouter' })).toBeTruthy();
    });
    const models = screen.getByRole('combobox', { name: 'Filter spend by model' });
    expect(within(models).getByRole('option', { name: 'llama-3' })).toBeTruthy();
  });

  it('shows cleanup accounting separately and applies all spend filters', async () => {
    const user = userEvent.setup();
    renderPage();
    expect(await screen.findByText('Pattern cleanup activity')).toBeTruthy();
    expect(await screen.findByText('Tracked pattern checks')).toBeTruthy();
    expect(screen.getByRole('row', { name: /Sponsor renames/ })).toBeTruthy();
    for (const [action, label] of Object.entries({
      trim: 'Trims', split: 'Splits', rename: 'Sponsor renames',
      retire: 'Retirements', flag: 'Flags', category: 'Category changes',
      unnamed_sponsor: 'Sponsor removals',
    })) {
      const card = screen.getByRole('heading', { name: label }).parentElement!;
      const values = card.querySelectorAll('dd');
      const counts = CLEANUP_STATS.actions[action as keyof typeof CLEANUP_STATS.actions];
      expect(within(card).getAllByRole('term').map((term) => term.textContent)).toEqual([
        'Proposed', 'Accepted', 'Applied', 'Reverted',
      ]);
      expect(Array.from(values, (value) => value.textContent)).toEqual([
        String(counts.proposed), String(counts.accepted), String(counts.applied), String(counts.reverted),
      ]);
    }
    expect(screen.getByText('Cleanup request usage')).toBeTruthy();
    expect(screen.getByText(/Proposal history is complete since 2026-01-01/)).toBeTruthy();

    fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-01-01' } });
    fireEvent.change(screen.getByLabelText('To'), { target: { value: '2026-01-31' } });
    fireEvent.blur(screen.getByLabelText('From'));
    await user.selectOptions(screen.getByRole('combobox', { name: 'Filter spend by podcast' }), 'a-show');
    await user.selectOptions(screen.getByRole('combobox', { name: 'Filter spend by provider' }), 'anthropic');
    await user.selectOptions(screen.getByRole('combobox', { name: 'Filter spend by model' }), 'claude-sonnet');

    await waitFor(() => {
      expect(mockGetCleanupStats).toHaveBeenLastCalledWith({
        from: '2026-01-01', to: '2026-01-31', podcastSlug: 'a-show', provider: 'anthropic', model: 'claude-sonnet',
      });
      expect(mockGetSystemOneStats).toHaveBeenLastCalledWith({
        from: '2026-01-01', to: '2026-01-31', podcastSlug: 'a-show', provider: 'anthropic', model: 'claude-sonnet',
      });
    });
  });

  it('shows a positive known cost below display precision as nonzero', async () => {
    mockGetCleanupStats.mockResolvedValue({
      ...CLEANUP_STATS,
      usage: { ...CLEANUP_STATS.usage, knownCostUsd: '0.000000042' },
    });
    renderPage();
    expect(await screen.findByText('<$0.0001')).toBeTruthy();
  });

  it('shows tiny System One costs as nonzero and still renders reasons from earlier review calls', async () => {
    mockGetSystemOneStats.mockResolvedValue({
      ...SYSTEMONE_STATS,
      calls: 1,
      costUsd: '0.000000042',
      outcomes: { completed: 0, failed: 0, inconclusive: 1 },
      reviewReasons: { transcript_gap: 1 },
    });
    renderPage();
    expect(await screen.findByText('Review outcomes by reason')).toBeTruthy();
    expect(screen.getByText((_, element) => element?.tagName === 'LI' && element.textContent?.includes('transcript_gap') === true)).toBeTruthy();
    expect(screen.queryByText(/Review refinements/)).toBeNull();
    expect(screen.getAllByText('<$0.0001')).toHaveLength(2);
  });

  it('narrows the model list to the selected provider', async () => {
    const user = userEvent.setup();
    renderPage();
    const providers = await screen.findByRole('combobox', { name: 'Filter spend by provider' });
    await waitFor(() => {
      expect(within(providers).getByRole('option', { name: 'anthropic' })).toBeTruthy();
    });

    await user.selectOptions(providers, 'anthropic');

    const models = screen.getByRole('combobox', { name: 'Filter spend by model' });
    expect(within(models).getByRole('option', { name: 'claude-sonnet' })).toBeTruthy();
    expect(within(models).queryByRole('option', { name: 'llama-3' })).toBeNull();
  });

  it("sends the plain date the backend reads as a whole day of the browser's time zone", async () => {
    renderPage();
    await waitFor(() => expect(mockGetLedgerFilterOptions).toHaveBeenCalled());

    fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-01-01' } });
    fireEvent.change(screen.getByLabelText('To'), { target: { value: '2026-01-31' } });
    fireEvent.blur(screen.getByLabelText('From'));
    fireEvent.blur(screen.getByLabelText('To'));

    await waitFor(() => {
      const calls = mockGetEpisodeCostStats.mock.calls;
      expect(calls[calls.length - 1][0]).toMatchObject({ from: '2026-01-01', to: '2026-01-31' });
    });
    expect(screen.getByText(/\(whole days, both included\)/)).toBeTruthy();
  });

  it('clears either date bound without changing the other', async () => {
    renderPage();
    const from = await screen.findByLabelText('From') as HTMLInputElement;
    const to = screen.getByLabelText('To') as HTMLInputElement;
    fireEvent.change(from, { target: { value: '2026-01-01' } });
    fireEvent.change(to, { target: { value: '2026-01-31' } });
    fireEvent.change(from, { target: { value: '' } });
    fireEvent.blur(from);
    expect(to.value).toBe('2026-01-31');
    await waitFor(() => expect(mockGetCleanupStats).toHaveBeenLastCalledWith(expect.objectContaining({ from: undefined, to: '2026-01-31' })));
    fireEvent.change(to, { target: { value: '' } });
    fireEvent.blur(to);
    await waitFor(() => expect(mockGetCleanupStats).toHaveBeenLastCalledWith(expect.objectContaining({ from: undefined, to: undefined })));
    expect(screen.getByText('Lifetime spend (all recorded runs)')).toBeTruthy();
  });

  it('flags reversed dates while keeping each URL bound separate', async () => {
    renderPage();
    const from = await screen.findByLabelText('From') as HTMLInputElement;
    const to = screen.getByLabelText('To') as HTMLInputElement;
    fireEvent.change(from, { target: { value: '2026-01-31' } });
    fireEvent.change(to, { target: { value: '2026-01-01' } });
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', 'From date must be on or before To date.');
    expect(from.max).toBe('2026-01-01');
    expect(to.min).toBe('2026-01-31');
    await waitFor(() => expect(mockGetCleanupStats).toHaveBeenLastCalledWith(expect.objectContaining({ from: '2026-01-31', to: '2026-01-01' })));
    fireEvent.change(to, { target: { value: '2026-02-01' } });
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
  });

  it('associates visible labels with each spend dropdown', async () => {
    renderPage();
    for (const [name, label] of [['podcast', 'Podcast'], ['provider', 'Provider'], ['model', 'Model']]) {
      const select = await screen.findByRole('combobox', { name: `Filter spend by ${name}` });
      expect(document.querySelector(`label[for="${select.id}"]`)?.textContent).toBe(label);
    }
  });

  it.each([
    [320, '320 ms'],
    [1250, '1,250 ms'],
    [320.125, '320.125 ms'],
    [0, '0 ms'],
    [null, 'Unknown'],
  ])('shows average latency %s in milliseconds as %s', async (average, expected) => {
    mockGetSystemOneStats.mockResolvedValue({
      ...SYSTEMONE_STATS, calls: 1, logicalLatencyMsAverage: average,
    });
    renderPage();
    const values = await screen.findAllByText(expected);
    expect(values.some((value) => document.getElementById('stats-systemone')?.contains(value))).toBe(true);
  });

  it('shows the average request time per HTTP request', async () => {
    mockGetSystemOneStats.mockResolvedValue({
      ...SYSTEMONE_STATS, calls: 1, requests: 2, dispatchLatencyMsAverage: 1250,
    });
    renderPage();
    const value = await screen.findByText('1,250 ms');
    const native = within(document.getElementById('stats-systemone')!);
    expect(native.getByText('Average request time')).toBeTruthy();
    expect(native.getByText('Per HTTP request')).toBeTruthy();
    expect(native.getByText('1,250 ms')).toBe(value);
  });

  it('renders the LLM calls section with its empty state', async () => {
    renderPage();
    const section = await waitFor(() => {
      const el = document.getElementById('stats-llm');
      expect(el).not.toBeNull();
      return within(el!);
    });
    expect(section.getByRole('heading', { level: 2, name: 'LLM calls' })).toBeTruthy();
    expect(await section.findByText('No LLM calls match these filters.')).toBeTruthy();
  });

  it('renders LLM call cards and calls by phase', async () => {
    mockGetLlmStats.mockResolvedValue({
      ...LLM_STATS, calls: 3, requests: 4,
      outcomes: { success: 2, failure: 1, inconclusive: 0, inFlight: 1 },
      callLatencyMsAverage: 2000, dispatchLatencyMsAverage: 90,
      costUsd: '0.75', byPhase: { review: { calls: 1, costUsd: '0.25' }, detection: { calls: 2, costUsd: '0.5' } },
    });
    renderPage();
    const section = within(await waitFor(() => {
      const el = document.getElementById('stats-llm');
      expect(el).not.toBeNull();
      return el!;
    }));
    expect(await section.findByText('2 / 1 / 0')).toBeTruthy();
    expect(section.getByText('1 in flight')).toBeTruthy();
    expect(section.getByText('2,000 ms')).toBeTruthy();
    expect(section.getByText('90 ms')).toBeTruthy();
    expect(section.getByText('Calls by phase')).toBeTruthy();
    const phaseTable = within(section.getByRole('table', { name: 'Calls by phase' }));
    expect(phaseTable.getAllByRole('columnheader').map((h) => h.textContent)).toEqual(['Phase', 'Calls', 'Cost']);
    const rows = phaseTable.getAllByRole('row').slice(1);
    expect(rows.map((r) => r.textContent)).toEqual([expect.stringMatching(/^detection2/), expect.stringMatching(/^review1/)]);
    expect(within(rows[0]).getByText('2')).toBeTruthy();
  });

  it('does not imply measured usage when a logical call sends no HTTP request', async () => {
    mockGetSystemOneStats.mockResolvedValue({ ...SYSTEMONE_STATS, calls: 1, outcomes: { completed: 0, failed: 1, inconclusive: 0 } });
    renderPage();
    expect((await screen.findAllByText('No recorded requests')).length).toBe(2);
    const nativeStats = within(document.getElementById('stats-systemone')!);
    expect(nativeStats.getByText('Calls').parentElement?.parentElement?.textContent).not.toContain('All requests priced');
    expect(nativeStats.getByText('Average call time')).toBeTruthy();
  });
});

describe('StatsPage episode costs: expandable run/phase breakdown', () => {
  const MULTI_MODEL_COSTS: EpisodeCostResponse = {
    items: [{
      podcastSlug: 'a-show', podcastTitle: 'A Show', episodeId: 'ep-1',
      episodeTitle: 'Episode One',
      modelsUsed: ['claude-opus-4', 'claude-sonnet-5', 'gpt-4o'],
      topModel: 'claude-opus-4', runCount: 1, latestRunCostUsd: '2.980000',
      latestRunUnknownCount: 0,
      cumulativeCostUsd: '2.980000', lastActivityAt: '2026-09-01T12:00:00Z',
      unknownCostCount: 0, hasUnknownCost: false,
    }],
    total: 1, totalPages: 1, page: 1, limit: 20,
  };
  const RUNS = {
    runs: [{
      runNumber: 1, processedAt: '2026-09-01T12:00:00Z', status: 'completed' as const,
      adsDetected: 4, processingDurationSeconds: 120, errorMessage: null,
      inputTokens: 530000, outputTokens: 16000, llmCost: 2.98, hasLog: false,
      stats: null, breakdownAvailable: true,
      phases: [{
        phaseKey: 'detection', invokingPass: 1, provider: 'anthropic',
        configuredModel: 'claude-opus-4', returnedModel: 'claude-opus-4',
        inputTokens: 125000, outputTokens: 3400, cacheReadTokens: 0,
        cacheWriteTokens: 0, reasoningTokens: 0, costUsd: '2.130000',
        costSource: 'estimated' as const,
      }],
    }],
  };

  beforeEach(() => {
    mockGetDashboardStats.mockReset();
    mockGetDashboardStats.mockResolvedValue(DASHBOARD);
    mockGetStatsByDay.mockReset();
    mockGetStatsByDay.mockResolvedValue({ days: [] });
    mockGetModelUsageStats.mockReset();
    mockGetModelUsageStats.mockResolvedValue({ items: [], total: 0, totalPages: 1, page: 1, limit: 20 });
    mockGetEpisodeCostStats.mockReset();
    mockGetEpisodeCostStats.mockResolvedValue(MULTI_MODEL_COSTS);
    mockGetLedgerFilterOptions.mockReset();
    mockGetLedgerFilterOptions.mockResolvedValue(FILTER_OPTIONS);
    mockGetEpisodeCostRuns.mockReset();
    mockGetEpisodeCostRuns.mockResolvedValue(RUNS);
  });

  it('shows the most-expensive model first with a +N count', async () => {
    renderPage();
    const table = await screen.findByRole('table', { name: 'Episode costs' });
    expect(within(table).getByText('claude-opus-4')).toBeTruthy();
    expect(within(table).getByText('+2')).toBeTruthy();
  });

  it('fetches and renders the run/phase breakdown when expanded', async () => {
    const user = userEvent.setup();
    renderPage();
    const table = await screen.findByRole('table', { name: 'Episode costs' });
    await user.click(within(table).getByRole('button', { name: /Show run breakdown for Episode One/ }));
    await waitFor(() => expect(mockGetEpisodeCostRuns).toHaveBeenCalledWith('a-show', 'ep-1'));
    // The episode row expands to the run table (grouped by run); expanding the
    // run reveals its per-phase, per-model breakdown.
    const runToggles = await screen.findAllByRole('button', { name: /Show details for run/ });
    await user.click(runToggles[0]);
    await waitFor(() => expect(screen.getAllByText(/Detection/).length).toBeGreaterThan(0));
    expect(screen.getAllByText('claude-opus-4').length).toBeGreaterThan(1);
  });
});

describe('StatsPage spend section: copy, labels and table chrome', () => {
  const PODCASTS = {
    podcasts: [{
      podcastSlug: 'a-show', podcastTitle: 'A Show', episodeCount: 3, runCount: 4,
      totalAds: 9, avgAds: 3, avgEpisodeLengthSeconds: 1800, avgTimeSavedSeconds: 120,
      totalCost: 1.5, totalInputTokens: 1000, totalOutputTokens: 200, avgTokensPerEpisode: 400,
    }],
  };

  beforeEach(() => {
    mockGetDashboardStats.mockReset();
    mockGetDashboardStats.mockResolvedValue(DASHBOARD);
    mockGetStatsByDay.mockReset();
    mockGetStatsByDay.mockResolvedValue({ days: [] });
    mockGetModelUsageStats.mockReset();
    mockGetModelUsageStats.mockResolvedValue({ items: [], total: 0, totalPages: 1, page: 1, limit: 20 });
    mockGetEpisodeCostStats.mockReset();
    mockGetEpisodeCostStats.mockResolvedValue({ items: [], total: 0, totalPages: 1, page: 1, limit: 20 });
    mockGetStatsByPodcast.mockReset();
    mockGetStatsByPodcast.mockResolvedValue({ podcasts: [] });
  });

  it('names the section for spend rather than for the table it is stored in', async () => {
    renderPage();
    expect(await screen.findByRole('heading', { name: 'Spend' })).toBeTruthy();
    expect(screen.queryByText(/ledger/i)).toBeNull();
  });

  it('gives the two date fields visible labels', async () => {
    renderPage();
    const from = await screen.findByLabelText('From');
    expect(from.getAttribute('type')).toBe('date');
    expect(screen.getByLabelText('To').getAttribute('type')).toBe('date');
    expect(from.id).toBeTruthy();
    expect(document.querySelector(`label[for="${from.id}"]`)?.textContent).toBe('From');
    expect(screen.queryByRole('button', { name: 'Open from date picker' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Open to date picker' })).toBeNull();
  });

  it('sizes the spend-table placeholders to rows, not to a chart', async () => {
    mockGetModelUsageStats.mockReturnValue(new Promise(() => {}));
    mockGetEpisodeCostStats.mockReturnValue(new Promise(() => {}));
    renderPage();
    await waitFor(() => expect(screen.getAllByTestId('skeleton-rows').length).toBe(2));
  });

  it('keeps the previous page on screen while the next one loads', async () => {
    const user = userEvent.setup();
    mockGetModelUsageStats.mockResolvedValue({
      items: [{
        provider: 'anthropic', model: 'claude-sonnet', calls: 12, distinctEpisodes: 5,
        inputTokens: 40000, outputTokens: 8000, knownCostUsd: '1.234500', unknownCostCount: 0,
        cacheReadTokens: 0, cacheWriteTokens: 0,
      }],
      total: 40, totalPages: 2, page: 1, limit: 20,
    });
    renderPage();
    const table = await screen.findByRole('table', { name: 'Provider and model usage' });
    await within(table).findByText('claude-sonnet');

    mockGetModelUsageStats.mockReturnValue(new Promise(() => {}));
    await user.click(screen.getAllByRole('button', { name: 'Next' })[0]);

    await waitFor(() => expect(mockGetModelUsageStats).toHaveBeenCalledTimes(2));
    const live = screen.getByRole('table', { name: 'Provider and model usage' });
    expect(within(live).getByText('claude-sonnet')).toBeTruthy();
    expect(screen.queryAllByTestId('skeleton-rows')).toHaveLength(0);
  });

  it('gives the by-podcast table the same accessible sort headers as the spend tables', async () => {
    mockGetStatsByPodcast.mockResolvedValue(PODCASTS);
    renderPage();
    const table = await screen.findByRole('table', { name: 'Podcast totals' });
    const header = within(table).getByRole('columnheader', { name: 'Episodes' });
    expect(header.getAttribute('aria-sort')).toBe('none');
    expect(within(header).getByRole('button', { name: 'Episodes' })).toBeTruthy();
  });

  it('links the podcast title in the by-podcast table to the feed', async () => {
    mockGetStatsByPodcast.mockResolvedValue(PODCASTS);
    renderPage();
    const table = await screen.findByRole('table', { name: 'Podcast totals' });
    expect(within(table).getByRole('link', { name: 'A Show' }).getAttribute('href')).toBe('/feeds/a-show');
  });
});

// Populated ledger fixtures: the empty-state page hides the table chrome the
// alignment, URL-state and attempts-panel behavior live in.
const MODEL_USAGE_ROW = {
  provider: 'anthropic', model: 'claude-sonnet', calls: 12, distinctEpisodes: 3,
  inputTokens: 1000, outputTokens: 200, knownCostUsd: '1.25', unknownCostCount: 2,
  cacheReadTokens: 0, cacheWriteTokens: 0,
};
const EPISODE_COST_ROW = {
  podcastSlug: 'a-show', podcastTitle: 'A Show', episodeId: 'ep1', episodeTitle: 'Episode One',
  modelsUsed: ['claude-sonnet'], topModel: 'claude-sonnet', runCount: 2,
  latestRunCostUsd: '0.50', latestRunUnknownCount: 0, cumulativeCostUsd: '1.25',
  lastActivityAt: '2026-09-01T10:00:00Z', unknownCostCount: 2, hasUnknownCost: true,
};

function populateLedger() {
  mockGetModelUsageStats.mockResolvedValue({
    items: [MODEL_USAGE_ROW], total: 1, totalPages: 1, page: 1, limit: 20,
  });
  mockGetEpisodeCostStats.mockResolvedValue({
    items: [EPISODE_COST_ROW], total: 1, totalPages: 1, page: 1, limit: 20,
  });
  mockGetStatsByPodcast.mockResolvedValue({
    podcasts: [{
      podcastSlug: 'a-show', podcastTitle: 'A Show', episodeCount: 3, runCount: 4,
      totalAds: 9, avgAds: 3, avgTimeSavedSeconds: 60, avgEpisodeLengthSeconds: 1800,
      totalCost: 1.25, avgTokensPerEpisode: 400, totalInputTokens: 1000, totalOutputTokens: 200,
    }],
  });
}

function emptyLedger() {
  mockGetModelUsageStats.mockResolvedValue({ items: [], total: 0, totalPages: 1, page: 1, limit: 20 });
  mockGetEpisodeCostStats.mockResolvedValue({ items: [], total: 0, totalPages: 1, page: 1, limit: 20 });
  mockGetStatsByPodcast.mockResolvedValue({ podcasts: [] });
}

describe('StatsPage with populated spend data', () => {
  beforeEach(() => populateLedger());
  afterEach(() => emptyLedger());

  it('offers a section index that reaches Spend directly', async () => {
    const { container } = renderPage();
    const index = await screen.findByRole('navigation', { name: 'Stats sections' });

    const spend = within(index).getByRole('link', { name: 'Spend' });
    const native = container.querySelector('#stats-systemone')!;
    const spendCard = container.querySelector('#stats-spend')!;
    expect(native.parentElement).toBe(spendCard.parentElement);
    expect(spendCard.contains(native)).toBe(false);
    expect(container.querySelectorAll('#stats-systemone')).toHaveLength(1);
    expect(within(native as HTMLElement).getByRole('heading', { level: 2, name: 'System One calls' })).toBeTruthy();
    expect(within(native as HTMLElement).getByText(/Uses the Spend filters above/)).toBeTruthy();
    expect(within(index).getByRole('link', { name: 'System One' })).toBeTruthy();
    expect(spend.getAttribute('href')).toBe('#stats-spend');
    // Every listed section exists on the page.
    for (const link of within(index).getAllByRole('link')) {
      const id = (link.getAttribute('href') ?? '').slice(1);
      expect(container.querySelector(`#${id}`)).not.toBeNull();
    }
  });

  it('right-aligns the numeric headers of both ledger tables', async () => {
    renderPage();
    const usage = await screen.findByRole('table', { name: 'Provider and model usage' });
    for (const label of ['Calls', 'Known cost', 'Coverage']) {
      expect(within(usage).getByRole('columnheader', { name: new RegExp(label, 'i') }).className)
        .toContain('text-right');
    }
    const costs = screen.getByRole('table', { name: 'Episode costs' });
    for (const label of ['Runs', 'Latest run', 'Cumulative']) {
      expect(within(costs).getByRole('columnheader', { name: new RegExp(label, 'i') }).className)
        .toContain('text-right');
    }
  });

  it('restores provider, sort and page from the URL query', async () => {
    renderPage(['/stats?provider=anthropic&muPage=2&ecSort=runCount&ecDir=asc']);
    await screen.findByRole('table', { name: 'Episode costs' });

    expect(mockGetModelUsageStats).toHaveBeenCalledWith(
      expect.objectContaining({ provider: 'anthropic', page: 2 }));
    expect(mockGetEpisodeCostStats).toHaveBeenCalledWith(
      expect.objectContaining({ sortBy: 'runCount', sortDir: 'asc' }));
  });

  it('writes a sort change back to the URL query', async () => {
    renderPage();
    const usage = await screen.findByRole('table', { name: 'Provider and model usage' });
    fireEvent.click(within(usage).getByRole('button', { name: /Calls/i }));

    await waitFor(() => {
      expect(mockGetModelUsageStats).toHaveBeenCalledWith(
        expect.objectContaining({ sortBy: 'calls', sortDir: 'desc', page: 1 }));
    });
    expect(screen.getByTestId('location-search').textContent).toContain('muSort=calls');
  });

  it('opens the contributing calls behind an Incomplete cumulative amount', async () => {
    mockGetSpendAttempts.mockResolvedValue({
      runId: null, episodeId: 'ep1', provider: null, total: 2, unknownCostCount: 1,
      knownCostUsd: '1.25', truncated: false,
      attempts: [
        {
          attemptId: 'a1', phase: 'detection', invokingPass: 1, provider: 'anthropic',
          credentialSlot: 'primary', model: 'claude-sonnet', returnedModel: null,
          status: 'success', inputTokens: 900, outputTokens: 100, cacheReadTokens: 450, cacheWriteTokens: 0, costUsd: '1.25',
          costSource: 'catalog', createdAt: '2026-09-01T10:00:00Z',
          finalizedAt: '2026-09-01T10:00:05Z',
        },
        {
          attemptId: 'a2', phase: 'review', invokingPass: 1, provider: 'anthropic',
          credentialSlot: 'primary', model: 'claude-haiku', returnedModel: null,
          status: 'inconclusive', inputTokens: 100, outputTokens: 100, cacheReadTokens: null, cacheWriteTokens: null, costUsd: null,
          costSource: null, createdAt: '2026-09-01T10:01:00Z',
          finalizedAt: '2026-09-01T10:01:02Z',
        },
      ],
    });
    renderPage();
    const costs = await screen.findByRole('table', { name: 'Episode costs' });
    const chip = within(costs).getAllByRole('button', { name: 'Incomplete' })[0];
    expect(chip.getAttribute('aria-expanded')).toBe('false');

    fireEvent.click(chip);

    expect((await screen.findAllByRole('table', { name: 'Contributing calls' })).length)
      .toBeGreaterThan(0);
    expect(mockGetSpendAttempts).toHaveBeenCalledWith({ slug: 'a-show', episodeId: 'ep1' });
    expect(screen.getAllByText('Unknown').length).toBeGreaterThan(0);
    expect(screen.getAllByText('Abstained').length).toBeGreaterThan(0);
    expect(screen.getAllByText(/1 of 2 calls have no recorded price/).length).toBeGreaterThan(0);
    const scroller = screen.getAllByRole('region', { name: 'Contributing calls; scroll for more columns' })[0];
    expect(scroller.tabIndex).toBe(0);
    const panel = within(screen.getAllByRole('table', { name: 'Contributing calls' })[0]);
    expect(panel.getByRole('columnheader', { name: 'Cache hit' })).toBeTruthy();
    const hit = panel.getByText('50%');
    expect(hit.getAttribute('title')).toBe('450 read, 0 write of 900 input');
    const blank = panel.getAllByRole('row')[2].querySelector('td:nth-child(6)') as HTMLElement;
    expect(blank.textContent).toBe('-');
    expect(blank.getAttribute('title')).toBeNull();
    expect(screen.getAllByText('-').length).toBeGreaterThan(0);
  });
});

describe('StatsPage audio matching section', () => {
  const STATS = { patternsWithAudio: 12, patternsTotal: 40, audioMatches: 130, foundByAudioOnly: 91, notThisAd: 47 };

  beforeEach(() => {
    mockGetAudioMatchingStats.mockReset();
    mockGetAudioMatchingStats.mockResolvedValue(STATS);
  });

  async function section() {
    return within(await waitFor(() => {
      const el = document.getElementById('stats-audio-matching');
      expect(el).not.toBeNull();
      return el!;
    }));
  }

  it('shows the four tiles with their values and the of-total hint', async () => {
    renderPage();
    const s = await section();
    expect(s.getByRole('heading', { level: 2, name: 'Audio matching' })).toBeTruthy();
    expect(s.getByText(/Uses the date range and podcast filter above\./)).toBeTruthy();
    const tile = (label: string) => s.getByText(label).parentElement!;
    expect((await s.findByText('Patterns with audio')).parentElement?.textContent).toContain('12');
    expect(tile('Patterns with audio').textContent).toContain('of 40');
    expect(tile('Audio matches').textContent).toContain('130');
    expect(tile('Found by audio only').textContent).toContain('91');
    expect(tile('Not this ad').textContent).toContain('47');
  });

  it('says the history is still being filled in only while the backfill runs', async () => {
    mockGetAudioMatchingStats.mockResolvedValue({ ...STATS, historyBackfillPending: true });
    renderPage();
    const s = await section();
    expect(await s.findByText('Match history is still being filled in.')).toBeTruthy();
  });

  it('shows no backfill line once the history is complete', async () => {
    mockGetAudioMatchingStats.mockResolvedValue({ ...STATS, historyBackfillPending: false });
    renderPage();
    const s = await section();
    expect(await s.findByText('Patterns with audio')).toBeTruthy();
    expect(s.queryByText('Match history is still being filled in.')).toBeNull();
  });

  it('keeps the tiles when every count is zero', async () => {
    mockGetAudioMatchingStats.mockResolvedValue({ patternsWithAudio: 0, patternsTotal: 0, audioMatches: 0, foundByAudioOnly: 0, notThisAd: 0 });
    renderPage();
    const s = await section();
    expect(await s.findByText('Patterns with audio')).toBeTruthy();
    expect(s.getByText('of 0')).toBeTruthy();
    expect(s.getByText('Audio matches')).toBeTruthy();
    expect(s.getByText('Found by audio only')).toBeTruthy();
    expect(s.getByText('Not this ad')).toBeTruthy();
  });

  it('shows a loading status while the counts load', async () => {
    mockGetAudioMatchingStats.mockReturnValue(new Promise(() => {}));
    renderPage();
    const s = await section();
    expect(s.getByRole('status', { name: 'Loading audio matching stats' })).toBeTruthy();
    expect(s.queryByText('Audio matches')).toBeNull();
  });

  it('shows an error with a retry instead of zeros', async () => {
    mockGetAudioMatchingStats.mockRejectedValueOnce(new Error('boom'));
    renderPage();
    const s = await section();
    expect(await s.findByText('Could not load audio matching stats: boom.')).toBeTruthy();
    expect(s.queryByText('Audio matches')).toBeNull();
    mockGetAudioMatchingStats.mockResolvedValue(STATS);
    await userEvent.click(s.getByRole('button', { name: 'Retry audio matching stats' }));
    expect(await s.findByText('130')).toBeTruthy();
  });

  it('follows the spend date range and podcast filter', async () => {
    renderPage(['/stats?from=2026-01-01&to=2026-01-31&podcast=example-podcast']);
    await section();
    await waitFor(() => expect(mockGetAudioMatchingStats).toHaveBeenCalledWith({
      from: '2026-01-01', to: '2026-01-31', podcastSlug: 'example-podcast',
    }));
  });

  it('adds Audio matching to the section links', async () => {
    renderPage();
    const link = await screen.findByRole('link', { name: 'Audio matching' });
    expect(link.getAttribute('href')).toBe('#stats-audio-matching');
  });
});

describe('StatsPage AdSieve section', () => {
  beforeEach(() => {
    mockGetAdSieveStats.mockReset();
    mockGetAdSieveStats.mockResolvedValue(ADSIEVE_STATS);
    mockGetNetworkStats.mockReset();
    mockGetNetworkStats.mockResolvedValue({ status: 'sync_off', fetchedAt: null, stats: null });
  });

  async function section() {
    return within(await waitFor(() => {
      const el = document.getElementById('stats-adsieve');
      expect(el).not.toBeNull();
      return el!;
    }));
  }

  it('leads with what AdSieve did and shows every contributing group', async () => {
    renderPage();
    const s = await section();
    const heading = s.getByRole('heading', { level: 2, name: 'AdSieve' });
    expect(heading).toBeTruthy();
    expect(s.getByText('Beta').closest('div')).toBe(heading.parentElement);
    const heads = (await s.findAllByRole('heading', { level: 3 })).map((h) => h.textContent);
    expect(heads).toEqual([
      'What AdSieve did for you', 'Patterns from AdSieve', 'Top sponsors matched',
      'Patterns synced by category', 'Votes you sent', 'Patterns you contributed',
      'Patterns you changed', 'Network',
    ]);
    const tile = (label: string | RegExp) => s.getByText(label).parentElement!.textContent;
    const metricVal = (label: string | RegExp) => s.getByText(label).nextElementSibling!.textContent;
    expect(metricVal('Ads cut by AdSieve patterns')).toBe('12');
    expect(metricVal('Time saved')).toBe('25m 1s');
    expect(metricVal('Share of pattern matches')).toBe('30%');
    expect(tile('Share of pattern matches')).toContain('12 of 40 ads cut by a pattern');
    expect(metricVal('Patterns synced')).toBe('120');
    expect(metricVal(/^Matched since /)).toBe('45');
    expect(metricVal('Never matched')).toBe('60');
    expect(metricVal('Upvotes sent')).toBe('9');
    expect(metricVal('Counted as an upvote')).toBe('2');
    expect(metricVal('Removed by the server since')).toBe('1');
    expect(s.getByRole('list', { name: 'Top sponsors matched by AdSieve patterns' }).textContent).toContain('Acme7 ads');
    expect(s.getByRole('list', { name: 'Patterns synced by category' }).textContent).toContain('Sponsor90 patterns');
    expect(s.getByRole('list', { name: 'Downvote reasons' }).textContent).toContain('Not an ad2 votes');
    expect(s.getByText(/Ads are counted from/)).toBeTruthy();
    expect(s.getByText(/Matches are counted from .*, like the ads above. Never matched means no match on record at any date/)).toBeTruthy();
  });

  it('hides votes and contributions when only receiving and says contributing is off', async () => {
    mockGetAdSieveStats.mockResolvedValue({ ...ADSIEVE_STATS, consent: 'receive', contributing: false });
    renderPage();
    const s = await section();
    expect(await s.findByText(/Contributing is off/)).toBeTruthy();
    expect(s.queryByText('Upvotes sent')).toBeNull();
    expect(s.queryByText('Published')).toBeNull();
    expect(s.getByText('Patterns synced')).toBeTruthy();
  });

  it.each([[null, 'You have not chosen whether to use AdSieve yet'], ['neither', 'AdSieve is off on this instance']])(
    'explains the %s state with a link to Settings', async (consent, sentence) => {
      mockGetAdSieveStats.mockResolvedValue({ ...ADSIEVE_STATS, consent, enabled: false, contributing: false });
      renderPage();
      const s = await section();
      expect(await s.findByText(new RegExp(sentence))).toBeTruthy();
      expect(s.getByRole('link', { name: 'Open AdSieve settings' }).getAttribute('href')).toBe('/settings#adsieve');
      expect(s.queryByText('Ads cut by AdSieve patterns')).toBeNull();
    });

  it('shows empty states and a dash for the share when nothing was cut', async () => {
    mockGetAdSieveStats.mockResolvedValue({
      ...ADSIEVE_STATS, adsCut: 0, secondsSaved: 0, patternMatchedAds: 0, topSponsors: [], patternsByCategory: [], downvoteReasons: [],
    });
    renderPage();
    const s = await section();
    expect(await s.findByText('No AdSieve pattern has cut an ad yet.')).toBeTruthy();
    expect(s.getByText('Share of pattern matches').parentElement!.textContent).toContain('-');
  });

  it('shows a loading status and then an error with a retry instead of zeros', async () => {
    mockGetAdSieveStats.mockReturnValue(new Promise(() => {}));
    const { unmount } = renderPage();
    expect((await section()).getByRole('status', { name: 'Loading AdSieve stats' })).toBeTruthy();
    unmount();
    mockGetAdSieveStats.mockReset();
    mockGetAdSieveStats.mockRejectedValueOnce(new Error('boom'));
    renderPage();
    const s = await section();
    expect(await s.findByText('Could not load AdSieve stats: boom.')).toBeTruthy();
    expect(s.queryByText('Ads cut by AdSieve patterns')).toBeNull();
    mockGetAdSieveStats.mockResolvedValue(ADSIEVE_STATS);
    await userEvent.click(s.getByRole('button', { name: 'Retry AdSieve stats' }));
    expect(await s.findByText('Ads cut by AdSieve patterns')).toBeTruthy();
    expect(s.getByText('Ads cut by AdSieve patterns').nextElementSibling!.textContent).toBe('12');
  });

  describe('Network group', () => {
    const NETWORK = {
      status: 'ok', fetchedAt: '2026-12-05T10:30:00Z',
      stats: {
        patterns: 12345, byTier: { all: 9000, network: 3000, ad_platform: 345 }, byCategory: { sponsor: 10000, intro: 2000, mystery: 345 },
        sponsors: 812, shows: 640, activeUsers: 120,
        addedPerDay: [
          { date: '2026-11-29', patterns: 4 }, { date: '2026-11-30', patterns: 0 }, { date: '2026-12-01', patterns: 7 },
          { date: '2026-12-02', patterns: 1 }, { date: '2026-12-03', patterns: 3 }, { date: '2026-12-04', patterns: 2 },
          { date: '2026-12-05', patterns: 5 },
        ],
        latestChange: { seq: 99, at: '2026-12-05T09:15:00Z' }, serverVersion: '0.7.0', contractVersion: '0.19.0',
      },
    };
    const group = async () => {
      const s = await section();
      const heading = await s.findByRole('heading', { level: 3, name: 'Network' });
      return within(heading.parentElement!.parentElement!);
    };

    it('shows the whole-network totals, the 7 day sum, tiers, categories and the caption', async () => {
      mockGetNetworkStats.mockResolvedValue(NETWORK);
      renderPage();
      const g = await group();
      const tile = (label: string) => g.getByText(label).parentElement!.textContent;
      expect(await g.findByText('Patterns')).toBeTruthy();
      expect(tile('Patterns')).toContain('12,345');
      expect(tile('Sponsors')).toContain('812');
      expect(tile('Shows')).toContain('640');
      expect(tile('Active users')).toContain('120');
      expect(tile('Added in the last 7 days')).toContain('22');
      expect(g.getByText(/Totals for the whole AdSieve network, not this instance\./)).toBeTruthy();
      expect(g.getByText(/As of /)).toBeTruthy();
      expect(g.getByText('Latest change').parentElement!.textContent).not.toContain('-');
      expect(g.getByRole('list', { name: 'AdSieve network patterns by tier' }).textContent).toContain('All9,000 patterns');
      expect(g.getByRole('list', { name: 'AdSieve network patterns by category' }).textContent).toContain('Sponsor10,000 patterns');
      expect(g.getByRole('list', { name: 'AdSieve network patterns by category' }).textContent).toContain('mystery345 patterns');
      expect(g.getByTestId('bar-chart')).toBeTruthy();
      expect(g.getByRole('list', { name: 'Patterns added per day on the AdSieve network' }).querySelectorAll('li')).toHaveLength(7);
    });

    it('labels the sync-feed tiers and sums the days as sent', async () => {
      mockGetNetworkStats.mockResolvedValue(NETWORK);
      renderPage();
      const g = await group();
      expect(await g.findByText('Added in the last 7 days')).toBeTruthy();
      expect(g.getByText('Added in the last 7 days').parentElement!.textContent).toContain('22');
      expect(g.getByRole('list', { name: 'AdSieve network patterns by tier' }).textContent).toContain('Ad platform345 patterns');
    });

    it.each([
      ['sync_off', /AdSieve sync is off, so the network totals are not available/],
      ['not_fetched', /network totals have not been fetched yet\. They arrive with the next sync/],
    ])('shows one line for %s instead of tiles and keeps the rest of the card', async (status, text) => {
      mockGetNetworkStats.mockResolvedValue({ status, fetchedAt: null, stats: null });
      renderPage();
      const g = await group();
      expect(await g.findByText(text)).toBeTruthy();
      expect(g.queryByText('Active users')).toBeNull();
      expect(g.queryByRole('alert')).toBeNull();
      expect((await section()).getByText('Ads cut by AdSieve patterns')).toBeTruthy();
    });

    it('shows a failed request as an error for the group only, with a retry', async () => {
      mockGetNetworkStats.mockRejectedValueOnce(new Error('boom'));
      renderPage();
      const s = await section();
      expect(await s.findByText('Could not load the network totals: boom.')).toBeTruthy();
      expect(s.getByText('Ads cut by AdSieve patterns').nextElementSibling!.textContent).toBe('12');
      mockGetNetworkStats.mockResolvedValue(NETWORK);
      await userEvent.click(s.getByRole('button', { name: 'Retry network totals' }));
      expect(await s.findByText('812')).toBeTruthy();
    });
  });

  it('adds AdSieve to the section links', async () => {
    renderPage();
    expect((await screen.findByRole('link', { name: 'AdSieve' })).getAttribute('href')).toBe('#stats-adsieve');
  });

  it('adds SponsorBlock to the section links and renders its counters', async () => {
    renderPage();
    expect((await screen.findByRole('link', { name: 'SponsorBlock' })).getAttribute('href')).toBe('#stats-sponsorblock');
    expect(await screen.findByText('Segments cut')).toBeTruthy();
    expect(mockGetSponsorBlockStats).toHaveBeenCalled();
  });
});

describe('StatsPage week start', () => {
  const WEEK = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']
    .map((day, dayIndex) => ({ day, dayIndex, count: dayIndex, avgAds: 0 }));
  const order = () => screen.getAllByTestId('bar-chart')
    .map((el) => el.getAttribute('data-days')).find((d) => d !== null && d.includes('Monday'));

  beforeEach(() => {
    mockGetDashboardStats.mockReset();
    mockGetDashboardStats.mockResolvedValue(DASHBOARD);
    mockGetStatsByDay.mockReset();
    mockGetStatsByDay.mockResolvedValue({ days: WEEK });
    setDisplayPrefs({ weekStart: 'sunday' });
  });
  afterEach(() => setDisplayPrefs({ weekStart: 'auto' }));

  it('keeps Sunday first for the Sunday week start', async () => {
    renderPage();
    await waitFor(() => expect(order()).toBeDefined());
    expect(order()).toBe('Sunday,Monday,Tuesday,Wednesday,Thursday,Friday,Saturday');
  });

  it('rotates the chart to start on Monday, Saturday or Friday and reacts to a change without a reload', async () => {
    setDisplayPrefs({ weekStart: 'monday' });
    renderPage();
    await waitFor(() => expect(order()).toBe('Monday,Tuesday,Wednesday,Thursday,Friday,Saturday,Sunday'));
    act(() => setDisplayPrefs({ weekStart: 'saturday' }));
    await waitFor(() => expect(order()).toBe('Saturday,Sunday,Monday,Tuesday,Wednesday,Thursday,Friday'));
    act(() => setDisplayPrefs({ weekStart: 'friday' }));
    await waitFor(() => expect(order()).toBe('Friday,Saturday,Sunday,Monday,Tuesday,Wednesday,Thursday'));
  });
});
