import type { QueryClient } from '@tanstack/react-query';
import { apiRequest, buildQueryString } from './client';
import type { SegmentCategory } from '../utils/segmentCategory';
import { apiUrl } from '../urlPrefix';
import { mediaUrl } from '../utils/mediaUrl';

// PatternSource mirrors the backend source values in src/utils/community_tags.py.
const PATTERN_SOURCE_COMMUNITY = 'community';
export const PATTERN_SOURCE_SPONSORBLOCK = 'sponsorblock';
export type PatternSource = 'local' | typeof PATTERN_SOURCE_COMMUNITY | 'imported' | typeof PATTERN_SOURCE_SPONSORBLOCK;

// Mirrors the scope discriminator on ad_patterns rows; PatternsPage filters and backend get_ad_patterns accept
// the same values. 'network' is omitted from PatternCorrection.scope because user-driven creation only offers
// podcast vs global; network patterns are made server-side.
export type PatternScope = 'podcast' | 'network' | 'platform' | 'global';

// Mirrors pattern_service.compute_pattern_trust's return values. Computed
// server-side, not stored; local (non-community) patterns are never 'stale'.
export type PatternTrust = 'active' | 'unproven' | 'stale';

// Older demo snapshots may omit the audio summary.
export type PatternAudioState = 'active' | 'off' | 'none';

export interface PatternAudioSummary {
  state: PatternAudioState;
  available: boolean;
  matchCount: number;
  meanSimilarity: number | null;
}

export const isAdSievePattern = (p: { source?: string }): boolean => p.source === PATTERN_SOURCE_COMMUNITY;

// Learned from SponsorBlock data: an own pattern that must never be offered to AdSieve.
export const isSponsorBlockPattern = (p: { source?: string }): boolean => p.source === PATTERN_SOURCE_SPONSORBLOCK;

// An AdSieve pattern the operator changed after it synced.
export const isEditedAdSieve = (p: { source?: string; adsieveEditState?: string }): boolean =>
  isAdSievePattern(p) && p.adsieveEditState === 'edited';

type CommunityVote = 'up' | 'down';
export const COMMUNITY_VOTE_REASONS = [
  'false_positive', 'wrong_sponsor', 'not_an_ad', 'contaminated_text', 'other',
] as const;
export type CommunityVoteReason = typeof COMMUNITY_VOTE_REASONS[number];

export interface AdPattern {
  id: number;
  scope: PatternScope;
  network_id: string | null;
  podcast_id: string | null;
  podcast_name?: string | null;
  podcast_slug?: string | null;
  dai_platform: string | null;
  text_template: string | null;
  intro_variants: string;
  outro_variants: string;
  sponsor: string | null;
  confirmation_count: number;
  false_positive_count: number;
  last_matched_at: string | null;
  created_at: string;
  created_from_episode_id: string | null;
  is_active: boolean;
  // True while a newly learned pattern waits for its automatic cleanup review; it takes no part in matching.
  cleanup_queued?: boolean;
  can_split: boolean;
  disabled_at: string | null;
  disabled_reason: string | null;
  created_by?: string | null;
  source?: PatternSource;
  community_id?: string | null;
  version?: number;
  submitted_app_version?: string | null;
  protected_from_sync?: number;
  // The operator's own vote on an AdSieve pattern, and why a downvote was cast.
  community_vote?: CommunityVote | null;
  community_vote_reason?: CommunityVoteReason | null;
  // Why AdSieve dropped a pattern that stayed here because it is protected or edited.
  community_removal_reason?: string | null;
  // When this instance shared the pattern, and the id of the variant sent for an edited AdSieve pattern.
  community_submitted_at?: string | null;
  community_submit_result?: CommunitySubmitResult | null;
  community_variant_id?: string | null;
  adsieveEditState?: 'own' | 'not_synced' | 'unedited' | 'edited';
  // What kind of content this pattern matches (issue #565); a NULL/legacy
  // row normalizes to 'sponsor' server-side, so this is always present.
  category?: SegmentCategory;
  // Computed staleness-based trust tier; always present in list responses.
  trust?: PatternTrust;
  audio?: PatternAudioSummary;
}

export interface PatternCorrection {
  type: 'confirm' | 'reject' | 'adjust' | 'create' | 'split' | 'recategorize';
  original_ad?: {
    start: number;
    end: number;
    pattern_id?: number;
    confidence?: number;
    reason?: string;
    sponsor?: string;
  };
  adjusted_start?: number;
  adjusted_end?: number;
  notes?: string;
  // 'create' type fields
  start?: number;
  end?: number;
  sponsor?: string;
  text_template?: string;
  scope?: 'podcast' | 'global';
  reason?: string;
  category?: string | null;
  // 'split' type fields: divider times inside original_ad, plus optional
  // per-piece sponsor overrides in piece order.
  split_points?: number[];
  pieces?: Array<{ sponsor?: string }>;
}

interface SplitCandidate {
  time: number;
  phrase: string;
}

export interface SplitPiece {
  start: number;
  end: number;
  text: string;
  sponsor: string | null;
}

interface SplitCandidatesResponse {
  episodeId: string;
  start: number;
  end: number;
  candidates: SplitCandidate[];
  pieces: SplitPiece[];
}

interface SplitCorrectionResult {
  message: string;
  markerCount: number;
  patternIds: number[];
}

// Pattern Stats

interface PatternStats {
  total: number;
  active: number;
  inactive: number;
  by_scope: {
    global: number;
    network: number;
    platform: number;
    podcast: number;
  };
  no_sponsor: number;
  never_matched: number;
  stale_count: number;
  high_false_positive_count: number;
  stale_patterns: Array<{
    id: number;
    sponsor: string | null;
    last_matched_at: string;
    confirmation_count: number;
  }>;
  no_sponsor_patterns: Array<{
    id: number;
    scope: PatternScope;
    podcast_name: string | null;
    created_at: string;
    text_preview: string;
  }>;
  high_false_positive_patterns: Array<{
    id: number;
    sponsor: string | null;
    confirmation_count: number;
    false_positive_count: number;
  }>;
}

export async function getPatternStats(): Promise<PatternStats> {
  return apiRequest<PatternStats>('/patterns/stats');
}

// Pattern API

export async function getPatterns(params?: {
  scope?: PatternScope;
  podcast_id?: string;
  network_id?: string;
  active?: boolean;
  source?: PatternSource;
}): Promise<AdPattern[]> {
  const qs = buildQueryString({
    scope: params?.scope,
    podcast_id: params?.podcast_id,
    network_id: params?.network_id,
    active: params?.active,
    source: params?.source,
  });

  const response = await apiRequest<{ patterns: AdPattern[] }>(`/patterns${qs}`);
  return response.patterns;
}

export async function getPattern(id: number): Promise<AdPattern> {
  return apiRequest<AdPattern>(`/patterns/${id}`);
}

export async function updatePattern(
  id: number,
  updates: {
    text_template?: string;
    sponsor?: string;
    intro_variants?: string[];
    outro_variants?: string[];
    is_active?: boolean;
    disabled_reason?: string;
    scope?: PatternScope;
    // Ad platform id for scope 'platform'; must exist in the platform list.
    daiPlatform?: string;
    // null clears the category (uncategorized resolves as Sponsor).
    category?: SegmentCategory | null;
  }
): Promise<void> {
  await apiRequest(`/patterns/${id}`, {
    method: 'PUT',
    body: updates,
  });
}

export async function deletePattern(id: number): Promise<void> {
  await apiRequest(`/patterns/${id}`, {
    method: 'DELETE',
  });
}

// Correction API

// Response of POST .../corrections. `recut_pending` and `marker` are only
// present on backends that report the marker's state after the write.
// Sent by a reject on an AdSieve match when the operator may downvote it; nothing has been sent yet.
export interface AdSieveVoteOffer {
  patternId: number;
  communityId: string;
  sponsor: string | null;
}

export interface SponsorBlockVoteOffer {
  uuid: string;
  category: string | null;
}

export interface CorrectionResult {
  sponsorblockVoteOffer?: SponsorBlockVoteOffer;
  adsieveVoteOffer?: AdSieveVoteOffer;
  message?: string;
  pattern_id?: number | null;
  recut_pending?: boolean;
  marker?: {
    start: number;
    end: number;
    approved: boolean;
    was_cut: boolean;
    hold_reason: string | null;
  };
}

export async function submitCorrection(
  slug: string,
  episodeId: string,
  correction: PatternCorrection
): Promise<CorrectionResult> {
  const result = await apiRequest<CorrectionResult | null | undefined>(
    `/episodes/${slug}/${episodeId}/corrections`, {
      method: 'POST',
      body: correction,
    });
  return result ?? {};
}

export async function deleteEpisodeCorrection(
  slug: string,
  episodeId: string,
  correctionId: number,
): Promise<void> {
  await apiRequest(`/episodes/${slug}/${episodeId}/corrections/${correctionId}`, {
    method: 'DELETE',
  });
}

interface UnresolvedCorrectionCandidate {
  slug: string;
  podcast_title: string | null;
  episode_title: string | null;
  episode_available: boolean;
  source: 'current' | 'history';
  history_run_count: number | null;
  history_latest_processed_at: string | null;
}

export interface UnresolvedCorrection {
  id: number;
  episode_id: string;
  podcast_title: string | null;
  episode_title: string | null;
  correction_type: string;
  created_at: string;
  original_bounds: { start: number; end: number } | null;
  corrected_bounds: { start: number; end: number } | null;
  candidates: UnresolvedCorrectionCandidate[];
}

interface UnresolvedCorrectionsResponse {
  count: number;
  corrections: UnresolvedCorrection[];
}

export async function getUnresolvedCorrections(): Promise<UnresolvedCorrectionsResponse> {
  return apiRequest<UnresolvedCorrectionsResponse>('/patterns/corrections/unresolved');
}

export async function assignUnresolvedCorrection(id: number, slug: string): Promise<void> {
  await apiRequest(`/patterns/corrections/${id}/assign`, {
    method: 'POST',
    body: { slug, confirm: true },
  });
}

export async function deleteUnresolvedCorrection(id: number): Promise<void> {
  await apiRequest(`/patterns/corrections/${id}`, { method: 'DELETE' });
}

export async function bulkUpdateUnresolvedCorrections(
  action: 'assign' | 'delete', correctionIds: number[], slug?: string,
): Promise<void> {
  await apiRequest('/patterns/corrections/unresolved/bulk', {
    method: 'POST', body: { action, correctionIds, slug, confirm: true },
  });
}

export async function getSplitCandidates(
  slug: string,
  episodeId: string,
  start: number,
  end: number,
): Promise<SplitCandidatesResponse> {
  return apiRequest<SplitCandidatesResponse>(
    `/feeds/${slug}/episodes/${episodeId}/split-candidates`
    + `?start=${start}&end=${end}`,
  );
}

export async function submitSplit(
  slug: string,
  episodeId: string,
  originalAd: { start: number; end: number },
  splitPoints: number[],
  pieces: Array<{ sponsor?: string }>,
): Promise<SplitCorrectionResult> {
  return apiRequest<SplitCorrectionResult>(
    `/episodes/${slug}/${episodeId}/corrections`,
    {
      method: 'POST',
      body: {
        type: 'split',
        original_ad: originalAd,
        split_points: splitPoints,
        pieces,
      } satisfies PatternCorrection,
    },
  );
}

// Bulk + community-pattern API

interface MergeSuggestionMember {
  id: number;
  text_template: string;
  confirmation_count: number;
  false_positive_count: number;
  category?: SegmentCategory;
  source?: PatternSource;
}

export interface MergeSuggestion {
  sponsor_id: number | null;
  sponsor: string | null;
  suggested_keep_id: number;
  pattern_ids: number[];
  count: number;
  members: MergeSuggestionMember[];
  result_intro_variant_count: number;
  result_outro_variant_count: number;
}

export async function getMergeSuggestions(): Promise<MergeSuggestion[]> {
  const res = await apiRequest<{ suggestions: MergeSuggestion[] }>('/patterns/merge-suggestions');
  return res.suggestions;
}

interface MergePatternsResult {
  message: string;
  kept_pattern_id: number;
  merged_count: number;
  total_confirmations: number;
  total_false_positives: number;
  intro_variant_count: number;
  outro_variant_count: number;
  warning?: string;
}

export async function mergePatterns(args: {
  keep_id: number;
  merge_ids: number[];
}): Promise<MergePatternsResult> {
  return apiRequest<MergePatternsResult>('/patterns/merge', {
    method: 'POST',
    body: args,
  });
}

// What AdSieve answered to the last submission; confirmed_existing is a match counted as an upvote instead.
type CommunitySubmitResult = 'created' | 'variant' | 'duplicate' | 'confirmed_existing' | 'rejected';

export interface PatternOverride {
  sponsor?: string;
  sponsor_aliases?: string[];
}

export type PatternOverrides = Record<number, PatternOverride>;

interface BundlePreviewRejection {
  id: number;
  sponsor: string | null;
  reasons: string[];
  // Only 'invalid' can be fixed by editing the sponsor.
  code: 'not_found' | 'adsieve_state' | 'local_feed' | 'tier' | 'variant' | 'invalid';
}

interface BundlePreviewWarning {
  id: number;
  sponsor: string | null;
  warnings: ReadinessWarning[];
}

// `suggestion` is the sponsor spelling AdSieve lists, on a new_sponsor or sponsor_spelling warning.
export interface ReadinessWarning {
  code: string;
  message: string;
  suggestion?: string;
}

export type ShareTier = 'all' | 'network' | 'ad_platform' | 'show';

export const TIER_LABEL: Record<ShareTier, string> = {
  all: 'All', network: 'Network', ad_platform: 'Ad platform', show: 'Show',
};

// Tiers a ready pattern may be shared at, widest last, and the narrowest that fits it.
interface BundlePreviewTier {
  id: number;
  allowed: ShareTier[];
  narrowest: ShareTier;
  // The AdSieve pattern an edited AdSieve pattern is a variant of.
  variantOf?: string;
}

// The exact request body for one ready pattern; nothing else is sent.
export interface SubmissionBody {
  text_template: string;
  intro_variants?: string[];
  outro_variants?: string[];
  avg_duration?: number | null;
  category?: string;
  sponsor?: string;
  sponsor_aliases?: string[];
  source_language: string;
  tier: ShareTier;
  network_id?: string;
  ad_platform_id?: string;
  show_guid?: string;
  variant_of?: string;
  submitted_app_version?: string;
}

interface BundlePreviewSubmission {
  id: number;
  tier: ShareTier;
  body: SubmissionBody;
  // What the body carries with no override applied.
  base: { sponsor: string; aliases: string[] };
}

type DedupeBand = 'new' | 'variant' | 'duplicate';

export interface BundlePreviewDedupe {
  id: number;
  band: DedupeBand;
  communityId: string | null;
  similarity: number | null;
  // The local AdSieve row a variant or duplicate matched; absent for new or older queued data.
  matchPatternId?: number;
  matchSponsor?: string | null;
  matchExcerpt?: string;
}

export interface BundlePreview {
  ready: number[];
  warnings: BundlePreviewWarning[];
  tiers: BundlePreviewTier[];
  // Only with the consent Receive and contribute.
  submissions: BundlePreviewSubmission[];
  dedupe: BundlePreviewDedupe[];
  rejected: BundlePreviewRejection[];
  omitted_count: number;
  omitted_reasons: { disabled: number; unused: number; submitted: number; queued?: number };
  ready_count: number;
  warning_count: number;
  rejected_count: number;
  pattern_count: number;
}

export async function previewExportBundle(
  ids: number[],
  overrides?: PatternOverrides,
  tiers?: Record<number, ShareTier>,
): Promise<BundlePreview> {
  return apiRequest<BundlePreview>('/patterns/preview-export', {
    method: 'POST',
    body: { ids, ...(overrides ? { overrides } : {}), ...(tiers ? { tiers } : {}) },
  });
}

export async function protectPattern(id: number): Promise<void> {
  await apiRequest(`/patterns/${id}/protect`, { method: 'POST' });
}

export async function voteOnPattern(
  id: number, vote: CommunityVote | 'undo', reason?: CommunityVoteReason,
): Promise<AdPattern> {
  return apiRequest<AdPattern>(`/patterns/${id}/vote`, { method: 'POST', body: reason ? { vote, reason } : { vote } });
}

export async function unprotectPattern(id: number): Promise<void> {
  await apiRequest(`/patterns/${id}/protect`, { method: 'DELETE' });
}

interface SplitPatternResult extends FingerprintOutcome {
  success: boolean;
  original_pattern_id: number;
  new_pattern_ids: number[];
  message: string;
}

export async function splitPattern(id: number): Promise<SplitPatternResult> {
  return apiRequest<SplitPatternResult>(`/patterns/${id}/split`, { method: 'POST' });
}

// Pattern audio fingerprint

export interface AudioSpan {
  podcastSlug: string;
  episodeId: string;
  start: number;
  end: number;
}

export interface AudioDetail {
  state: PatternAudioState;
  available: boolean;
  length?: number | null;
  createdAt?: string | null;
  builtFrom?: (AudioSpan & { available: boolean }) | null;
  source?: AudioSpan | null;
  editSource?: AudioSpan | null;
  counts: { matches: number; rejected: number; outOfScope: number };
  meanSimilarity?: number | null;
  lastMatchedAt?: string | null;
  // True while the one-time fill of match history from older episodes is still running.
  historyBackfillPending?: boolean;
  // False when the stored audio cannot match under the current settings.
  matchable?: boolean;
  // The span a fingerprint could be built from when the pattern has none; null when unknown.
  addSource?: (AudioSpan & { available: boolean }) | null;
  // True while the pattern waits for its automatic cleanup review; addSource can be null for that reason.
  waitingForReview?: boolean;
}

export interface AudioMatch {
  id: number;
  episodeId: string;
  podcastSlug: string;
  episodeTitle: string | null;
  start: number;
  end: number;
  similarity: number | null;
  coverage: number | null;
  storedLength: number | null;
  inScope: boolean;
  audioOnly: boolean | null;
  rejected: boolean;
  available: boolean;
  createdAt: string;
}

export interface AudioMatchesPage {
  matches: AudioMatch[];
  page: number;
  perPage: number;
  total: number;
}

export type FingerprintSkippedReason =
  | 'audio_removed'
  | 'fingerprint_exists'
  | 'span_covers_multiple_patterns'
  | 'span_not_found'
  | 'original_not_retained'
  | 'audio_turned_off'
  | 'segment_too_short'
  | 'fingerprint_failed'
  | 'not_distinctive';

export type AudioRebuildResult = {
  fingerprintStored: boolean;
  fingerprintSkippedReason?: FingerprintSkippedReason;
} & AudioDetail;

const FINGERPRINT_SKIP_TEXT: Record<FingerprintSkippedReason, string> = {
  audio_removed: 'Audio was deleted for this pattern, so it was not added back.',
  fingerprint_exists: 'This pattern already has an audio fingerprint.',
  span_covers_multiple_patterns: 'That selection covers more than one pattern, so no audio fingerprint was stored.',
  span_not_found: 'The pattern text could not be found in the source transcript, so no audio fingerprint was stored.',
  original_not_retained: "This episode's original audio is no longer kept.",
  audio_turned_off: "The pattern's audio was turned off because no retained episode has it.",
  segment_too_short: 'That selection is too short for an audio fingerprint.',
  fingerprint_failed: 'Could not make an audio fingerprint from that selection.',
  not_distinctive: 'That audio is not distinctive enough to match reliably.',
};

export function describeFingerprintSkip(reason: FingerprintSkippedReason): string {
  return FINGERPRINT_SKIP_TEXT[reason];
}

export type FingerprintOutcome = {
  fingerprintStored?: boolean;
  fingerprintSkippedReason?: FingerprintSkippedReason;
};

const PATTERN_AUDIO_NOT_UPDATED = "The pattern's audio was not updated";
const PATTERN_SKIP_TEXT: Partial<Record<FingerprintSkippedReason, string>> = {
  original_not_retained: `${PATTERN_AUDIO_NOT_UPDATED} because no retained episode has it.`,
  audio_turned_off: FINGERPRINT_SKIP_TEXT.audio_turned_off,
  span_not_found: FINGERPRINT_SKIP_TEXT.span_not_found,
};

/** Notice for a pattern-level action (Cleanup, split) whose audio could not be updated; null when nothing is wrong. */
export function describePatternAudioOutcome(outcome: FingerprintOutcome): string | null {
  if (outcome.fingerprintStored !== false) return null;
  return PATTERN_SKIP_TEXT[outcome.fingerprintSkippedReason ?? 'fingerprint_failed'] ?? `${PATTERN_AUDIO_NOT_UPDATED}.`;
}

export const patternAudioKey = (patternId: number) => ['pattern-audio', patternId] as const;

export function invalidatePatternAudio(queryClient: QueryClient, patternId: number) {
  queryClient.invalidateQueries({ queryKey: ['patterns'] });
  queryClient.invalidateQueries({ queryKey: patternAudioKey(patternId) });
  queryClient.invalidateQueries({ queryKey: ['pattern-audio-matches', patternId] });
}

export async function getPatternAudio(id: number): Promise<AudioDetail> {
  return apiRequest<AudioDetail>(`/patterns/${id}/audio`);
}

export async function setPatternAudioEnabled(id: number, enabled: boolean): Promise<AudioDetail> {
  return apiRequest<AudioDetail>(`/patterns/${id}/audio`, { method: 'PUT', body: { enabled } });
}

export async function deletePatternAudio(id: number): Promise<void> {
  await apiRequest(`/patterns/${id}/audio`, { method: 'DELETE' });
}

export async function rebuildPatternAudio(
  id: number,
  span: AudioSpan,
): Promise<AudioRebuildResult> {
  return apiRequest<AudioRebuildResult>(`/patterns/${id}/audio/rebuild`, { method: 'POST', body: span });
}

export async function getPatternAudioMatches(
  id: number,
  params: { page?: number; perPage?: number } = {},
): Promise<AudioMatchesPage> {
  const qs = buildQueryString({ page: params.page, perPage: params.perPage });
  return apiRequest<AudioMatchesPage>(`/patterns/${id}/audio/matches${qs}`);
}

// Direct URL for an <audio src>; null in the demo build, which has no audio.
export function patternAudioPreviewUrl(id: number, matchId?: number): string | null {
  const qs = buildQueryString({ matchId });
  return mediaUrl({ kind: 'audio', url: apiUrl(`/patterns/${id}/audio/preview${qs}`) });
}

export function describePreviewStatus(status: number, code: string | undefined, hasRetryAfter: boolean): string {
  if (status === 503 && hasRetryAfter) return 'Audio is being prepared. Try again.';
  if (status === 404 && code === 'original_not_retained') return describeFingerprintSkip('original_not_retained');
  if (status === 404 && code === 'no_audio') return 'This pattern has no audio fingerprint.';
  return 'Could not play this audio. Try again.';
}

// One request after a playback error: an <audio> element hides the status, so read it, then abort.
export async function explainPreviewFailure(url: string, signal: AbortSignal): Promise<string> {
  const inner = new AbortController();
  signal.addEventListener('abort', () => inner.abort(), { once: true });
  try {
    const res = await fetch(url, { signal: inner.signal });
    let code: string | undefined;
    if (!res.ok) {
      try { code = ((await res.json()) as { code?: string } | null)?.code; } catch { /* no JSON body */ }
    }
    return describePreviewStatus(res.status, code, res.headers.get('Retry-After') !== null);
  } catch {
    return describePreviewStatus(0, undefined, false);
  } finally {
    inner.abort();
  }
}
