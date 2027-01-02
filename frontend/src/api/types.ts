import type { DetectionStage } from '../utils/detectionStage';
import type { CorroborationSource } from '../utils/corroboration';
import type { SegmentCategory, SegmentAction, SegmentOverrideKey, SegmentOverrideAction } from '../utils/segmentCategory';
import type { FailoverOverview } from './failover';
import type { CulvertStatus } from './culvert';

// Per-feed episode status counts (#466). Keys use the API status aliases (DB 'processed' arrives as
// 'completed'); 'deferred' is the offline queue. Single source of truth for the status set: the key type and
// display-order array both derive from it.
export const EPISODE_STATUS_KEYS = [
  'discovered',
  'pending',
  'processing',
  'completed',
  'failed',
  'permanently_failed',
  'deferred',
  'streamed',
] as const;

export type EpisodeStatusKey = typeof EPISODE_STATUS_KEYS[number];

export type EpisodeStatusCounts = Record<EpisodeStatusKey, number>;

export type ProcessingMode = 'passthrough' | 'skip_detection' | 'keep_content' | 'standard' | 'cue_only';

// Mode an episode was processed in; sponsorblock and patterns are recorded only, never a feed setting.
export type ProcessedMode = ProcessingMode | 'sponsorblock' | 'patterns';

export interface FeedRefreshState {
  lastRefreshAttemptAt: string | null;
  lastRefreshFailureAt: string | null;
  retryAfterUntil: string | null;
  httpHintSeconds: number | null;
  updateHintSeconds: number | null;
  feedComplete: boolean;
  parseFailureCount: number;
  lastParseFailureAt: string | null;
  channelMetadataAt: string | null;
  artworkFailureState: string | null;
}

export interface Feed {
  slug: string;
  title: string;
  sourceUrl: string;
  feedUrl: string;
  // The Culvert address; null while Culvert is not active.
  remoteFeedUrl?: string | null;
  // Local (imported-archive) feeds have no upstream RSS: subscribed is the
  // default for feeds pulled from a source URL. Absent on backends that
  // predate local feeds, which read as 'subscribed'.
  feedType?: 'subscribed' | 'local' | 'recents' | 'youtube';
  // Server-declared delete rules; absent on older backends.
  ownsEpisodeRows?: boolean;
  bulkDeleteRemovesEpisodes?: boolean;
  youtubeSourceKind?: 'playlist' | 'channel' | 'video' | 'oneoff' | null;
  // Set only on the one-offs feed.
  prefixTitlesWithChannel?: boolean | null;
  youtubeSourceId?: string | null;
  youtubeSourceUrl?: string | null;
  youtubeIncludeShorts?: boolean | null;
  ytProcessDelayMinutesOverride?: number | null;
  ytProbeAttemptsOverride?: number | null;
  ytProbeIntervalMinutesOverride?: number | null;
  ytLlmFallbackOverride?: boolean | null;
  ytCeilingLlmFallbackOverride?: boolean | null;
  // False while the LLM fallback is on, so the setting has no effect; feed detail only.
  ytCeilingLlmFallbackApplies?: boolean | null;
  ytLlmOnTopOverride?: boolean | null;
  ytCaptionsOverride?: boolean | null;
  ytHidePrivateOverride?: boolean | null;
  ytTranscribeOverride?: boolean | null;
  description?: string;
  artworkUrl?: string;
  // Explicit "do we hold an uploaded file" signal (artworkUrl is never
  // falsy: it falls back to the artwork proxy path even with nothing
  // uploaded, so it cannot answer this by itself).
  hasArtwork?: boolean;
  // Local-feed metadata (author/explicit/categories are also editable on
  // subscribed feeds' upstream-derived values, but only local feeds accept
  // them via PATCH).
  author?: string;
  explicit?: boolean | null;
  categories?: string[];
  // Podcasting 2.0 channel-level tags (funding/person/license/location/txt,
  // medium, locked, locked_owner). Local feeds only; shape mirrors the
  // backend's p20_channel_json.
  p20?: Record<string, unknown>;
  episodeCount: number;
  processedCount?: number;
  statusCounts?: EpisodeStatusCounts;
  lastRefreshed?: string;
  // Set while the feed's origin RSS is failing to refresh; cleared on the
  // next successful refresh. lastRefreshErrorAt is the start of the
  // current failure run.
  lastRefreshError?: string | null;
  lastRefreshErrorAt?: string | null;
  // Adaptive refresh schedule (upstream feeds only; null for local and recents).
  nextRefreshAt?: string | null;
  refreshIntervalSeconds?: number | null;
  refreshIntervalReason?: RefreshIntervalReason | null;
  consecutiveRefreshFailures?: number;
  lastRefreshOkAt?: string | null;
  refreshState?: FeedRefreshState;
  // Last time a client fetched the served RSS (stamped at most every 10
  // minutes); dormant is set when dormantFeedDays is on and that is too old.
  lastFeedRequestAt?: string | null;
  dormant?: boolean;
  // Stamped when a Podping publish notification triggers this feed's
  // refresh; null when the feed has never been refreshed via Podping.
  lastPodpingAt?: string | null;
  // Why this feed is or is not covered by podping. Null when the listener is
  // disabled instance-wide, in which case the UI shows nothing. The UI only
  // distinguishes received from the rest; the finer states are for API use.
  podpingCoverage?: 'received' | 'declared' | 'host_active' | 'unseen' | 'declined' | null;
  // Upstream <podcast:podping> declaration. podpingUses is null when the feed
  // carries no such tag.
  podpingUses?: boolean | null;
  podpingHiveAccounts?: string[];
  // When the feed's <podcast:podping> declaration was last read from a full
  // fetch; null until one succeeds.
  podpingCheckedAt?: string | null;
  createdAt?: string;
  lastEpisodeDate?: string;
  networkId?: string;
  daiPlatform?: string | null;
  // Found in the feed text only: a label, never the setting.
  daiPlatformHint?: string | null;
  // Set by hand; wins over the detected daiPlatform and survives refresh.
  daiPlatformOverride?: string | null;
  networkIdOverride?: string | null;
  autoProcessOverride?: boolean | null;
  autoProcessMaxAgeHoursOverride?: number | null;
  audiobookshelfSyncExcluded?: boolean;
  languageOverride?: string | null;
  downloadUserAgentOverride?: string | null;
  feedUserAgentOverride?: string | null;
  titleOverride?: string | null;
  descriptionOverride?: string | null;
  detectionNotes?: string | null;
  chapterNotes?: string | null;
  // Description timestamps become the generated chapters; true unless switched off.
  showNotesChapters?: boolean;
  detectionMode?: string | null;
  chaptersMode?: 'auto' | 'generate' | 'off' | null;
  differentialFetchMode?: 'inherit' | 'auto' | 'on' | 'off' | null;
  // Chapter list in served descriptions (#720): null follows the global setting.
  chaptersInNotes?: 'on' | 'off' | null;
  // Review and rate links in served descriptions: null follows the global setting.
  reviewLinksInNotes?: 'on' | 'off' | null;
  // Processing summary in served descriptions: null follows the global setting.
  processingSummaryInNotes?: 'on' | 'off' | null;
  // Publisher transcript and chapters in Skip ad detection mode: null follows the global setting.
  usePublisherAssets?: 'on' | 'off' | null;
  // Per-feed auto-process queue priority (#625). Server always resolves to
  // one of the three values; null/absent reads as 'normal'.
  queuePriority?: 'high' | 'normal' | 'low' | null;
  // Per-feed processing order; null follows the global setting.
  queueOrder?: QueueOrder | null;
  lowAdYieldAction?: LowAdYieldAction | null;
  episodeLogs?: EpisodeLogsOverride | null;
  cueTemplateScoreOverride?: number | null;
  cueCreateFromPairsOverride?: boolean | null;
  cueCutMatchesOverride?: boolean | null;
  cuePairMinBreakOverride?: number | null;
  cuePairMaxBreakOverride?: number | null;
  cuePairMaxBreakFractionOverride?: number | null;
  cueSnapConfidenceOverride?: number | null;
  cueSnapLeadOverride?: number | null;
  cueSnapLagOverride?: number | null;
  cueBlockReachOverride?: number | null;
  silenceSnapEnabled?: boolean | null;
  spliceVetoEnabled?: boolean | null;
  transitionSnapEnabled?: boolean | null;
  maxAdDurationOverride?: number | null;
  maxAdDurationRejectOverride?: number | null;
  adDetectionExcludeStartOverride?: number | null;
  cueGatedApproval?: boolean | null;
  // Legacy Layer 3 cross-fetch flag. Use differentialFetchMode for new writes.
  differentialFetchEnabled?: boolean | null;
  // What the pipeline will actually do for this feed, resolved server-side
  // from the flag above plus the DAI signals. Feed detail only.
  differentialFetchEffective?: boolean;
  // Server-side heuristic: enclosure URL chain passes through a known DAI prefix domain.
  daiLikely?: boolean;
  // The show's website from the channel-level RSS <link>; feed detail only.
  websiteUrl?: string | null;
  // Pass-through (#521): episodes are downloaded and served untouched.
  passthroughEnabled?: boolean | null;
  // Skip ad detection (#538): transcripts and chapters only, no ads cut.
  skipAdDetection?: boolean | null;
  // What the pipeline will actually do, resolved server-side from the
  // passthrough/skip/detection-mode columns (each mode shadows the later
  // ones). Absent on older backends; fall back to the raw columns.
  processingMode?: ProcessingMode;
  // Cue-only mode: how newly-created (unproven) cue templates are treated.
  // Null/absent behaves as 'hold_new'. Ignored outside cue_only mode.
  cueOnlySafety?: 'hold_new' | 'auto_cut' | null;
  // Cue-only mode: skip transcription entirely. Null/false transcribes as
  // usual. Only meaningful under cue_only; ignored otherwise.
  skipTranscription?: boolean | null;
  maxEpisodes?: number | null;
  onlyExposeProcessedEpisodes?: boolean | null;
  // Hold new episodes out of the served feed until approved. Null inherits the global default.
  requireManualApproval?: boolean | null;
  awaitingApprovalCount?: number;
  // Per-feed retention: null inherits the global window, 0 archives the feed
  // so nothing is ever deleted, a positive value is a day count.
  retentionDaysOverride?: number | null;
  // Per-feed pre-cut original audio: null inherits the global setting.
  keepOriginalAudioOverride?: boolean | null;
  audioReplacementSoundOverride?: boolean | null;
  audioMp3StreamCopyOverride?: boolean | null;
  audioNormalizeOverride?: boolean | null;
  // Per-feed cut of speech-free gaps next to ads: null inherits the global setting.
  vadGapCutSpeechlessOverride?: boolean | null;
  // Per-feed streaming of unprocessed episodes: null inherits the global switch.
  streamJitOverride?: boolean | null;
  // Per-feed full run after a stream: null inherits the global switch.
  streamFollowupOverride?: boolean | null;
  // Per-feed episode title blacklist: fnmatch glob patterns matched against
  // episode titles. A match is never queued or JIT-processed.
  titleSkipPatterns?: string[];
  // Per-feed title allowlist: when non-empty, a title matching none is skipped like a title skip match.
  titleIncludePatterns?: string[];
  // Per-feed episode description blacklist (#835): fnmatch glob patterns matched
  // against the plain-text description. A match is never queued or JIT-processed.
  descriptionSkipPatterns?: string[];
  // Per-feed description chapter trim: cut from a matching timestamp line to the end or next chapter.
  descriptionTrimPattern?: string | null;
  descriptionTrimMode?: 'to_end' | 'to_next';
  // RSS visibility for episodes excluded by title, description, or duration.
  titleSkipAction?: 'serve_original' | 'hide' | null;
  minDurationSeconds?: number | null;
  maxDurationSeconds?: number | null;
  // Per-feed segment-action overrides (issue #565): only overridden
  // categories are present (others inherit the global map); null/absent
  // means there are no per-feed overrides at all.
  segmentCategoryActions?: Partial<Record<SegmentCategory, SegmentAction>> | null;
  // Per-feed override rows for keep/mark categories: only overridden rows are
  // present (others inherit the global rows); null/absent means none.
  segmentOverrideActions?: Partial<Record<SegmentOverrideKey, SegmentOverrideAction>> | null;
  // Also detect intro/outro/recap/housekeeping segments. Null inherits the
  // global detectShowSegments default.
  detectShowSegments?: boolean | null;
  // Detect short host asks and sponsor thanks. Null inherits the global
  // snipShortAsks default.
  snipShortAsks?: boolean | null;
  // Hold uncertain detections for review. Null inherits the global holdForReview default.
  holdForReview?: boolean | null;
  // Serve MinusPod episode ids as RSS item GUIDs (#598). Null/false pass
  // upstream GUIDs through; new feeds are created with true.
  ownEpisodeGuids?: boolean | null;
  // Skip the pass-2 verification scan (#599). Null/false run it.
  skipSecondPass?: boolean | null;
  // Diff against the publisher's podcast:transcript. Null inherits the global toggle.
  transcriptDifferential?: boolean | null;
  // Bounded per-feed episode projection (grouped dashboard view), present
  // only when the /feeds request opted in via includeLatestEpisodes.
  latestEpisodes?: EpisodeSummary[];
}

export const isOneOffsFeed = (feed: Pick<Feed, 'youtubeSourceKind'> | null | undefined): boolean => feed?.youtubeSourceKind === 'oneoff';

// Authoritative queue/run state from the backend; 'submitting' is a
// client-only optimistic state.
export type JobState = 'idle' | 'submitting' | 'queued' | 'processing';

// Bounded per-episode projection returned inline on a Feed by GET /feeds
// with includeLatestEpisodes=true. Field names/types mirror the same-named
// fields on Episode.
export interface EpisodeSummary {
  id: string;
  title: string;
  author?: string | null;
  published: string;
  createdAt: string;
  processedAt?: string | null;
  duration?: number;
  status: EpisodeStatusKey;
  jobState?: JobState;
  artworkUrl?: string | null;
  artworkThumbUrl?: string | null;
  description?: string | null;
  error?: string | null;
  pendingReviewCount?: number;
  awaitingApproval?: boolean;
  approvalPendingAt?: string | null;
  approvedAt?: string | null;
  titleSkipped?: boolean;
  descriptionSkipped?: boolean;
  durationSkipped?: boolean;
  passthroughEnabled?: boolean | null;
  processedMode?: ProcessedMode | null;
  // Saved Whisper transcript exists; absent on rows from endpoints that do not send it.
  transcriptAvailable?: boolean;
  hasBeenProcessed?: boolean;
  audioRemoved?: boolean;
}

export interface AdDistributionZone {
  center: number;  // normalized 0-1
  low: number;
  high: number;
  support: number;  // distinct episodes
  boost: number;
}

export interface AdDistribution {
  slug: string;
  episodesConsidered: number;
  medianDurationSeconds: number;
  bucketCount: number;
  buckets: number[];  // cut-start counts per normalized-position bin
  totalEvents: number;
  zones: AdDistributionZone[];
}

export interface Episode {
  id: string;
  title: string;
  // Channel name; set only on one-offs episodes.
  author?: string | null;
  // Set on rows of the recents feed: the feed the episode belongs to.
  feedSlug?: string;
  feedTitle?: string;
  description?: string;
  published: string;
  duration?: number;
  status: EpisodeStatusKey;
  // Authoritative queue/run state, derived server-side from live queue rows
  // (distinct from `status`, which is the stored lifecycle value). Absent on
  // older cached responses.
  jobState?: JobState;
  // True once any run has finished processing this episode. Stable across a
  // later reprocess, so the Process/Reprocess label does not flip back.
  hasBeenProcessed?: boolean;
  // Processed before and the audio was purged; the server derives it.
  audioRemoved?: boolean;
  ad_count?: number;
  hasOriginalAudio?: boolean;
  pendingReviewCount?: number;
  awaitingApproval?: boolean;
  approvalPendingAt?: string | null;
  approvedAt?: string | null;
  titleSkipped?: boolean;
  descriptionSkipped?: boolean;
  durationSkipped?: boolean;
  error?: string | null;
  artworkUrl?: string | null;
  // Same-origin 256 px cover address for list rows; null when the episode has no cover.
  artworkThumbUrl?: string | null;
  // Set once on the first successful processing run and never cleared by reprocess (unlike status, which cycles
  // back through pending/processing). The reliable "ever finished processing" signal; null/absent means never.
  processedAt?: string | null;
  // Per-episode pass-through override (#746): runs download + relay only,
  // no transcription/detection/LLM, even when the feed itself is not in
  // pass-through mode.
  passthroughEnabled?: boolean | null;
  // Mode the last full run used; null before it was recorded.
  processedMode?: ProcessedMode | null;
  // Saved Whisper transcript exists; absent on rows from endpoints that do not send it.
  transcriptAvailable?: boolean;
  sponsorBlock?: {
    state: 'waiting' | 'probing' | 'watching' | 'done' | 'exhausted' | 'llm' | null;
    attempts: number;
    nextCheckAt: string | null;
    segmentCount: number;
    note: string | null;
    lastError: string | null;
    submissions?: SbSubmission[];
    submitAllowed?: boolean;
    submitBlockReason?: SbCandidatesReason | null;
    votes?: Record<string, SbVote>;
    voteAllowed?: boolean;
    voteBlockReason?: SbVoteBlockReason | null;
  } | null;
  rating?: EpisodeRating | null;
}

export type RatingValue = 'up' | 'down';

export interface EpisodeRating {
  value: RatingValue;
  notes: string | null;
  ratedAt: string;
}

export interface SbCandidate {
  start: number;
  end: number;
  category: string;
  sbCategory: string;
  evidence: string[];
  submission: SbSubmission | null;
}

export type SbCandidatesReason = 'not_youtube' | 'disabled' | 'no_user_id' | 'community_marks' | 'no_video_id' | 'marks_unverified' | 'not_completed' | 'service_down';

export interface SbCandidatesResponse {
  allowed: boolean;
  reason: SbCandidatesReason | null;
  segments: SbCandidate[];
}

export type SbVoteBlockReason = 'disabled' | 'no_user_id';

// One recorded vote on a SponsorBlock segment; `uuid` is set in a route response.
export interface SbVote {
  uuid?: string;
  vote: 'up' | 'down';
  status: 'sent' | 'failed';
  httpStatus: number | null;
  detail: string | null;
  at: string;
  origin: 'manual' | 'auto';
}

export interface SbSubmission {
  start: number;
  end: number;
  category: string;
  status: 'submitted' | 'duplicate' | 'rejected' | 'rate_limited' | 'error';
  uuid?: string | null;
  at: string;
  detail?: string;
}

interface EpisodeNeighbor {
  id: string;
  title: string;
}

// Cross-fetch differential result (Layer 3), stored per episode as
// dai_differential. Inner keys are snake_case as produced by fetch_and_diff.
interface DaiDifferentialRegion {
  start_s: number;
  end_s: number;
  kind: 'differential' | 'identical' | 'unknown';
  corr: number | null;
}

interface DaiDifferential {
  status: 'ok' | 'no_differential' | 'unreliable_reencode' | 'error';
  regions: DaiDifferentialRegion[];
  refetch_meta?: Record<string, unknown>;
  error?: string | null;
}

type UpstreamTranscriptStatus = 'ok' | 'none' | 'unreliable' | 'empty' | 'error';

// Spans of Whisper audio the publisher's transcript omits.
export interface UpstreamTranscript {
  status: UpstreamTranscriptStatus;
  coverage: number | null;
  sourceType: string | null;
  spans: { start: number; end: number; offsetConfirmed: boolean }[];
}

// Windows the latest run lost in one pass, and what they were lost to
// (rate_limit, server_error, connectivity, reasoning_exhausted,
// output_truncated, empty_completion, context_overflow, other).
interface CoverageGap {
  failed: number;
  total: number | null;
  failureClasses?: Record<string, number> | null;
}

export interface StreamPreview {
  state: string | null;
  adMarkers: { start: number; end: number; confidence?: number; reason?: string }[];
  adsRemoved: number | null;
  adsSeconds: number | null;
  endedAt: string | null;
}

export interface EpisodeDetail extends Episode {
  description?: string;
  // Local feeds only; absent on a subscribed feed's episodes. Authoritative season/episode source: the id (e.g.
  // s01e01) is minted at upload and never renamed, so it can go stale after an edit.
  seasonNumber?: number;
  episodeNumber?: number;
  originalUrl?: string;
  processedUrl?: string;
  hasOriginalAudio?: boolean;
  originalAudioUrl?: string;
  // Chapter list rendered for the description when enabled (#720); empty otherwise.
  chapterNotes?: string;
  transcript?: string;
  originalTranscriptAvailable?: boolean;
  // A saved Whisper transcript Re-detect can reuse; false for a publisher transcript.
  transcriptAvailable?: boolean;
  transcriptSource?: 'whisper' | 'upstream' | 'youtube_captions' | null;
  transcriptVttAvailable?: boolean;
  transcriptVttUrl?: string;
  chaptersAvailable?: boolean;
  chaptersUrl?: string;
  // The listening progress stored for this episode, or null.
  listening?: ListeningProgress | null;
  // Chapter regeneration runs in the background; the error is the last failure.
  chaptersRegenerating?: boolean;
  chaptersRegenError?: string | null;
  // Provisional result of a stream preview; replaced when full processing finishes.
  streamPreview?: StreamPreview | null;
  adMarkers?: AdSegment[];
  rejectedAdMarkers?: AdSegment[];
  pendingReviewMarkers?: AdSegment[];
  // Segments deliberately left in the audio by a per-category keep action
  // (action_applied='keep'). Distinct from rejectedAdMarkers: a deliberate
  // configuration outcome, not a rejected detection.
  keptMarkers?: AdSegment[];
  corrections?: EpisodeCorrection[];
  cueDetections?: CueDetection[];
  originalDuration?: number;
  newDuration?: number;
  timeSaved?: number;
  fileSize?: number;
  adsRemovedFirstPass?: number;
  adsRemovedVerification?: number;
  firstPassPrompt?: string;
  firstPassResponse?: string;
  verificationPrompt?: string;
  verificationResponse?: string;
  inputTokens?: number;
  outputTokens?: number;
  llmCost?: number;
  daiDifferential?: DaiDifferential;
  upstreamTranscript?: UpstreamTranscript | null;
  // Feed-declared duration (itunes:duration) in seconds; null when the feed
  // does not declare one or the episode was discovered before 2.53.0.
  rssDuration?: number | null;
  // One entry per processing run, oldest first (#519).
  processingRuns?: EpisodeProcessingRun[];
  // Set when this episode removed far less ad time than the feed's recent average: a lightly-filled DAI copy
  // or a detection miss worth a look.
  lowAdYield?: {
    removedSeconds: number;
    feedAverageSeconds: number;
    sampleSize: number;
  } | null;
  // Set when pass-1 LLM detection failed and the episode was published on
  // pattern/cross-fetch markers alone (degraded continue). Window counts
  // are null when not cheaply available from the run's stats blob.
  partialDetection?: { reason: string; windowsFailed: number | null; windowsTotal: number | null } | null;
  // Windows the latest completed run lost, per pass. Set independently of
  // partialDetection: a run that answered most windows still completes, so
  // the skipped stretches were never examined for ads.
  incompleteCoverage?: {
    detection?: CoverageGap;
    verification?: CoverageGap;
  } | null;
  // Adjacent episodes in the same feed (newest-first order): `previous` is the
  // newer episode, `next` the older one. Either is null at a feed boundary.
  navigation?: { previous: EpisodeNeighbor | null; next: EpisodeNeighbor | null };
  // Ledger totals for the run currently in flight; null when none is.
  activeRunSpend?: RunSpend | null;
  // Ledger totals for the last ATTEMPTED run, failures and zero-LLM runs
  // included; null when the episode has no run history.
  latestRunSpend?: RunSpend | null;
  // Ledger totals across every run (lifetime spend for this episode).
  cumulativeSpend?: CumulativeSpend;
}

// One (phase, invoking pass, provider, configured model) group from the
// llm_call_usage ledger. Several rows can share a phase+pass when a retry
// or fallback changed the configured model mid-run.
export interface RunPhaseUsage {
  phaseKey: string;
  invokingPass: number | null;
  provider: string;
  configuredModel: string;
  returnedModel: string | null;
  inputTokens: number;
  outputTokens: number;
  cacheReadTokens: number;
  cacheWriteTokens: number;
  reasoningTokens: number;
  // String (from the backend's Decimal) so precision survives JSON; null
  // when any contributing ledger row has an unknown cost.
  costUsd: string | null;
  costSource: 'provider_reported' | 'estimated' | 'explicit_zero' | 'unknown' | 'mixed';
}

interface RunSpend {
  runId: string | null;
  inputTokens: number;
  outputTokens: number;
  costUsd: string;
  breakdownAvailable: boolean;
  // True when a contributing ledger row has no recorded cost, so costUsd
  // understates this run's real spend.
  hasUnknownCost: boolean;
}

interface CumulativeSpend {
  inputTokens: number;
  outputTokens: number;
  costUsd: string;
  // True when at least one contributing ledger row has an unknown cost,
  // so costUsd understates the true total.
  hasUnknownCost: boolean;
}

// Per-run pipeline stats blob (#519). Null-heavy by design: runs recorded
// before 2.53.0 and recut runs have no blob at all, and a failed run keeps
// whatever was gathered before the failure.
interface ProcessingRunStats {
  mode?: string;
  // Skip ad detection (#538): the run made no detection LLM calls and cut
  // nothing; stageHits/detected/verificationAdsCut are absent by design.
  detectionSkipped?: boolean | null;
  // Skip verification (#599): pass 1 ran and cut, pass 2 did not, so
  // verificationAdsCut is absent by design rather than 0.
  verificationSkipped?: boolean | null;
  // Cue-only mode: the run cut only from cue templates, no LLM call.
  cueOnly?: boolean;
  // Cue-only mode with transcription skipped: no transcript, chapters, or subtitles.
  transcriptionSkipped?: boolean;
  // Explicitly records that normalization was disabled for this run.
  normalizationSkipped?: boolean;
  // SponsorBlock-only run: marks are cut as given, so audio analysis did not run.
  audioAnalysisSkipped?: boolean;
  downloadedDuration?: number | null;
  originalSizeBytes?: number | null;
  processedSizeBytes?: number | null;
  transcriptSegments?: number;
  // failureClasses is absent when no window was lost; see CoverageGap for the
  // class names.
  windows?: { total: number; failed: number; failureClasses?: Record<string, number> } | null;
  verificationWindows?: { total: number; failed: number; failureClasses?: Record<string, number> } | null;
  stageHits?: {
    fingerprint: number;
    textPattern: number;
    differential: number;
    // Absent on runs recorded before the transcript diff stage existed.
    transcriptDifferential?: number;
    llm: number;
  } | null;
  detected?: number;
  markers?: { cut: number; held: number; notCut: number } | null;
  verificationAdsCut?: number | null;
  // Net: original minus output duration, so inserted beeps count against it.
  secondsRemoved?: number | null;
  sourceSecondsRemoved?: number | null;
  replacementSecondsAdded?: number | null;
  timings?: ProcessingRunTimings | null;
  transcriptDiff?: { status: UpstreamTranscriptStatus; coverage: number | null; spans: number };
  chaptersDegraded?: boolean;
  chaptersDegradedReason?: string | null;
  // Present only when this run retried a rejected thinking setting with
  // pass defaults. The backend deliberately excludes the provider error.
  thinkingNotices?: ThinkingCompatibilityNotice[];
  // Present only when the run actually sent requests to a failover configuration.
  failover?: { llm: ('llm-a' | 'llm-b')[]; whisper: boolean };
}

export interface ProcessingRunTimings {
  // Stages run back to back except chapters, measured inside assets. FFmpeg is
  // the combined elapsed time of all FFmpeg tasks, including retries, across
  // every stage. Finalize ends before history.
  downloadSeconds?: number | null;
  sponsorblockSeconds?: number | null;
  transcriptionSeconds?: number | null;
  transcriptDiffSeconds?: number | null;
  differentialSeconds?: number | null;
  audioAnalysisSeconds?: number | null;
  detectionSeconds?: number | null;
  refineValidateSeconds?: number | null;
  cutSeconds?: number | null;
  verificationSeconds?: number | null;
  normalizationSeconds?: number | null;
  assetsSeconds?: number | null;
  chaptersSeconds?: number | null;
  finalizeSeconds?: number | null;
  ffmpegSeconds?: number | null;
}

export type ThinkingNoticePass =
  | 'ad_detection_pass_1'
  | 'reviewer_pass_1'
  | 'ad_detection_pass_2'
  | 'reviewer_pass_2'
  | 'chapter_generation';

interface ThinkingCompatibilityNotice {
  pass: ThinkingNoticePass;
  provider: 'anthropic' | 'openrouter' | 'openai-compatible' | 'ollama' | 'unknown';
  model: string;
  requested: 'none' | 'low' | 'medium' | 'high' | number;
  compatibility: 'required' | 'unsupported' | 'incompatible';
  fallback: {
    maxTokens: number;
    temperature: number;
    reasoningEffort: string | number | null;
  };
}

export interface EpisodeProcessingRun {
  historyId?: number;
  runNumber: number;
  processedAt: string;
  // MinusPod version that made the run; null for runs recorded before 2.78.4.
  appVersion?: string | null;
  status: 'completed' | 'failed';
  adsDetected: number;
  processingDurationSeconds: number | null;
  errorMessage: string | null;
  inputTokens: number;
  outputTokens: number;
  cacheReadTokens?: number;
  cacheWriteTokens?: number;
  llmCost: number;
  // True when this run stored a pipeline log the run-log endpoint can serve.
  hasLog?: boolean;
  stats: ProcessingRunStats | null;
  // Per-phase/provider/model ledger breakdown; empty when breakdownAvailable is false.
  phases?: RunPhaseUsage[];
  // False for a run with no ledger rows (legacy, pre-ledger, or unbound run context).
  breakdownAvailable?: boolean;
}

// One captured pipeline log line (#660).
export interface RunLogLine {
  ts: string;
  level: string;
  logger: string;
  msg: string;
}

export interface RunLogResponse {
  runNumber: number;
  lines: RunLogLine[];
  // True when the run hit the size cap and stopped writing.
  truncated: boolean;
  bytes: number;
}

// Per-cue detection telemetry (#350 follow-up): one row per template cue the matcher surfaced, with how
// detection used it and the user's review verdict. Advisory only; a verdict never changes the cut list.
export interface CueDetection {
  id: number;
  template_id?: number | null;
  label?: string | null;
  cue_type?: string | null;
  role?: string | null;
  source: string;
  start_s: number;
  end_s: number;
  match_score?: number | null;
  confidence?: number | null;
  outcome: 'snap' | 'pair' | 'none' | 'below_threshold';
  verdict: 'pending' | 'confirmed' | 'rejected';
  // Signed distance to the nearest pre-snap LLM ad edge on the cue's eligible
  // side; null for advisory (non_ad) and below_threshold rows (#350 Phase 6).
  edge_distance_s?: number | null;
  // Why an outcome='none' cue did nothing; null otherwise.
  unused_reason?: string | null;
}

interface AdValidation {
  decision: 'ACCEPT' | 'REVIEW' | 'REJECT';
  adjusted_confidence: number;
  original_confidence?: number;
  flags: string[];
  corrections?: string[];
  // Present when a person confirmed or adjusted this marker; the span that is cut.
  confirmed_span?: { start: number; end: number };
}

export interface EpisodeCorrection {
  id: number;
  correction_type: 'confirm' | 'false_positive' | 'boundary_adjustment';
  original_bounds: { start: number; end: number };
  corrected_bounds?: { start: number; end: number };
  created_at: string;
  // Absent from builds before the origin column existed.
  origin?: 'user' | 'auto_pass2';
  // Duration (seconds) of the episode audio when this correction was recorded.
  audio_duration?: number | null;
}

export type ReviewerAudioProbeState = 'heard' | 'deaf' | 'rejected' | 'error' | 'untested';

export interface ReviewerAudioProbe {
  state: ReviewerAudioProbeState;
  checkedAt: string | null;
  provider: string | null;
  model: string | null;
  message: string | null;
}

export type AudioReviewFailReason =
  | 'extract_failed'
  | 'rejected_at_runtime'
  | 'provider_error'
  | 'unparseable_response';

export interface AudioReview {
  state: 'used' | 'failed';
  reason?: string;
}

export interface AdSegment {
  start: number;
  end: number;
  confidence: number;
  reason?: string;
  sponsor?: string;
  detection_stage?: DetectionStage;
  // Audio evidence that backed this marker (validator clamp bypass / veto exemption).
  corroborated_by?: CorroborationSource;
  // Present when an audio cue snapped this ad's start/end edge (#350).
  cue_snap?: { start?: Record<string, unknown>; end?: Record<string, unknown> };
  // Present when a silence span snapped this ad's start/end edge (Phase B).
  silence_snap?: { start?: Record<string, unknown>; end?: Record<string, unknown> };
  validation?: AdValidation;
  // Ad reviewer (issue #197); populated only when the reviewer ran on this ad.
  reviewer_verdict?: 'confirmed' | 'adjust' | 'reject' | 'resurrect' | 'failure' | 'inconclusive';
  reviewer_original_start?: number;
  reviewer_original_end?: number;
  reviewer_locked_start?: number;
  reviewer_locked_end?: number;
  reviewer_reasoning?: string;
  // Set by pattern stages; reviewer-moved spans keep it.
  pattern_id?: number | null;
  // Audio state of the matched pattern; absent when there is no pattern.
  patternAudioState?: 'active' | 'off' | 'none';
  reviewer_confidence?: number;
  // Why a pass-2 review inside this hold did not release it; the hold stays pending.
  pass2_hold_review?: {
    span: [number, number];
    verdict: NonNullable<AdSegment['reviewer_verdict']>;
    reason: string;
  };
  reviewer_model?: string;
  // Present only when audio was attempted on this marker's last review.
  audioReview?: AudioReview;
  source?: 'reviewer' | 'validator' | 'sponsorblock';
  // Set on SponsorBlock markers: the segment UUID, the recorded vote, and whether this instance submitted it.
  sb_uuid?: string;
  sbVote?: SbVote | null;
  sbOwn?: boolean;
  // Phase C held-for-review fields.
  held_for_review?: boolean;
  hold_reason?:
    | 'max_duration'
    | 'no_cue_evidence'
    | 'uncorroborated_tail'
    | 'reviewer_contradiction'
    | 'reviewer_boundary_conflict'
    | 'reviewer_inconclusive_bounds'
    | 'reviewer_failed'
    | 'estimated_pattern_bounds'
    | 'reviewer_reject_conflict'
    | 'no_splice_evidence'
    | 'verification_miss'
    | 'verification_kept_conflict'
    | 'differential_uncorroborated'
    | 'large_vad_gap_extension'
    | 'cue_template_unproven'
    | 'cue_low_confidence'
    | 'no_transcript_evidence'
    | 'transcript_differential_unreviewed'
    | 'transcript_loop'
    | 'confirm_audio_changed'
    | 'high_cut_share';
  // Set when processing closed this hold automatically (holdForReview off); the audio was left in.
  autoClosed?: boolean;
  closedHoldReason?: string | null;
  // Detected span this fragment was carved from when the render removed only part of it.
  carved_from?: { start: number; end: number };
  // Set when a confirm correction matched this held marker (issue #509);
  // approved holds wait for a recut to apply.
  approved?: boolean;
  // Reviewer's proposed trim on a contradiction-held marker: the sub-span it
  // identified as the actual ad. Enables approving the trimmed span.
  reviewer_proposed_start?: number;
  reviewer_proposed_end?: number;
  // What kind of content this span is (issue #565). Unset when no stage
  // classified it; the UI shows Uncategorized.
  category?: SegmentCategory;
  // What the resolved segment-action map did with this marker's category.
  // Null when the marker predates the feature or the action never resolved.
  actionApplied?: SegmentAction | null;
  // Held markers: the widest span the corrections API accepts for a confirm
  // (the server's own window). Absent on older backends.
  allowedBounds?: { min: number; max: number };
  // Held markers: the reviewer proposal as the corrections API accepts it; null when none is usable.
  usableProposal?: { start: number; end: number } | null;
  // Set by the detector on a 2-40 s host ask or sponsor thanks (snip_short_asks).
  short_ask?: boolean;
}

export type QueueOrder = 'queued' | 'oldest_first' | 'newest_first';
export type ReprocessCorrectionsPolicy = 'keep' | 'delete' | 'auto';

export interface SettingValue {
  value: string;
  isDefault: boolean;
}

interface SettingValueBoolean {
  value: boolean;
  isDefault: boolean;
}

interface SettingValueNumber {
  value: number;
  isDefault: boolean;
}

// A number setting that also reports its accepted range; older servers omit the limits.
interface SettingValueRange extends SettingValueNumber {
  min?: number;
  max?: number;
  step?: number;
}

// Int-or-blank settings (failover/per-provider timeout and retry overrides):
// null means "use the provider type's default", not an unset field.
interface SettingValueNumberOrNull {
  value: number | null;
  isDefault: boolean;
}

export interface ModelPricingOverride {
  inputCostPerMtok: number;
  outputCostPerMtok: number;
  cacheReadCostPerMtok?: number | null;
}

export type ModelPricingOverrides = Record<string, ModelPricingOverride>;

interface WhisperHealthInstance {
  instance: string;
  model: string;
  device: string;
  compute_type: string;
  batch_size: number;
  max_concurrent: number;
  vad_filter: boolean;
}

// Result of sampling a self-hosted Whisper backend's optional /health
// endpoint. `available: false` means no health data was collected.
export interface WhisperHealthProbe {
  available: boolean;
  instances?: WhisperHealthInstance[];
  suggested_max_requests?: number;
  mismatch?: string[];
  // True when every sample turned up a new instance, so the count is a
  // lower bound rather than the confirmed replica count.
  sampled_floor?: boolean;
}

export interface WhisperCapacity {
  enabled: boolean;
  backend: string;
  active: boolean;
  inactiveReason: 'disabled' | 'local_backend' | null;
  capacity: number;
  inFlight: number;
  transcribingEpisodes: number;
  maxEpisodes: { configured: number; effective: number };
  chunkWorkers: { configured: number; effective: number };
  worstCaseInFlight: number;
  exceedsCapacity: boolean;
  leader: boolean;
  health: WhisperHealthProbe;
}

export type LlmProvider = 'none' | 'anthropic' | 'openai-compatible' | 'ollama' | 'openrouter' | 'typesafe' | 'systemone-compatible';
// Corner the MinusPod cover-art badge renders in (issue #600).
export type BadgePosition = 'bottom-right' | 'bottom-left' | 'top-right' | 'top-left';
// Automatic response to a run that removed far less ad time than the feed
// usually yields. Per-feed null means "use the global setting".
export type LowAdYieldAction = 'nothing' | 'redetect' | 'reprocess' | 'full';
// Per-feed run log storage (#660); null means "follow the global setting".
export type EpisodeLogsOverride = 'on' | 'off';
export type EpisodeLogLevel = 'debug' | 'info';
export type WhisperBackend = 'local' | 'openai-api' | 'parakeet' | 'mlx-whisper';

export interface WhisperApiConfig {
  baseUrl: string;
  model: string;
}

export const LLM_PROVIDERS = {
  NONE: 'none' as const,
  ANTHROPIC: 'anthropic' as const,
  OPENAI_COMPATIBLE: 'openai-compatible' as const,
  OLLAMA: 'ollama' as const,
  OPENROUTER: 'openrouter' as const,
  TYPESAFE: 'typesafe' as const,
  SYSTEMONE_COMPATIBLE: 'systemone-compatible' as const,
};

// Display order and labels shared by the global provider select and every
// per-stage provider override select.
export const LLM_PROVIDER_OPTIONS: LlmProvider[] = [
  LLM_PROVIDERS.ANTHROPIC,
  LLM_PROVIDERS.OPENROUTER,
  LLM_PROVIDERS.OPENAI_COMPATIBLE,
  LLM_PROVIDERS.OLLAMA,
  LLM_PROVIDERS.TYPESAFE,
  LLM_PROVIDERS.SYSTEMONE_COMPATIBLE,
];

export const LLM_PROVIDER_LABELS: Record<LlmProvider, string> = {
  [LLM_PROVIDERS.NONE]: 'None',
  [LLM_PROVIDERS.ANTHROPIC]: 'Anthropic',
  [LLM_PROVIDERS.OPENROUTER]: 'OpenRouter',
  [LLM_PROVIDERS.OPENAI_COMPATIBLE]: 'OpenAI Compatible',
  [LLM_PROVIDERS.OLLAMA]: 'Ollama',
  [LLM_PROVIDERS.TYPESAFE]: 'TypeSafe',
  [LLM_PROVIDERS.SYSTEMONE_COMPATIBLE]: 'System One compatible',
};

export type SystemOneProvider = 'typesafe' | 'systemone-compatible';
export type SystemOneCredentialSlot = 'primary' | 'secondary';

export interface SystemOneProfile {
  detectionEnter: number;
  detectionStay: number;
  categoryPass: boolean;
  categoryContext: number;
  defaultCategory: string;
  requestDeadlineSeconds: number;
  maxConcurrentOperations: number;
  retryAfterMaxSeconds: number;
  maxQuestionsPerRequest: number | null;
  maxRequestBytes: number | null;
  maxChoiceOptions: number | null;
  maxPromptTokens: number | null;
}

export type SystemOneProfiles = Record<SystemOneCredentialSlot, Record<SystemOneProvider, SystemOneProfile>>;
type SystemOneProfileDefaults = Record<SystemOneCredentialSlot, Record<SystemOneProvider, boolean>>;

// Sentinel stored in review_provider (and only there): the reviewer inherits
// both the provider and model of whichever pass it is reviewing.
export const SAME_AS_PASS = 'same_as_pass';

// Per-stage provider settings store a slot, not a provider type: 'primary' routes through llmProvider,
// 'secondary' through the optional second provider config. Verification/chapters also accept
// SAME_AS_DETECTION to inherit detection's resolved slot.
export const SLOT_PRIMARY = 'primary';

export const AUTO_PROCESS_WINDOW = { min: 1, max: 720, default: 48 } as const;
export const FEED_ADD_BACKFILL = { min: 0, max: 25, default: 0 } as const;
export const SLOT_SECONDARY = 'secondary';
export const SAME_AS_DETECTION = 'same_as_detection';
export type ProviderSlot = typeof SLOT_PRIMARY | typeof SLOT_SECONDARY;

// Display names for the credential slots; API and stored settings keep the
// primary/secondary values (see llm_route.py). 'failover' is the shared failover account.
export const SLOT_LABELS: Record<ProviderSlot | 'failover', string> = {
  primary: 'Provider A',
  secondary: 'Provider B',
  failover: 'Failover',
};

export const WHISPER_BACKENDS = {
  LOCAL: 'local' as const,
  OPENAI_API: 'openai-api' as const,
  PARAKEET: 'parakeet' as const,
  MLX: 'mlx-whisper' as const,
};

export interface Settings {
  systemPrompt: SettingValue;
  verificationPrompt: SettingValue;
  reviewPrompt: SettingValue;
  resurrectPrompt: SettingValue;
  chapterPrompt: SettingValue;
  patternCleanupPrompt: SettingValue;
  patternCleanupProvider?: { value: string | null; isDefault: boolean };
  patternCleanupModel?: { value: string | null; isDefault: boolean };
  systemPromptOverride: SettingValue;
  verificationPromptOverride: SettingValue;
  reviewPromptOverride: SettingValue;
  resurrectPromptOverride: SettingValue;
  chapterPromptOverride: SettingValue;
  enableAdReview: SettingValueBoolean;
  reviewModel: SettingValue;
  // Provider for the reviewer pass; 'same_as_pass' inherits both provider
  // and model from whichever pass is being reviewed (see llm_route.py).
  reviewProvider: SettingValue;
  reviewMaxBoundaryShift: SettingValueNumber;
  // True when the reviewer is on but its route resolves to System One, so it does not run.
  reviewerNeedsLlm?: boolean;
  claudeModel: SettingValue;
  verificationModel: SettingValue;
  // Per-phase provider overrides: empty value inherits (detection falls
  // back to llmProvider; verification/chapters fall back to detectionProvider).
  detectionProvider: SettingValue;
  verificationProvider: SettingValue;
  whisperModel: SettingValue;
  autoProcessEnabled: SettingValueBoolean;
  autoProcessMaxAgeHours: SettingValueNumber;
  feedAddBackfillCount: SettingValueNumber;
  maxFeedEpisodes: SettingValueNumber;
  podpingEnabled: SettingValueBoolean;
  rssRefreshIntervalMinutes: SettingValueNumber;
  adaptiveRefreshEnabled: SettingValueBoolean;
  adaptiveRefreshMaxMinutes: SettingValueNumber;
  dormantFeedDays: SettingValueNumber;
  queueManualBoost: SettingValueNumber;
  queueFreshBoost: SettingValueNumber;
  queueBulkBoost: SettingValueNumber;
  queueOrder?: { value: QueueOrder; isDefault: boolean; options?: QueueOrder[] };
  reprocessCorrectionsPolicy?: { value: ReprocessCorrectionsPolicy; isDefault: boolean; options?: ReprocessCorrectionsPolicy[] };
  segmentCategoryActions: { value: Record<SegmentCategory, SegmentAction>; isDefault: boolean };
  segmentOverrideActions?: { value: Record<SegmentOverrideKey, SegmentOverrideAction>; isDefault: boolean };
  onlyExposeProcessedDefault: SettingValueBoolean;
  feedItunesBlock: SettingValueBoolean;
  requireManualApprovalDefault?: SettingValueBoolean;
  whatsNewOnUpgrade?: SettingValueBoolean;
  detectShowSegments: SettingValueBoolean;
  snipShortAsks?: SettingValueBoolean;
  holdForReview?: SettingValueBoolean;
  textRecurrenceHints: SettingValueBoolean;
  adAddressingMode: SettingValue;
  processNewEpisodesFirst: SettingValueBoolean;
  seedSponsorsDetection: SettingValueBoolean;
  seedSponsorsVerification: SettingValueBoolean;
  seedSponsorsReviewer: SettingValueBoolean;
  seedSponsorsResurrect: SettingValueBoolean;
  artworkWatermarkEnabled: SettingValueBoolean;
  allowPublicProcessing: SettingValueBoolean;
  artworkBadgePosition: SettingValue;
  lowAdYieldAction: SettingValue;
  episodeLogRetentionDays: SettingValueNumber;
  episodeLogLevel: SettingValue;
  downloadUserAgent: SettingValue;
  feedUserAgent: SettingValue;
  logDownloadQuery: SettingValueBoolean;
  feedAuthEnabled: SettingValueBoolean;
  downloadHistoryEnabled: SettingValueBoolean;
  downloadGeoLookupEnabled: SettingValueBoolean;
  downloadHistoryRetentionDays: SettingValueNumber;
  feedAuthKey: string | null;
  // User agents served original audio instead of triggering JIT processing.
  jitBlockedUserAgents: { value: string[]; isDefault: boolean };
  sessionLifetimeHours: SettingValueRange;
  sessionRememberDays: SettingValueRange;
  audioBitrate: SettingValue;
  streamJitEnabled: SettingValueBoolean;
  streamFollowupEnabled: SettingValueBoolean;
  episodeStreamPlayerEnabled: SettingValueBoolean;
  streamFirstChunkSeconds: SettingValueNumber;
  streamBitrate: SettingValue;
  streamChunkSeconds: SettingValueNumber;
  streamSlots: SettingValueNumber;
  streamHoldsPerWorker: SettingValueNumber;
  audioEncoderCompressionLevel: SettingValue;
  audioReplacementSoundEnabled: SettingValueBoolean;
  audioMp3StreamCopyEnabled: SettingValueBoolean;
  audioNormalizeEnabled: SettingValueBoolean;
  audioNormalizeIntensity: SettingValue;
  skipFlacCompression: SettingValueBoolean;
  transcribeRawApiChunks: SettingValueBoolean;
  maxArtworkBytes: SettingValueNumber;
  maxRssBytes: SettingValueNumber;
  maxAudioDownloadMb: SettingValueNumber;
  localUploadMaxMb: SettingValueNumber;
  adDetectionParallelWindows: SettingValueNumber;
  adReviewerParallelAds: SettingValueNumber;
  reviewerAudioEnabled?: SettingValueBoolean;
  reviewerAudioPaddingSeconds?: SettingValueRange;
  reviewerAudioProbe?: ReviewerAudioProbe;
  localModelIdleUnloadSeconds: SettingValueNumber;
  transcribeMaxChunkSeconds: SettingValueNumber;
  transcribeConcurrentChunks: SettingValueNumber;
  parakeetCpuWorkers: SettingValueRange;
  parakeetQuantization: SettingValue;
  parakeetQuantizationApplies: boolean;
  whisperCpuThreads: SettingValueRange;
  whisperCpuThreadsApplies: boolean;
  gpuTranscribeMaxConcurrent: SettingValueRange;
  gpuTranscribeMaxConcurrentApplies: boolean;
  tailRetranscribeMinSeconds: SettingValueRange;
  tailRetranscribeMaxSeconds: SettingValueRange;
  parakeetCpuWorkersApplies: boolean;
  transcribeChunkOverlapSeconds: SettingValueNumber;
  whisperApiTimeoutSeconds: SettingValueNumber;
  whisperPoolEnabled: SettingValueBoolean;
  whisperPoolMaxRequests: SettingValueNumber;
  whisperPoolMaxEpisodes: SettingValueNumber;
  fingerprintEnabled: SettingValueBoolean;
  fingerprintMatchStrictness: SettingValueRange;
  fingerprintMinCoverage: SettingValueRange;
  fingerprintGapToleranceS: SettingValueRange;
  fingerprintMinAdLengthS: SettingValueRange;
  audioCueDetectionEnabled: SettingValueBoolean;
  audioCueFreqMinHz: SettingValueNumber;
  audioCueFreqMaxHz: SettingValueNumber;
  audioCueProminenceDb: SettingValueNumber;
  audioCueMinConfidence: SettingValueNumber;
  audioCueCreateFromPairs: SettingValueBoolean;
  audioCueCutMatches: SettingValueBoolean;
  audioCueTemplateScore: SettingValueNumber;
  audioCueFormantAttenDb: SettingValueNumber;
  audioCueSnapConfidence: SettingValueNumber;
  audioCueSnapLeadSeconds: SettingValueNumber;
  audioCueSnapLagSeconds: SettingValueNumber;
  audioCueBlockReachSeconds: SettingValueNumber;
  audioCueCaptureMinSeconds: SettingValueNumber;
  audioCueCaptureMaxSeconds: SettingValueNumber;
  audioCueCaptureMaxIntroSeconds: SettingValueNumber;
  audioCueCaptureMaxOutroSeconds: SettingValueNumber;
  audioCuePairConfidence: SettingValueNumber;
  audioCuePairMinBreakSeconds: SettingValueNumber;
  audioCuePairMaxBreakSeconds: SettingValueNumber;
  audioCuePairMaxBreakFraction: SettingValueNumber;
  silenceSnapNoiseDb: SettingValueNumber;
  silenceSnapMinDurationSeconds: SettingValueNumber;
  silenceSnapMaxDistanceSeconds: SettingValueNumber;
  minContentBetweenAdsSeconds: SettingValueNumber;
  adDetectionExcludeStartSeconds: SettingValueNumber;
  maxAdDurationSeconds: SettingValueNumber;
  maxAdDurationConfirmedSeconds: SettingValueNumber;
  maxLlmWindowAdSeconds: SettingValueNumber;
  maxUncorroboratedCutShare: SettingValueNumber;
  positionalPriorEnabled: SettingValueBoolean;
  verificationMissHoldMinConfidence: SettingValueNumber;
  verificationMissAutocutMinConfidence: SettingValueNumber;
  learningMinConfidence: SettingValueNumber;
  learningMinConfidenceLong: SettingValueNumber;
  learningMinPatternDuration: SettingValueNumber;
  learningMaxPatternDuration: SettingValueNumber;
  differentialMeasuredCorrMax: SettingValueNumber;
  differentialHoldMinSeconds: SettingValueNumber;
  heldWidenSeconds: SettingValueNumber;
  cutEdgePauseDropDb: SettingValueNumber;
  cutEdgeCrossfadeMs: SettingValueNumber;
  // Deprecated: derived from segmentOverrideActions.inserted_ad.
  daiDifferentialOverridesKeep?: SettingValueBoolean;
  spliceVetoEnabled: SettingValueBoolean;
  audioAnalysisEnabled: SettingValueBoolean;
  spliceEvidenceEnabled: SettingValueBoolean;
  vadGapCutSpeechlessAdjacent: SettingValueBoolean;
  vttTranscriptsEnabled: SettingValueBoolean;
  chaptersEnabled: SettingValueBoolean;
  chaptersMode: SettingValue;
  dateFormat?: SettingValue;
  timeFormat?: SettingValue;
  weekStart?: SettingValue;
  reasoningFallbackLevel: SettingValue;
  chaptersInNotes: SettingValueBoolean;
  reviewLinksInNotes: SettingValueBoolean;
  processingSummaryInNotes: SettingValueBoolean;
  usePublisherAssets: SettingValueBoolean;
  skipSecondPass: SettingValueBoolean;
  transcriptDifferentialEnabled: SettingValueBoolean;
  differentialFetchMode: SettingValue;
  adChaptersIncludeHeld: SettingValueBoolean;
  adChapterTitleFormat: SettingValue;
  adChapterHeldTitleFormat: SettingValue;
  adChapterResumeTitle: SettingValue;
  adChapterMinConfidence: SettingValueNumber;
  chaptersModel: SettingValue;
  chaptersProvider: SettingValue;
  minCutConfidence: SettingValueNumber;
  volumeThresholdDb: SettingValueRange;
  transitionThresholdDb: SettingValueRange;
  adDetectionMaxFailedWindowRatio: SettingValueRange;
  reviewerCalibrationOnChange: SettingValueBoolean;
  whisperBackend: SettingValue;
  whisperApiBaseUrl: SettingValue;
  whisperApiModel: SettingValue;
  whisperLanguage: SettingValue;
  whisperComputeType: SettingValue;
  whisperDevice: SettingValue;
  whisperDeviceCudaAvailable: boolean;
  // False on installs without the faster-whisper, Parakeet or MLX Whisper packages; PUT refuses that backend.
  whisperLocalAvailable: boolean;
  whisperParakeetAvailable: boolean;
  whisperMlxAvailable: boolean;
  llmProvider: SettingValue;
  // False when the primary provider is None; the UI reads this, never the provider string.
  llmEnabled: boolean;
  omitTemperature: SettingValueBoolean;
  preciseCutEdges?: SettingValueBoolean;
  llmJsonSchemaEnabled: SettingValueBoolean;
  openaiBaseUrl: SettingValue;
  systemoneBaseUrl: SettingValue;
  typesafeApiKeyConfigured: boolean;
  systemoneApiKeyConfigured: boolean;
  systemOneTunables: SystemOneProfiles;
  systemOneTunablesIsDefault: SystemOneProfileDefaults;
  systemOneTunableDefaults: SystemOneProfiles;
  // Optional second provider config; stage/reviewer settings can route to
  // it via the 'secondary' slot (see ProviderSlot above).
  secondaryProviderEnabled: SettingValueBoolean;
  secondaryProvider: SettingValue;
  secondaryProviderBaseUrl: SettingValue;
  secondaryProviderApiKeyConfigured: boolean;
  // Manual per-provider request-rate limits (#747); 0 = unlimited.
  providerRequestsPerMin: SettingValueNumber;
  providerRequestsPerDay: SettingValueNumber;
  providerRequestsPerDayResetTimezone: SettingValue;
  secondaryProviderRequestsPerMin: SettingValueNumber;
  secondaryProviderRequestsPerDay: SettingValueNumber;
  secondaryProviderRequestsPerDayResetTimezone: SettingValue;
  providerTokensPerMin: SettingValueNumber;
  secondaryProviderTokensPerMin: SettingValueNumber;
  // Provider failover (#806): a dedicated LLM/Whisper account traffic moves
  // to when the primary is down, distinct from the secondary slot above.
  failoverLlmEnabled: SettingValueBoolean;
  failoverLlmProvider: SettingValue;
  failoverLlmBaseUrl: SettingValue;
  failoverLlmTimeoutSeconds: SettingValueNumberOrNull;
  failoverLlmMaxRetries: SettingValueNumberOrNull;
  failoverLlmDetectionModel: SettingValue;
  failoverLlmReviewModel: SettingValue;
  failoverLlmVerificationModel: SettingValue;
  failoverLlmChaptersModel: SettingValue;
  failoverLlmApiKeyConfigured: boolean;
  failoverWhisperEnabled: SettingValueBoolean;
  failoverWhisperBackend: SettingValue;
  failoverWhisperModel: SettingValue;
  failoverWhisperApiBaseUrl: SettingValue;
  failoverWhisperApiModel: SettingValue;
  failoverWhisperApiTimeoutSeconds: SettingValueNumber;
  failoverWhisperMaxAttempts: SettingValueNumberOrNull;
  failoverWhisperLanguage: SettingValue;
  failoverWhisperApiKeyConfigured: boolean;
  secondaryProviderHeaderNames?: string[];
  failoverLlmHeaderNames?: string[];
  failoverWhisperHeaderNames?: string[];
  whisperHeaderNames?: string[];
  failoverProbeIntervalMinutes: SettingValueNumber;
  failoverRecoveryProbes: SettingValueNumber;
  // Blank per-provider overrides fall back to the provider type's default
  // (see providerDefaults() in LLMProviderSection.tsx).
  providerATimeoutSeconds: SettingValueNumberOrNull;
  providerAMaxRetries: SettingValueNumberOrNull;
  providerBTimeoutSeconds: SettingValueNumberOrNull;
  providerBMaxRetries: SettingValueNumberOrNull;
  whisperMaxAttempts: SettingValueNumber;
  pricingSourceMode: SettingValue;
  modelPricingOverrides: { value: ModelPricingOverrides; isDefault: boolean };
  apiKeyConfigured: boolean;
  podcastIndexApiKeyConfigured: boolean;
  youtubeEnabled: SettingValueBoolean;
  youtubeApiKeyConfigured: boolean;
  podcastSearchProvider: SettingValue;
  // Whether podcastSearchProvider's resolved value can actually run search.
  podcastSearchReady: boolean;
  openrouterBaseUrl: string;
  retentionDays: number;
  stageTunables: StageTunables;
  stageTunableDefaults: Record<keyof StageTunables, number | string | null>;
  defaults: {
    systemPrompt: string;
    verificationPrompt: string;
    reviewPrompt: string;
    resurrectPrompt: string;
    chapterPrompt: string;
    enableAdReview: boolean;
    reviewModel: string;
    reviewProvider: string;
    reviewMaxBoundaryShift: number;
    claudeModel: string;
    verificationModel: string;
    whisperModel: string;
    autoProcessEnabled: boolean;
    autoProcessMaxAgeHours: number;
    feedAddBackfillCount: number;
    maxFeedEpisodes: number;
    podpingEnabled: boolean;
    rssRefreshIntervalMinutes: number;
    adaptiveRefreshEnabled: boolean;
    adaptiveRefreshMaxMinutes: number;
    dormantFeedDays: number;
    segmentCategoryActions: Record<SegmentCategory, SegmentAction>;
    segmentOverrideActions?: Record<SegmentOverrideKey, SegmentOverrideAction>;
    onlyExposeProcessedDefault: boolean;
    requireManualApprovalDefault?: boolean;
    whatsNewOnUpgrade?: boolean;
    detectShowSegments: boolean;
    snipShortAsks?: boolean;
    holdForReview?: boolean;
    textRecurrenceHints: boolean;
    adAddressingMode: string;
    processNewEpisodesFirst: boolean;
    seedSponsorsDetection: boolean;
    seedSponsorsVerification: boolean;
    seedSponsorsReviewer: boolean;
    seedSponsorsResurrect: boolean;
    artworkWatermarkEnabled: boolean;
    allowPublicProcessing: boolean;
    artworkBadgePosition: string;
    lowAdYieldAction: string;
    reprocessCorrectionsPolicy?: string;
    feedAuthEnabled: boolean;
    vttTranscriptsEnabled: boolean;
    chaptersEnabled: boolean;
    chaptersMode: string;
    dateFormat?: string;
    timeFormat?: string;
    weekStart?: string;
    reasoningFallbackLevel: string;
    skipSecondPass: boolean;
    transcriptDifferentialEnabled: boolean;
    differentialFetchMode: string;
    adChaptersIncludeHeld: boolean;
    adChapterTitleFormat: string;
    adChapterHeldTitleFormat: string;
    adChapterResumeTitle: string;
    adChapterMinConfidence: number;
    chaptersModel: string;
    minCutConfidence: number;
    volumeThresholdDb: number;
    transitionThresholdDb: number;
    adDetectionMaxFailedWindowRatio: number;
    reviewerCalibrationOnChange: boolean;
    llmProvider: LlmProvider;
    omitTemperature: boolean;
    preciseCutEdges?: boolean;
    llmJsonSchemaEnabled: boolean;
    openaiBaseUrl: string;
    pricingSourceMode: string;
    openrouterBaseUrl: string;
    whisperBackend: WhisperBackend;
    whisperApiBaseUrl: string;
    whisperApiModel: string;
    whisperLanguage: string;
    whisperComputeType: string;
    whisperDevice: string;
    audioBitrate: string;
    streamFirstChunkSeconds: number;
    streamJitEnabled: boolean;
    streamFollowupEnabled: boolean;
    episodeStreamPlayerEnabled: boolean;
    streamBitrate: string;
    streamChunkSeconds: number;
    streamSlots: number;
    streamHoldsPerWorker: number;
    audioEncoderCompressionLevel: string;
    audioReplacementSoundEnabled: boolean;
    audioMp3StreamCopyEnabled: boolean;
    audioNormalizeEnabled: boolean;
    audioNormalizeIntensity: string;
    skipFlacCompression: boolean;
    transcribeRawApiChunks: boolean;
    maxArtworkBytes: number;
    maxRssBytes: number;
    maxAudioDownloadMb: number;
    localUploadMaxMb: number;
    providerRequestsPerMin: number;
    providerRequestsPerDay: number;
    providerRequestsPerDayResetTimezone: string;
    secondaryProviderRequestsPerMin: number;
    secondaryProviderRequestsPerDay: number;
    secondaryProviderRequestsPerDayResetTimezone: string;
    providerTokensPerMin: number;
    secondaryProviderTokensPerMin: number;
    adDetectionParallelWindows: number;
    adReviewerParallelAds: number;
    localModelIdleUnloadSeconds: number;
    transcribeMaxChunkSeconds: number;
    transcribeConcurrentChunks: number;
    parakeetCpuWorkers: number;
    parakeetQuantization: string;
    whisperCpuThreads: number;
    gpuTranscribeMaxConcurrent: number;
    tailRetranscribeMinSeconds: number;
    tailRetranscribeMaxSeconds: number;
    transcribeChunkOverlapSeconds: number;
    whisperApiTimeoutSeconds: number;
    whisperMaxAttempts: number;
    whisperPoolEnabled: boolean;
    whisperPoolMaxRequests: number;
    whisperPoolMaxEpisodes: number;
    failoverWhisperBackend: WhisperBackend;
    failoverWhisperApiModel: string;
    failoverProbeIntervalMinutes: number;
    failoverRecoveryProbes: number;
    fingerprintEnabled: boolean;
    fingerprintMatchStrictness: number;
    fingerprintMinCoverage: number;
    fingerprintGapToleranceS: number;
    fingerprintMinAdLengthS: number;
    audioCueDetectionEnabled: boolean;
    audioCueFreqMinHz: number;
    audioCueFreqMaxHz: number;
    audioCueProminenceDb: number;
    audioCueMinConfidence: number;
    audioCueCreateFromPairs: boolean;
    audioCueCutMatches: boolean;
    audioCueTemplateScore: number;
    audioCueFormantAttenDb: number;
    audioCueSnapConfidence: number;
    audioCueSnapLeadSeconds: number;
    audioCueSnapLagSeconds: number;
    audioCueBlockReachSeconds: number;
    audioCueCaptureMinSeconds: number;
    audioCueCaptureMaxSeconds: number;
    audioCueCaptureMaxIntroSeconds: number;
    audioCueCaptureMaxOutroSeconds: number;
    audioCuePairConfidence: number;
    audioCuePairMinBreakSeconds: number;
    audioCuePairMaxBreakSeconds: number;
    audioCuePairMaxBreakFraction: number;
    silenceSnapNoiseDb: number;
    silenceSnapMinDurationSeconds: number;
    silenceSnapMaxDistanceSeconds: number;
    minContentBetweenAdsSeconds: number;
    adDetectionExcludeStartSeconds: number;
    maxAdDurationSeconds: number;
    maxAdDurationConfirmedSeconds: number;
    maxLlmWindowAdSeconds: number;
    maxUncorroboratedCutShare: number;
    positionalPriorEnabled: boolean;
    verificationMissHoldMinConfidence: number;
    verificationMissAutocutMinConfidence: number;
    learningMinConfidence: number;
    learningMinConfidenceLong: number;
    learningMinPatternDuration: number;
    learningMaxPatternDuration: number;
    differentialMeasuredCorrMax: number;
    differentialHoldMinSeconds: number;
    heldWidenSeconds: number;
    cutEdgePauseDropDb: number;
    cutEdgeCrossfadeMs: number;
    spliceVetoEnabled: boolean;
    audioAnalysisEnabled: boolean;
    spliceEvidenceEnabled: boolean;
    vadGapCutSpeechlessAdjacent: boolean;
  };
}

// What to do with runs still bound to the old provider account when a save
// changes a slot's endpoint.
export type AffectedRunsAction = 'requeue' | 'cancel';

export interface UpdateSettingsPayload {
  // Sent only as 'cancel', with the ids of the runs the dialogs listed where the operator chose Cancel.
  // Every other stranded run is requeued, the server default.
  affectedRunsAction?: AffectedRunsAction;
  affectedRunsCancelIds?: string[];
  systemPrompt?: string;
  verificationPrompt?: string;
  reviewPrompt?: string;
  resurrectPrompt?: string;
  chapterPrompt?: string;
  patternCleanupPrompt?: string;
  systemPromptOverride?: string;
  verificationPromptOverride?: string;
  reviewPromptOverride?: string;
  resurrectPromptOverride?: string;
  chapterPromptOverride?: string;
  enableAdReview?: boolean;
  reviewModel?: string;
  reviewProvider?: string;
  reviewMaxBoundaryShift?: number;
  claudeModel?: string;
  verificationModel?: string;
  detectionProvider?: string;
  verificationProvider?: string;
  whisperModel?: string;
  autoProcessEnabled?: boolean;
  autoProcessMaxAgeHours?: number;
  feedAddBackfillCount?: number;
  maxFeedEpisodes?: number;
  podpingEnabled?: boolean;
  rssRefreshIntervalMinutes?: number;
  adaptiveRefreshEnabled?: boolean;
  adaptiveRefreshMaxMinutes?: number;
  dormantFeedDays?: number;
  queueManualBoost?: number;
  queueFreshBoost?: number;
  queueBulkBoost?: number;
  queueOrder?: QueueOrder;
  reprocessCorrectionsPolicy?: ReprocessCorrectionsPolicy;
  // Partial map: only the categories being changed need to be present. The
  // backend merges this over the stored global map (unlike the per-feed
  // PATCH, which replaces the stored map outright).
  segmentCategoryActions?: Partial<Record<SegmentCategory, SegmentAction>>;
  // Partial map of override rows, merged over the stored global rows.
  segmentOverrideActions?: Partial<Record<SegmentOverrideKey, SegmentOverrideAction>>;
  onlyExposeProcessedDefault?: boolean;
  feedItunesBlock?: boolean;
  requireManualApprovalDefault?: boolean;
  preciseCutEdges?: boolean;
  whatsNewOnUpgrade?: boolean;
  detectShowSegments?: boolean;
  snipShortAsks?: boolean;
  holdForReview?: boolean;
  textRecurrenceHints?: boolean;
  adAddressingMode?: string;
  processNewEpisodesFirst?: boolean;
  seedSponsorsDetection?: boolean;
  seedSponsorsVerification?: boolean;
  seedSponsorsReviewer?: boolean;
  seedSponsorsResurrect?: boolean;
  artworkWatermarkEnabled?: boolean;
  allowPublicProcessing?: boolean;
  artworkBadgePosition?: string;
  lowAdYieldAction?: LowAdYieldAction;
  episodeLogRetentionDays?: number;
  episodeLogLevel?: EpisodeLogLevel;
  downloadUserAgent?: string;
  feedUserAgent?: string;
  logDownloadQuery?: boolean;
  feedAuthEnabled?: boolean;
  downloadHistoryEnabled?: boolean;
  downloadGeoLookupEnabled?: boolean;
  downloadHistoryRetentionDays?: number;
  jitBlockedUserAgents?: string[];
  sessionLifetimeHours?: number;
  sessionRememberDays?: number;
  audioBitrate?: string;
  streamFirstChunkSeconds?: number;
  streamJitEnabled?: boolean | null;
  streamFollowupEnabled?: boolean | null;
  episodeStreamPlayerEnabled?: boolean | null;
  streamBitrate?: string;
  streamChunkSeconds?: number;
  streamSlots?: number;
  streamHoldsPerWorker?: number;
  audioEncoderCompressionLevel?: string;
  audioReplacementSoundEnabled?: boolean | null;
  audioMp3StreamCopyEnabled?: boolean | null;
  audioNormalizeEnabled?: boolean;
  audioNormalizeIntensity?: string;
  skipFlacCompression?: boolean;
  transcribeRawApiChunks?: boolean;
  maxArtworkBytes?: number;
  maxRssBytes?: number;
  maxAudioDownloadMb?: number;
  localUploadMaxMb?: number;
  adDetectionParallelWindows?: number;
  adReviewerParallelAds?: number;
  reviewerAudioEnabled?: boolean;
  reviewerAudioPaddingSeconds?: number;
  localModelIdleUnloadSeconds?: number;
  transcribeMaxChunkSeconds?: number;
  transcribeConcurrentChunks?: number;
  parakeetCpuWorkers?: number;
  parakeetQuantization?: string;
  whisperCpuThreads?: number;
  gpuTranscribeMaxConcurrent?: number;
  tailRetranscribeMinSeconds?: number;
  tailRetranscribeMaxSeconds?: number;
  transcribeChunkOverlapSeconds?: number;
  whisperApiTimeoutSeconds?: number;
  whisperPoolEnabled?: boolean;
  whisperPoolMaxRequests?: number;
  whisperPoolMaxEpisodes?: number;
  fingerprintEnabled?: boolean;
  fingerprintMatchStrictness?: number;
  fingerprintMinCoverage?: number;
  fingerprintGapToleranceS?: number;
  fingerprintMinAdLengthS?: number;
  audioCueDetectionEnabled?: boolean;
  audioCueFreqMinHz?: number;
  audioCueFreqMaxHz?: number;
  audioCueProminenceDb?: number;
  audioCueMinConfidence?: number;
  audioCueCreateFromPairs?: boolean;
  audioCueCutMatches?: boolean;
  audioCueTemplateScore?: number;
  audioCueFormantAttenDb?: number;
  audioCueSnapConfidence?: number;
  audioCueSnapLeadSeconds?: number;
  audioCueSnapLagSeconds?: number;
  audioCueBlockReachSeconds?: number;
  audioCueCaptureMinSeconds?: number;
  audioCueCaptureMaxSeconds?: number;
  audioCueCaptureMaxIntroSeconds?: number;
  audioCueCaptureMaxOutroSeconds?: number;
  audioCuePairConfidence?: number;
  audioCuePairMinBreakSeconds?: number;
  audioCuePairMaxBreakSeconds?: number;
  audioCuePairMaxBreakFraction?: number;
  silenceSnapNoiseDb?: number;
  silenceSnapMinDurationSeconds?: number;
  silenceSnapMaxDistanceSeconds?: number;
  minContentBetweenAdsSeconds?: number;
  adDetectionExcludeStartSeconds?: number;
  maxAdDurationSeconds?: number;
  maxAdDurationConfirmedSeconds?: number;
  maxLlmWindowAdSeconds?: number;
  maxUncorroboratedCutShare?: number;
  positionalPriorEnabled?: boolean;
  verificationMissHoldMinConfidence?: number;
  verificationMissAutocutMinConfidence?: number;
  learningMinConfidence?: number;
  learningMinConfidenceLong?: number;
  learningMinPatternDuration?: number;
  learningMaxPatternDuration?: number;
  differentialMeasuredCorrMax?: number;
  differentialHoldMinSeconds?: number;
  heldWidenSeconds?: number;
  cutEdgePauseDropDb?: number;
  cutEdgeCrossfadeMs?: number;
  spliceVetoEnabled?: boolean;
  audioAnalysisEnabled?: boolean;
  spliceEvidenceEnabled?: boolean;
  vadGapCutSpeechlessAdjacent?: boolean;
  vttTranscriptsEnabled?: boolean;
  chaptersEnabled?: boolean;
  chaptersMode?: 'auto' | 'generate' | 'off';
  dateFormat?: 'auto' | 'mdy' | 'dmy' | 'iso';
  timeFormat?: 'auto' | '12h' | '24h';
  weekStart?: 'auto' | 'sunday' | 'monday' | 'saturday' | 'friday';
  reasoningFallbackLevel?: 'auto' | 'low' | 'none';
  chaptersInNotes?: boolean;
  reviewLinksInNotes?: boolean;
  processingSummaryInNotes?: boolean;
  usePublisherAssets?: boolean;
  skipSecondPass?: boolean;
  transcriptDifferentialEnabled?: boolean;
  differentialFetchMode?: 'auto' | 'on' | 'off';
  adChaptersIncludeHeld?: boolean;
  adChapterTitleFormat?: string;
  adChapterHeldTitleFormat?: string;
  adChapterResumeTitle?: string;
  adChapterMinConfidence?: number;
  chaptersModel?: string;
  chaptersProvider?: string;
  minCutConfidence?: number;
  volumeThresholdDb?: number;
  transitionThresholdDb?: number;
  adDetectionMaxFailedWindowRatio?: number;
  reviewerCalibrationOnChange?: boolean;
  llmProvider?: LlmProvider;
  openaiBaseUrl?: string;
  systemoneBaseUrl?: string;
  typesafeApiKey?: string | null;
  systemoneApiKey?: string | null;
  systemOneTunables?: Partial<Record<SystemOneCredentialSlot, Partial<Record<SystemOneProvider, Partial<SystemOneProfile> | null>>>>;
  secondaryProviderEnabled?: boolean;
  secondaryProvider?: LlmProvider | '';
  secondaryProviderBaseUrl?: string;
  secondaryProviderApiKey?: string;
  providerRequestsPerMin?: number;
  providerRequestsPerDay?: number;
  providerRequestsPerDayResetTimezone?: string;
  secondaryProviderRequestsPerMin?: number;
  secondaryProviderRequestsPerDay?: number;
  secondaryProviderRequestsPerDayResetTimezone?: string;
  providerTokensPerMin?: number;
  secondaryProviderTokensPerMin?: number;
  // Provider failover (#806).
  failoverLlmEnabled?: boolean;
  failoverLlmProvider?: LlmProvider | '';
  failoverLlmBaseUrl?: string;
  failoverLlmTimeoutSeconds?: number | null;
  failoverLlmMaxRetries?: number | null;
  failoverLlmDetectionModel?: string;
  failoverLlmReviewModel?: string;
  failoverLlmVerificationModel?: string;
  failoverLlmChaptersModel?: string;
  failoverLlmApiKey?: string;
  secondaryProviderHeaders?: Record<string, string | null>;
  failoverLlmHeaders?: Record<string, string | null>;
  failoverWhisperHeaders?: Record<string, string | null>;
  whisperHeaders?: Record<string, string | null>;
  failoverWhisperEnabled?: boolean;
  failoverWhisperBackend?: WhisperBackend;
  failoverWhisperModel?: string;
  failoverWhisperApiBaseUrl?: string;
  failoverWhisperApiKey?: string;
  failoverWhisperApiModel?: string;
  failoverWhisperApiTimeoutSeconds?: number;
  failoverWhisperMaxAttempts?: number | null;
  failoverWhisperLanguage?: string;
  failoverProbeIntervalMinutes?: number;
  failoverRecoveryProbes?: number;
  providerATimeoutSeconds?: number | null;
  providerAMaxRetries?: number | null;
  providerBTimeoutSeconds?: number | null;
  providerBMaxRetries?: number | null;
  whisperMaxAttempts?: number;
  pricingSourceMode?: string;
  modelPricingOverrides?: Record<string, ModelPricingOverride | null>;
  whisperBackend?: WhisperBackend;
  whisperApiBaseUrl?: string;
  whisperApiKey?: string;
  whisperApiModel?: string;
  whisperLanguage?: string;
  whisperComputeType?: string;
  whisperDevice?: string;
  podcastIndexApiKey?: string;
  podcastIndexApiSecret?: string;
  podcastSearchProvider?: string;
  // Per-stage LLM tunables. Null clears the stored value (returns to default).
  detectionTemperature?: number | null;
  detectionMaxTokens?: number | null;
  detectionReasoningBudget?: number | null;
  detectionReasoningLevel?: ReasoningLevel | null;
  verificationTemperature?: number | null;
  verificationMaxTokens?: number | null;
  verificationReasoningBudget?: number | null;
  verificationReasoningLevel?: ReasoningLevel | null;
  reviewerTemperature?: number | null;
  reviewerMaxTokens?: number | null;
  reviewerReasoningBudget?: number | null;
  reviewerReasoningLevel?: ReasoningLevel | null;
  chapterBoundaryTemperature?: number | null;
  chapterBoundaryMaxTokens?: number | null;
  chapterBoundaryReasoningBudget?: number | null;
  chapterBoundaryReasoningLevel?: ReasoningLevel | null;
  chapterTargetSeconds?: number | null;
  chapterWindowSeconds?: number | null;
  chapterMaxBoundaries?: number | null;
  chapterMinDurationSeconds?: number | null;
  chapterTitleTemperature?: number | null;
  chapterTitleMaxTokens?: number | null;
  chapterTitleReasoningBudget?: number | null;
  chapterTitleReasoningLevel?: ReasoningLevel | null;
  ollamaNumCtx?: number | null;
  windowSizeSeconds?: number | null;
  windowOverlapSeconds?: number | null;
  omitTemperature?: boolean;
  llmJsonSchemaEnabled?: boolean;
}

export type ReasoningLevel = 'none' | 'low' | 'medium' | 'high';

export interface StageTunableEntry<T = number | string | null> {
  value: T;
  isDefault: boolean;
  envOverride: string | null;
}

export interface StageTunables {
  detectionTemperature: StageTunableEntry<number | null>;
  detectionMaxTokens: StageTunableEntry<number | null>;
  detectionReasoningBudget: StageTunableEntry<number | null>;
  detectionReasoningLevel: StageTunableEntry<ReasoningLevel | null>;
  verificationTemperature: StageTunableEntry<number | null>;
  verificationMaxTokens: StageTunableEntry<number | null>;
  verificationReasoningBudget: StageTunableEntry<number | null>;
  verificationReasoningLevel: StageTunableEntry<ReasoningLevel | null>;
  reviewerTemperature: StageTunableEntry<number | null>;
  reviewerMaxTokens: StageTunableEntry<number | null>;
  reviewerReasoningBudget: StageTunableEntry<number | null>;
  reviewerReasoningLevel: StageTunableEntry<ReasoningLevel | null>;
  chapterBoundaryTemperature: StageTunableEntry<number | null>;
  chapterBoundaryMaxTokens: StageTunableEntry<number | null>;
  chapterBoundaryReasoningBudget: StageTunableEntry<number | null>;
  chapterBoundaryReasoningLevel: StageTunableEntry<ReasoningLevel | null>;
  chapterTargetSeconds: StageTunableEntry<number | null>;
  chapterWindowSeconds: StageTunableEntry<number | null>;
  chapterMaxBoundaries: StageTunableEntry<number | null>;
  chapterMinDurationSeconds: StageTunableEntry<number | null>;
  chapterTitleTemperature: StageTunableEntry<number | null>;
  chapterTitleMaxTokens: StageTunableEntry<number | null>;
  chapterTitleReasoningBudget: StageTunableEntry<number | null>;
  chapterTitleReasoningLevel: StageTunableEntry<ReasoningLevel | null>;
  ollamaNumCtx: StageTunableEntry<number | null>;
  windowSizeSeconds: StageTunableEntry<number | null>;
  windowOverlapSeconds: StageTunableEntry<number | null>;
}

export interface ClaudeModel {
  id: string;
  name: string;
  inputCostPerMtok?: number;
  outputCostPerMtok?: number;
  cacheReadCostPerMtok?: number | null;
  pricingSource?: string;
}

export interface WhisperModel {
  id: string;
  name: string;
  vram: string;
  speed: string;
  quality: string;
}

export interface PodpingCheck {
  checkId: string | null;
  status: 'idle' | 'pending' | 'running' | 'completed' | 'error';
  requestedAt: string | null;
  startedAt: string | null;
  completedAt: string | null;
  message?: string | null;
  healthyNodes?: number | null;
  totalNodes?: number | null;
}

// AdSieve pattern server state; null while consent is unset or neither.
interface PatternServerStatus {
  mode: 'receive' | 'contribute';
  reachable: boolean | null;
  reachableDetail?: string | null;
  checkedAt: string | null;
  lastSuccessAt: string | null;
  lastChanged: number | null;
  holdUntil: string | null;
  holdSince: string | null;
  outboxCount: number;
  contractCompatible: boolean | null;
  writesPaused: boolean;
}

// GET /system/status `llm`: recorded state only. The breaker is the answering worker's; lastCall is shared.
export interface LlmStatus {
  configured: boolean;
  provider: string | null;
  model: string | null;
  breaker: { state: 'closed' | 'open' | 'half_open'; retryAfterSeconds: number | null } | null;
  lastCall: { at: string; outcome: 'success' | 'failure'; provider: string; model: string; errorClass: string | null } | null;
  reviewer: { enabled: boolean; canRun: boolean; recommended: boolean };
}

export interface SystemStatus {
  status: string;
  version: string;
  uptime: number;
  feeds: {
    total: number;
  };
  episodes: {
    total: number;
    byStatus: Record<string, number>;
  };
  storage: {
    usedMb: number;
    fileCount: number;
  };
  settings: {
    retentionDays: number;
    whisperModel: string;
    whisperDevice: string;
    baseUrl: string;
    baseUrlSource?: 'env' | 'saved' | 'app' | 'default';
  };
  stats: {
    totalTimeSaved: number;
    totalInputTokens: number;
    totalOutputTokens: number;
    totalLlmCost: number;
  };
  patternServer?: PatternServerStatus | null;
  culvert?: { enabled: boolean; status: CulvertStatus };
  transcriber?: {
    available: boolean;
    backend: WhisperBackend;
    // Local backend only; the remote one reports probe state instead.
    device?: string | null;
    // Local backend only: set when the local Whisper packages are missing.
    reason?: string;
    lastOutcome?: {
      status?: string;
      backend?: string;
      device?: string;
      observedAt?: string;
    } | null;
    probed?: boolean;
    instanceCount?: number;
  };
  podping?: {
    listenerEnabled: boolean;
    allNodesDown: boolean;
    degradedSince: string | null;
    check?: PodpingCheck;
    nodes: {
      node: string;
      selected?: boolean;
      active?: boolean;
      consecutiveFailures: number;
      lastFailureReason: string | null;
      lastSuccessAt: string | null;
      nextRetryAt: string | null;
      httpStatus?: number | null;
      outcome?: 'healthy' | 'http_error' | 'invalid_response' | 'unreachable' | null;
    }[];
  };
  feedRefresh?: {
    outageDegraded: boolean;
    outageAffectedCount: number;
    lastSuccessfulRefreshAt: string | null;
    nextRetryAt: string | null;
  };
  failover?: Pick<FailoverOverview, 'targets' | 'probes'>;
  llm?: LlmStatus;
  security?: {
    cryptoReady: boolean;
    plaintextSecretsCount: number;
  };
  database?: {
    journalMode: string;
    synchronous: number;
    busyTimeoutMs: number;
    pageSizeBytes: number;
    pageCount: number;
    freelistPages: number;
    walAutocheckpointPages: number;
    databaseBytes: number;
    walBytes: number;
    shmBytes: number;
    instrumentation: {
      scope: string;
      processId: number;
      slowStatements: number;
      slowCommits: number;
      failedCommits: number;
      longTransactions: number;
      lastCommitMs: number;
      maxCommitMs: number;
    };
  };
}

export interface Sponsor {
  id: number;
  name: string;
  aliases: string[];
  category: string | null;
  segment_category: SegmentCategory | null;
  common_ctas: string[];
  is_active: boolean;
  pattern_count: number;
  last_matched_at: string | null;
  created_at: string;
}

export type NormalizationCategory = 'sponsor' | 'url' | 'number' | 'phrase';

export interface SponsorNormalization {
  id: number;
  terms: string;
  canonical: string;
  category: NormalizationCategory;
  is_active: boolean;
  created_at: string;
}

export interface ProcessingHistoryEntry {
  id: number;
  podcastId: number;
  podcastSlug: string;
  podcastTitle: string;
  episodeId: string;
  episodeTitle: string;
  processedAt: string;
  processingDurationSeconds: number;
  status: 'completed' | 'failed';
  mode?: string | null;
  streamSpeed?: number | null;
  streamOutcome?: 'completed' | 'abandoned' | 'failed' | 'waiting' | null;
  adsDetected: number;
  errorMessage?: string;
  reprocessNumber: number;
  inputTokens?: number;
  outputTokens?: number;
  llmCost?: number;
  // Duration of the downloaded copy this run processed; null for runs
  // recorded before 2.53.0 (#519).
  downloadedDuration?: number | null;
  // MinusPod version that produced this run; null for runs recorded
  // before 2.78.4.
  appVersion?: string | null;
  // True when this run stored a pipeline log the run-log endpoint can serve.
  hasLog?: boolean;
}

export interface ProcessingHistoryResponse {
  history: ProcessingHistoryEntry[];
  total: number;
  page: number;
  limit: number;
  totalPages: number;
}

type DownloadGeoStatus = 'ok' | 'private' | 'failed' | 'unresolvable';

export interface DownloadHistoryEntry {
  id: number;
  episodeId: string;
  episodeTitle: string | null;
  podcastSlug: string;
  podcastTitle: string;
  clientIp: string;
  userAgent: string;
  subscriberLabel: string | null;
  subscriberKeyId: string | null;
  subscriberRevoked: boolean;
  userAgentBlocked: boolean;
  lastRequestLine: string | null;
  lastRequestHeaders: Record<string, string> | null;
  country: string | null;
  region: string | null;
  city: string | null;
  geoStatus: DownloadGeoStatus | null;
  firstSeenAt: string;
  lastSeenAt: string;
  requestCount: number;
}

export interface DownloadHistoryResponse {
  downloads: DownloadHistoryEntry[];
  total: number;
  page: number;
  limit: number;
}

export interface BulkActionResult {
  queued: number;
  skipped: number;
  freedMb: number;
  errors: string[];
  skippedEpisodes?: Array<{ episodeId: string; reason: string }>;
  // Authoritative state for the enqueued episodes; absent for 'delete'.
  jobState?: JobState;
}

export interface RetentionSettings {
  retentionDays: number;
  originalRetentionDays: number;
  enabled: boolean;
  // Never-fetched processed episodes are kept this many days (0 = off);
  // fetched ones stay fetchedRetentionGraceDays past their first fetch.
  unfetchedRetentionDays: number;
  fetchedRetentionGraceDays: number;
}

export interface ProcessingTimeouts {
  softTimeoutSeconds: number;
  hardTimeoutSeconds: number;
  defaults: {
    softTimeoutSeconds: number;
    hardTimeoutSeconds: number;
  };
  limits: {
    softMin: number;
    hardMax: number;
  };
}

export interface ProcessingHistoryStats {
  totalProcessed: number;
  completedCount: number;
  failedCount: number;
  totalAdsDetected: number;
  avgProcessingTimeSeconds: number;
  totalProcessingTime: number;
  totalInputTokens?: number;
  totalOutputTokens?: number;
  totalLlmCost?: number;
}

export interface DashboardStats {
  totalEpisodesProcessed: number;
  // Completed processing runs, including reprocesses of the same episode (#727).
  totalRuns: number;
  episodesWithTimeSaved: number;
  avgTimeSavedSeconds: number;
  minTimeSavedSeconds: number;
  maxTimeSavedSeconds: number;
  totalTimeSavedSeconds: number;
  avgAdsRemoved: number;
  minAdsRemoved: number;
  maxAdsRemoved: number;
  totalAdsRemoved: number;
  avgCostPerEpisode: number;
  minCostPerEpisode: number;
  maxCostPerEpisode: number;
  avgProcessingTimeSeconds: number;
  minProcessingTimeSeconds: number;
  maxProcessingTimeSeconds: number;
  avgEpisodeLengthSeconds: number;
  minEpisodeLengthSeconds: number;
  maxEpisodeLengthSeconds: number;
  totalInputTokens: number;
  totalOutputTokens: number;
  totalLlmCost: number;
  avgInputTokens: number;
  avgOutputTokens: number;
  // Audio cue detection experiment (#350); zero unless the experiment is enabled.
  avgAudioCuesDetected: number;
  minAudioCuesDetected: number;
  maxAudioCuesDetected: number;
  totalAudioCuesDetected: number;
}

export interface DayStats {
  day: string;
  dayIndex: number;
  count: number;
  avgAds: number;
}

export interface PodcastStats {
  podcastSlug: string;
  podcastTitle: string;
  episodeCount: number;
  // Completed processing runs, including reprocesses of the same episode (#727).
  runCount: number;
  totalAds: number;
  avgAds: number;
  avgEpisodeLengthSeconds: number;
  avgTimeSavedSeconds: number;
  totalCost: number;
  totalInputTokens: number;
  totalOutputTokens: number;
  avgTokensPerEpisode: number;
}

// Ad reviewer stats (issue #197). Empty (zero counts) when reviewer hasn't run.
export interface ReviewerStats {
  totalReviews: number;
  verdictCounts: {
    confirmed: number;
    adjust: number;
    reject: number;
    resurrect: number;
    inconclusive: number;
    failure: number;
  };
  pass1AdjustmentCount: number;
  pass2AdjustmentCount: number;
  avgBoundaryShiftSeconds: number;
  resurrectionCount: number;
  failureCount: number;
}

// Per-addressing-mode LLM contract compliance stats, from addressing_log.
// Always has both keys; a mode with no recorded runs is all zeros.
interface AddressingModeStats {
  runs: number;
  windowsJudged: number;
  windowsCompliant: number;
  compliancePct: number;
  // Yield sample. Recorded from 2.92.0 on; yieldRuns is its own
  // denominator and lags runs until history ages out.
  yieldRuns: number;
  adsProposed: number;
  adsKept: number;
  adsDroppedInvalidRef: number;
  adsDroppedOutOfWindow: number;
  adsDroppedTooLong: number;
  keptPct: number;
}

export interface AddressingStats {
  modes: {
    timestamps: AddressingModeStats;
    segment_ids: AddressingModeStats;
  };
}

// Paginated spend-by-(provider, model) row from GET /stats/model-usage.
// knownCostUsd is a decimal string; parse with parseFloat before formatting.
export interface ModelUsageStat {
  provider: string;
  model: string;
  calls: number;
  distinctEpisodes: number;
  inputTokens: number;
  outputTokens: number;
  cacheReadTokens: number;
  cacheWriteTokens: number;
  knownCostUsd: string;
  unknownCostCount: number;
}

export type ModelUsageSortField =
  | 'provider' | 'model' | 'calls' | 'distinctEpisodes'
  | 'inputTokens' | 'outputTokens' | 'knownCostUsd' | 'unknownCostCount' | 'cacheHitRate';

export interface ModelUsageResponse {
  items: ModelUsageStat[];
  total: number;
  totalPages: number;
  page: number;
  limit: number;
}

export interface SystemOneStats {
  calls: number;
  requests: number;
  dispatchLatencyMsTotal: number;
  dispatchLatencyMsAverage: number | null;
  logicalLatencyMsTotal: number;
  logicalLatencyMsAverage: number | null;
  tokens: { input: number; output: number; unknownRequestCount: number };
  costUsd: string;
  unknownCostRequestCount: number;
  outcomes: Record<'completed' | 'failed' | 'inconclusive', number>;
  reviewReasons: Record<string, number>;
}

export interface LlmStats {
  calls: number;
  requests: number;
  outcomes: { success: number; failure: number; inconclusive: number; inFlight: number };
  callLatencyMsAverage: number | null;
  dispatchLatencyMsAverage: number | null;
  tokens: {
    input: number; output: number; cacheRead: number; cacheWrite: number;
    reasoning: number; unknownRequestCount: number;
  };
  costUsd: string;
  unknownCostRequestCount: number;
  byPhase: Record<string, { calls: number; costUsd: string }>;
}

export interface CleanupStatsUsage {
  requests: number;
  inputTokens: number;
  outputTokens: number;
  knownCostUsd: string;
  unknownUsageRequestCount: number;
  unknownCostRequestCount: number;
}

export interface CleanupStats {
  runs: {
    total: number;
    running: number;
    completed: number;
    failed: number;
    exactAccounting: number;
    legacy: number;
  };
  patterns: {
    checked: number;
    distinctChecked: number;
    modelReviewed: number;
    proposed: number;
    changed: number;
    legacyReportedReviews: number;
  };
  actions: Record<'trim' | 'split' | 'rename' | 'retire' | 'flag' | 'category' | 'unnamed_sponsor', {
    proposed: number;
    accepted: number;
    applied: number;
    reverted: number;
  }>;
  usage: CleanupStatsUsage;
  unattributedUsage: CleanupStatsUsage | null;
  coverage: {
    historicalRunCountWithUnknownSpend: number;
    proposalHistoryCompleteSince: string | null;
    unattributedProposalCount: number;
  };
}

// Paginated per-episode cost row from GET /stats/episode-costs. latestRunCostUsd
// and lastActivityAt always describe the episode's actual latest run, ignoring
// any provider/model filter; cumulativeCostUsd and runCount honor it.
export interface EpisodeCostStat {
  podcastSlug: string;
  podcastTitle: string;
  episodeId: string;
  episodeTitle: string;
  modelsUsed: string[];
  // The episode's most-expensive model, shown first in the collapsed row.
  topModel: string;
  runCount: number;
  latestRunCostUsd: string;
  // Unpriced calls in the latest run only; scopes the Latest column's
  // Incomplete flag so an episode-wide unknown does not mislabel it.
  latestRunUnknownCount: number;
  cumulativeCostUsd: string;
  lastActivityAt: string;
  // Billable calls across all runs with no recorded price, and the flag
  // derived from it: the Cumulative amount is a known-spend floor when set.
  unknownCostCount: number;
  hasUnknownCost: boolean;
}

export type EpisodeCostSortField =
  | 'podcastSlug' | 'podcastTitle' | 'episodeTitle'
  | 'runCount' | 'latestRunCostUsd' | 'cumulativeCostUsd' | 'lastActivityAt';

export interface EpisodeCostResponse {
  items: EpisodeCostStat[];
  total: number;
  totalPages: number;
  page: number;
  limit: number;
}

// Complete, unpaginated filter values for the ledger lists from
// GET /stats/ledger-filter-options, scoped by the same from/to/podcastSlug.
export interface LedgerFilterOptions {
  providers: string[];
  pairs: { provider: string; model: string }[];
}

// One llm_call_usage row behind a run's spend. A null costUsd is the row an
// Incomplete total points at.
export interface SpendAttempt {
  attemptId: string;
  phase: string;
  invokingPass: number | null;
  provider: string;
  credentialSlot: string;
  model: string;
  returnedModel: string | null;
  status: 'success' | 'failure' | 'inconclusive';
  inputTokens: number | null;
  outputTokens: number | null;
  cacheReadTokens: number | null;
  cacheWriteTokens: number | null;
  costUsd: string | null;
  costSource: string | null;
  createdAt: string;
  finalizedAt: string | null;
}

export interface SpendAttemptsResponse {
  runId: string | null;
  episodeId: string | null;
  provider: string | null;
  attempts: SpendAttempt[];
  total: number;
  unknownCostCount: number;
  knownCostUsd: string;
  // More attempts exist than the cap returns; the totals still cover them.
  truncated: boolean;
}

// Why a queued or held job is not admitted, from /episodes/processing.
// Absent on builds that do not report it yet, so render it defensively.
export interface QueueAdmission {
  blocked: boolean;
  phase: string | null;
  slot: string | null;
  reason: string | null;
  resumesAt: string | null;
}

interface ReleaseInfo {
  version: string;
  releaseDate: string | null;
  url: string | null;
  notes: string;
}

export interface UpdateStatus {
  current: { version: string; releaseDate?: string };
  stable: ReleaseInfo | null;
  edge: ReleaseInfo | null;
  channel: 'stable' | 'edge';
  updateAvailable: boolean;
  macDownloadUrl?: string;
}

export interface UpdateCheckSettings {
  enabled: boolean;
  channel: 'stable' | 'edge';
}

export interface ReplacementAudio {
  source: 'default' | 'uploaded';
  canRevert: boolean;
  exists: boolean;
  sizeBytes: number | null;
  updatedAt: number | null;
  durationSeconds: number | null;
  channels: number | null;
  sampleRateHz: number | null;
  reverted?: boolean;
}

export interface ChangelogSection {
  version: string;
  date: string;
  body: string;
}

export interface HealthResponse {
  status: string;
  version: string;
}

export interface ChangelogResponse {
  current: string;
  sections: ChangelogSection[];
}

export type RefreshIntervalReason =
  | 'fixed' | 'floor' | 'cadence' | 'due' | 'hint' | 'max'
  | 'dormant' | 'backoff' | 'retry_after';

export interface FeedProblem {
  slug: string;
  title: string;
  host: string;
  consecutiveFailures: number;
  errorKind: string;
  message: string;
  detail: string | null;
  failingSince: string | null;
  lastSuccessAt: string | null;
  nextRetryAt: string | null;
}

export interface FeedProblemsResponse {
  problems: FeedProblem[];
  count: number;
  threshold: number;
}

export interface ListeningProgress {
  slug: string;
  episodeId: string;
  positionSeconds: number;
  durationSeconds: number | null;
  played: boolean;
  processedVersion: number | null;
  currentProcessedVersion: number | null;
  stale: boolean;
  changedAt: number;
  deviceId: string;
  deleted: boolean;
}

export interface ListeningProgressChange {
  slug: string;
  episodeId: string;
  positionSeconds: number;
  durationSeconds?: number | null;
  played: boolean;
  changedAt: number;
}

export interface ListeningSyncRequest {
  deviceId: string;
  clientTime: number;
  since: number;
  // false: apply the changes and return only the cursor, time and skips.
  pull?: boolean;
  progress: ListeningProgressChange[];
}

export interface ListeningSyncResponse {
  cursor: number;
  serverTime: number;
  skipped: { slug: string; episodeId: string; reason: string }[];
  hasMore?: boolean;
  progress?: ListeningProgress[];
  libraryId?: string;
}
