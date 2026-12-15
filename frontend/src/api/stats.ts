import { apiRequest, buildQueryString } from './client';
import {
  AddressingStats, DashboardStats, DayStats, EpisodeCostResponse, EpisodeCostSortField,
  CleanupStats, EpisodeProcessingRun, LedgerFilterOptions, ModelUsageResponse, ModelUsageSortField,
  PodcastStats, ReviewerStats, SpendAttemptsResponse,
  SystemOneStats,
  LlmStats,
} from './types';

// The browser's IANA time zone; the backend buckets by day and reads from/to day filters in it.
function browserTimeZone(): string | undefined {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || undefined;
  } catch {
    return undefined;
  }
}

// `tz` rides along whenever a request carries day filters, so a day means the user's local day.
function withTz<T extends { from?: string; to?: string }>(params: T): T & { tz?: string } {
  return params.from || params.to ? { ...params, tz: browserTimeZone() } : params;
}

// Shared page/filter params for the ledger list endpoints below. Mirrors
// their backend contract: sortBy/sortDir/from/to/podcastSlug/provider/model
// are all sent camelCase, unlike /history's snake_case sort params.
interface LedgerListParams<SortField extends string> {
  page?: number;
  limit?: number;
  sortBy?: SortField;
  sortDir?: 'asc' | 'desc';
  from?: string;
  to?: string;
  podcastSlug?: string;
  provider?: string;
  model?: string;
}

export type ModelUsageQueryParams = LedgerListParams<ModelUsageSortField>;
export type EpisodeCostQueryParams = LedgerListParams<EpisodeCostSortField>;

export async function getDashboardStats(
  podcastSlug?: string
): Promise<DashboardStats> {
  const qs = buildQueryString({ podcast_slug: podcastSlug });
  return apiRequest<DashboardStats>(`/stats/dashboard${qs}`);
}

export async function getStatsByDay(
  podcastSlug?: string
): Promise<{ days: DayStats[] }> {
  const qs = buildQueryString({ podcast_slug: podcastSlug, tz: browserTimeZone() });
  return apiRequest<{ days: DayStats[] }>(`/stats/by-day${qs}`);
}

export async function getStatsByPodcast(): Promise<{ podcasts: PodcastStats[] }> {
  return apiRequest<{ podcasts: PodcastStats[] }>('/stats/by-podcast');
}

export async function getReviewerStats(
  podcastSlug?: string,
  episodeId?: string,
): Promise<ReviewerStats> {
  const qs = buildQueryString({ podcast_slug: podcastSlug, episode_id: episodeId });
  return apiRequest<ReviewerStats>(`/stats/reviewer${qs}`);
}

export async function getAddressingStats(
  podcastSlug?: string,
): Promise<AddressingStats> {
  const qs = buildQueryString({ podcast_slug: podcastSlug });
  return apiRequest<AddressingStats>(`/stats/addressing${qs}`);
}

export async function getModelUsageStats(
  params: ModelUsageQueryParams = {}
): Promise<ModelUsageResponse> {
  const qs = buildQueryString({ ...withTz(params) });
  return apiRequest<ModelUsageResponse>(`/stats/model-usage${qs}`);
}

export async function getSystemOneStats(
  params: Pick<LedgerListParams<never>, 'from' | 'to' | 'podcastSlug' | 'provider' | 'model'> = {},
): Promise<SystemOneStats> {
  const qs = buildQueryString({ ...withTz(params) });
  return apiRequest<SystemOneStats>(`/stats/systemone${qs}`);
}

export async function getLlmStats(
  params: Pick<LedgerListParams<never>, 'from' | 'to' | 'podcastSlug' | 'provider' | 'model'> = {},
): Promise<LlmStats> {
  const qs = buildQueryString({ ...withTz(params) });
  return apiRequest<LlmStats>(`/stats/llm${qs}`);
}

export async function getCleanupStats(
  params: Pick<LedgerListParams<never>, 'from' | 'to' | 'podcastSlug' | 'provider' | 'model'> = {},
): Promise<CleanupStats> {
  const qs = buildQueryString({ ...withTz(params) });
  return apiRequest<CleanupStats>(`/stats/cleanup${qs}`);
}

export async function getEpisodeCostStats(
  params: EpisodeCostQueryParams = {}
): Promise<EpisodeCostResponse> {
  const qs = buildQueryString({ ...withTz(params) });
  return apiRequest<EpisodeCostResponse>(`/stats/episode-costs${qs}`);
}

// Per-run, per-phase breakdown for one episode-costs row when expanded.
export async function getEpisodeCostRuns(
  slug: string, episodeId: string
): Promise<{ runs: EpisodeProcessingRun[] }> {
  const qs = buildQueryString({ slug, episodeId });
  return apiRequest<{ runs: EpisodeProcessingRun[] }>(`/stats/episode-costs/runs${qs}`);
}

interface LedgerFilterScope {
  from?: string;
  to?: string;
  podcastSlug?: string;
}

// Complete provider/model options for the ledger filters: unpaginated, so a
// value that sits past the first list page stays selectable.
export async function getLedgerFilterOptions(
  scope: LedgerFilterScope = {}
): Promise<LedgerFilterOptions> {
  const qs = buildQueryString({ ...withTz(scope) });
  return apiRequest<LedgerFilterOptions>(`/stats/ledger-filter-options${qs}`);
}

// Scope: one run, or one episode across all its runs.
interface SpendAttemptsScope {
  runId?: string;
  slug?: string;
  episodeId?: string;
  provider?: string;
}

// The ledger rows a spend total was summed from, so an unknown cost points
// at the attempt carrying no price rather than at a bare total.
export async function getSpendAttempts(
  scope: SpendAttemptsScope,
): Promise<SpendAttemptsResponse> {
  const qs = buildQueryString({ ...scope });
  return apiRequest<SpendAttemptsResponse>(`/stats/spend/attempts${qs}`);
}

interface AudioMatchingStats {
  patternsWithAudio: number;
  patternsTotal: number;
  audioMatches: number;
  foundByAudioOnly: number;
  notThisAd: number;
  // True while the one-time fill of match history from older episodes is still running.
  historyBackfillPending?: boolean;
}

export async function getAudioMatchingStats(
  params: { from?: string; to?: string; podcastSlug?: string } = {},
): Promise<AudioMatchingStats> {
  const qs = buildQueryString({ ...withTz({ from: params.from, to: params.to }), podcastSlug: params.podcastSlug });
  return apiRequest<AudioMatchingStats>(`/stats/audio-matching${qs}`);
}

export interface AdSieveStats {
  consent: 'neither' | 'receive' | 'contribute' | null;
  enabled: boolean;
  contributing: boolean;
  adsCut: number;
  secondsSaved: number;
  // Ads cut that any pattern matched; the base of the AdSieve share.
  patternMatchedAds: number;
  topSponsors: { sponsor: string; ads: number }[];
  patternsHeld: number;
  patternsByCategory: { category: string | null; patterns: number }[];
  patternsMatched: number;
  patternsNeverMatched: number;
  upvotesSent: number;
  downvotesSent: number;
  downvoteReasons: { reason: string; votes: number }[];
  contributed: { created: number; variant: number; duplicate: number; rejected: number };
  protectedPatterns: number;
  editedPatterns: number;
  removedAfterKeeping: number;
  // When the cut log and the vote ledger started counting.
  since: string | null;
}

export interface SponsorBlockStats {
  votingEnabled: boolean;
  voteBlockReason: 'disabled' | 'no_user_id' | null;
  hasData: boolean;
  episodesWithMarks: number;
  segmentsUsed: number;
  secondsRemoved: number;
  segmentsByCategory: { category: string; segments: number; seconds: number }[];
  episodesWaiting: number;
  episodesWatching: number;
  episodesExhausted: number;
  submissions: { submitted: number; duplicate: number; failed: number };
  votes: { up: number; down: number; failed: number };
}

export async function getSponsorBlockStats(): Promise<SponsorBlockStats> {
  return apiRequest<SponsorBlockStats>('/stats/sponsorblock');
}

export async function getAdSieveStats(): Promise<AdSieveStats> {
  return apiRequest<AdSieveStats>('/stats/adsieve');
}

export interface DownloadStats {
  enabled: boolean;
  retentionDays: number;
  totals: { downloads: number; requests: number; uniqueClients: number; uniqueEpisodes: number };
  bySubscriber: {
    subscriberKeyId: string | null; label: string | null; feedSlug: string | null; feedTitle: string | null;
    revoked: boolean; downloads: number; requests: number; distinctIps: number; lastSeenAt: string;
  }[];
  byPodcast: { slug: string; title: string; downloads: number; requests: number; uniqueClients: number }[];
  byClient: { client: string; downloads: number; requests: number }[];
  byBlockedClient: { client: string; downloads: number; requests: number }[];
  byDay: { date: string; downloads: number }[];
}

export async function getDownloadStats(
  params: { from?: string; to?: string; podcastSlug?: string } = {},
): Promise<DownloadStats> {
  const qs = buildQueryString({ ...withTz({ from: params.from, to: params.to }), podcastSlug: params.podcastSlug });
  return apiRequest<DownloadStats>(`/stats/downloads${qs}`);
}
