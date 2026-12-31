import { useTransientState } from '../hooks/useTransientState';
import { pageTitle, heroCard, sectionPad } from '../components/pageStyles';
import { DEMO_AUDIO_TOOLTIP } from '../demo/copy';
import { mediaUrl } from '../utils/mediaUrl';
import { PASSTHROUGH_OVERRIDE_NOTE, redetectOffTooltip, reprocessMenuCopy, reprocessMenuItems, type ReprocessMenuMode } from '../utils/reprocessMenu';
import { useState, useRef, useMemo, useEffect } from 'react';
import { ChevronDown, Pencil, Plus } from 'lucide-react';
import { useParams, Link, useLocation } from 'react-router';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import {
  approveEpisode, downloadEpisodeAudio, episodeOriginalUrl, getEpisode, getFeed, reprocessEpisode, regenerateChapters,
  updateLocalEpisode, uploadLocalEpisodeArtwork, setEpisodesPassthrough,
  episodeTextDownloadHref,
} from '../api/feeds';
import type { LocalEpisodePatch } from '../api/feeds';
import { deleteEpisodeCorrection, submitCorrection } from '../api/patterns';
import { getStreamingStreams } from '../api/streaming';
import { apiUrl } from '../urlPrefix';
import { invalidatePatternLists } from '../api/patternQueries';
import { useAdSieveVoteOffer } from '../hooks/useAdSieveVoteOffer';
import AdSieveDownvoteOffer from '../components/AdSieveDownvoteOffer';
import SponsorBlockDownvoteOffer from '../components/SponsorBlockDownvoteOffer';
import SponsorBlockVoteButtons from '../components/SponsorBlockVoteButtons';
import { useSponsorBlockVoteOffer } from '../hooks/useSponsorBlockVoteOffer';
import { APPROVAL_INVALIDATE_KEYS, getSettings } from '../api/settings';
import { LLM_DISABLED_REASON, isLlmDisabledError } from './settings/LlmGate';
import { isLlmEnabled, useLlmEnabled } from '../hooks/useLlmEnabled';
import { NO_LLM_DOCS_URL } from '../components/InfoNotice';
import { isSystemOneChapterRoute } from './settings/systemoneWarnings';
import { getErrorMessage, jobStateOf } from '../api/client';
import { SegmentCategoryBadge, KeptBadge, ShortAskBadge } from '../components/SegmentCategoryBadge';
import PrevNextLink from '../components/PrevNextLink';
import LoadingSpinner from '../components/LoadingSpinner';
import { SkeletonPageHeader, SkeletonRows } from '../components/Skeleton';
import Artwork from '../components/Artwork';
import { episodeArtworkSrc } from '../utils/artworkUrl';
import { isFailedStatus, isPassthroughEpisode } from '../utils/episodeStatus';
import { sponsorBlockLabel, sponsorBlockSubmitLabel } from '../utils/sponsorBlock';
import { getYouTubeSettings } from '../api/youtube';
import StatusBadge from '../components/StatusBadge';
import CloseButton from '../components/CloseButton';
import EpisodeRating from '../components/EpisodeRating';
import { parseRateParam } from '../utils/rating';
import SponsorBlockSubmit from '../components/SponsorBlockSubmit';
import { DETECTION_STAGE_META } from '../utils/detectionStage';
import { CORROBORATION_CLASS, CORROBORATION_META } from '../utils/corroboration';
import { formatConfidence, formatConfidenceTitle } from '../utils/confidence';
import { isActionBlocked } from '../utils/processingStage';
import { confirmLabel, isKeepLike, isKeptByCategory, rejectLabel, resolveCategoryAction } from '../utils/segmentCategory';
import { useFeedSegmentActions } from '../hooks/useFeedSegmentActions';
import { applyEpisodeJobState, jobStateFromError } from '../utils/jobStateCache';
import AdEditor, { AdCorrection } from '../components/AdEditor';
import AdReviewModal from '../components/AdReviewModal';
import type { AdSegment, EpisodeCorrection, EpisodeDetail as EpisodeDetailApi, JobState, ThinkingNoticePass, UpstreamTranscript } from '../api/types';
import AddAudioToPatternButton from '../components/AddAudioToPatternButton';
import PatternLink from '../components/PatternLink';
import ExpandableText from '../components/ExpandableText';
import RichText from '../components/RichText';
import CollapsibleSection from '../components/CollapsibleSection';
import TranscriptViewer from '../components/TranscriptViewer';
import CueDetectionsSection from '../components/CueDetectionsSection';
import CueCandidatesSection from '../components/CueCandidatesSection';
import { useUiPref } from '../utils/uiPrefs';
import { useSyncFromQuery } from '../hooks/useSyncFromQuery';
import { useUrlParams } from '../hooks/useUrlParams';
import { formatStorage, formatDuration, formatTokenRange } from './settings/settingsUtils';
import { groupAdBlocks } from '../utils/adBlocks';
import { formatDate, formatPercent, formatTimestamp, toDatetimeLocalInput, fromDatetimeLocalInput } from '../utils/format';
import { useAuditionPlayer } from '../hooks/useAuditionPlayer';
import { AuditionPlayButton } from '../components/AuditionPlayButton';
import { iconTarget, iconVisual, rowActionBtn } from '../components/rowActionStyles';
import { StageBadge } from '../components/StageBadge';
import ProcessingRunsTable from '../components/ProcessingRunsTable';
import CostAmount from '../components/CostAmount';
import EpisodePlayer from '../components/EpisodePlayer';
import AudioRemovedBadge, { AudioRemovedNote, showAudioRemoved } from '../components/AudioRemovedBadge';
import EpisodeLogsCard from '../components/EpisodeLogsCard';
import { btnBase, btnDestructive, btnLg, btnPrimary, btnSecondary, touchTarget } from '../components/buttonStyles';
import DropdownMenu, { type DropdownMenuItem } from '../components/DropdownMenu';
import { fileInputBase, focusRing, inputBase, labelBase, textareaBase } from '../components/fieldStyles';
import { badgeBase, countPill, tint } from '../components/badgeStyles';
import { Badge } from '../components/Badge';
import { cardTitle, subHeading } from '../components/pageStyles';
import { AutoClosedNote } from '../components/AutoClosedNote';
import PageTabs, { tabItem, tabStrip } from '../components/PageTabs';
import TabPanelCard from '../components/TabPanelCard';
import { revealSection } from '../utils/revealSection';
import { holdReasonLabel, holdReasonTitle } from '../utils/holdReason';
import { audioReviewNote } from '../utils/audioReview';
import { URL_PREFIX } from '../urlPrefix';
import { DemoDisabled } from '../components/DemoDisabled';
import { IS_DEMO } from '../demo/flag';

function btnLabel(status: string, idle: string): string {
  if (status === 'saving') return 'Saving...';
  if (status === 'success') return 'Saved!';
  if (status === 'error') return 'Error!';
  return idle;
}

// Why a window was lost, keyed by the backend's window loss class.
const WINDOW_LOSS_LABELS: Record<string, string> = {
  rate_limit: 'rate limited',
  server_error: 'provider server error',
  connectivity: 'connection error',
  reasoning_exhausted: 'reasoning budget exhausted',
  output_truncated: 'output cut off at max tokens',
  empty_completion: 'empty reply',
  context_overflow: 'prompt cut off by Ollama num_ctx',
  other: 'other error',
};

const THINKING_NOTICE_PASS_LABELS: Record<ThinkingNoticePass, string> = {
  ad_detection_pass_1: 'ad detection',
  reviewer_pass_1: 'ad review',
  ad_detection_pass_2: 'verification',
  reviewer_pass_2: 'verification review',
  chapter_generation: 'chapter generation',
};

function formatList(items: string[]): string {
  if (items.length < 2) return items[0] ?? '';
  if (items.length === 2) return `${items[0]} and ${items[1]}`;
  return `${items.slice(0, -1).join(', ')}, and ${items[items.length - 1]}`;
}

// Heading for the kept-markers section: reflects whether the bucket is all
// keep, all mark, or a mix of both.
function keptSectionTitle(markers: AdSegment[]): string {
  const markedCount = markers.filter((m) => m.actionApplied === 'mark').length;
  if (markedCount === 0) return `Kept segments (${markers.length})`;
  if (markedCount === markers.length) return `Marked segments (${markers.length})`;
  return `Kept and marked segments (${markers.length})`;
}

function btnClass(status: string, idleClass: string): string {
  if (status === 'success') return 'bg-success/20 text-success-on-tint';
  if (status === 'error') return 'bg-destructive/20 text-destructive-on-tint';
  return idleClass;
}

// Badge text for a correction; a confirm the verification pass filed reads "Auto-approved".
function correctionBadgeLabel(correction: EpisodeCorrection): string {
  if (correction.correction_type === 'confirm') {
    return correction.origin === 'auto_pass2' ? 'Auto-approved' : 'Confirmed';
  }
  return correction.correction_type === 'false_positive' ? 'Not ad' : 'Adjusted';
}

const CONFIRMED_TEXT = 'Confirmed';
const NOT_AD_TEXT = 'Marked not an ad: the audio comes back at the next recut';
const REMOVE_CORRECTION_TITLE =
  'Remove this saved correction. Patterns and audio stay as they are until the next re-detect or recut.';

// Plain-language outcome for a correction on a cut row; null when nothing was decided.
function correctionResultText(correction?: EpisodeCorrection): string | null {
  if (!correction) return null;
  if (correction.correction_type === 'confirm') return correction.origin === 'auto_pass2' ? null : CONFIRMED_TEXT;
  if (correction.correction_type === 'false_positive') return NOT_AD_TEXT;
  return null;
}

// The proposal a human may confirm: usableProposal, or the raw overlapping proposal on older backends.
function reviewerProposal(seg: AdSegment): { start: number; end: number } | null {
  if (seg.usableProposal !== undefined) return seg.usableProposal;
  const { reviewer_proposed_start: start, reviewer_proposed_end: end } = seg;
  if (start == null || end == null || !(start < seg.end && end > seg.start)) return null;
  return { start, end };
}

// Label and tooltip for confirming the reviewer's bounds; a widening also cuts audio outside the marker.
function proposalButtonText(seg: AdSegment, proposal: { start: number; end: number }) {
  const range = `${formatTimestamp(proposal.start)} - ${formatTimestamp(proposal.end)}`;
  const trims = proposal.start > seg.start || proposal.end < seg.end;
  const widens = proposal.start < seg.start || proposal.end > seg.end;
  if (!widens) {
    return {
      label: `Confirm trimmed (${range})`,
      title: 'Cut only the part the reviewer marked as ad.',
    };
  }
  return {
    label: `Confirm adjusted (${range})`,
    title: trims
      ? "Cut the reviewer's span. It drops part of this marker and adds audio."
      : "Cut the reviewer's span, including audio past this marker.",
  };
}

// Row-identity payload the corrections API keys on. One builder so the
// reason coercion stays consistent across the modal and the row buttons.
function toOriginalAd(segment: AdSegment) {
  return {
    start: segment.start,
    end: segment.end,
    confidence: segment.confidence,
    reason: segment.reason || '',
  };
}

function audioReviewLine(review: AdSegment['audioReview']) {
  const note = audioReviewNote(review);
  return note && <p className="text-sm text-warning mt-1" data-testid="audio-review-note">{note}</p>;
}

// This row is one piece of a detection the render split.
function CarvedFromHint({ segment }: { segment: AdSegment }) {
  if (!segment.carved_from) return null;
  return (
    <p className="text-sm text-muted-foreground mt-1 font-mono">
      Split from detection {formatTimestamp(segment.carved_from.start)} - {formatTimestamp(segment.carved_from.end)}
    </p>
  );
}

// Pencil icon button that opens a held/rejected row in the waveform
// editor (issue #563). Callers own the gating.
function OpenEditorButton({ onClick, testId }: { onClick: () => void; testId: string }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label="Open in editor"
      title="Open in editor"
      data-testid={testId}
      className={iconTarget}
    >
      <span className={`${iconVisual} ${btnSecondary}`}>
        <Pencil className="w-4 h-4" aria-hidden="true" />
      </span>
    </button>
  );
}

// Local episode ids are minted as sNNeNN (2-3 digit season, 2-4 digit episode) by upload_local_episode, the
// scheme local_import.py's _TOKEN_RE parses. The detail endpoint echoes seasonNumber/episodeNumber, which are
// authoritative (the id is never renamed and can go stale after an edit); parsing the id is only a fallback
// for a response that omits them.
const LOCAL_EPISODE_ID_RE = /^s(\d{2,3})e(\d{2,4})$/i;

function parseLocalEpisodeId(id: string): { season: number; episode: number } | null {
  const m = LOCAL_EPISODE_ID_RE.exec(id);
  if (!m) return null;
  return { season: parseInt(m[1], 10), episode: parseInt(m[2], 10) };
}

// "Edit metadata" section shown only for episodes of a local feed (there's
// no upstream RSS to derive title/description/dates from). Local feeds only:
// callers gate rendering on feed.feedType === 'local'.
function EpisodeMetadataEditSection({ slug, episode }: { slug: string; episode: EpisodeDetailApi }) {
  const queryClient = useQueryClient();
  const [title, setTitle] = useState(episode.title);
  const [description, setDescription] = useState(episode.description ?? '');
  const [season, setSeason] = useState(() =>
    String(episode.seasonNumber ?? parseLocalEpisodeId(episode.id)?.season ?? ''));
  const [episodeNum, setEpisodeNum] = useState(() =>
    String(episode.episodeNumber ?? parseLocalEpisodeId(episode.id)?.episode ?? ''));
  const [publishedAt, setPublishedAt] = useState(toDatetimeLocalInput(episode.published));
  const [saved, setSaved] = useTransientState(false, 2000);

  // Reseed the form when the episode object identity changes: a save, a background refetch, or prev/next
  // navigation (the component instance is reused). Same idiom as LocalFeedPanel's feed metadata form.
  useSyncFromQuery(episode, (ep) => {
    const parsed = parseLocalEpisodeId(ep.id);
    setTitle(ep.title);
    setDescription(ep.description ?? '');
    setSeason(String(ep.seasonNumber ?? parsed?.season ?? ''));
    setEpisodeNum(String(ep.episodeNumber ?? parsed?.episode ?? ''));
    setPublishedAt(toDatetimeLocalInput(ep.published));
  });

  const mutation = useMutation({
    mutationFn: () => {
      const payload: LocalEpisodePatch = {
        title: title.trim() || null,
        description: description.trim() || null,
      };
      const s = parseInt(season, 10);
      const e = parseInt(episodeNum, 10);
      if (!Number.isNaN(s)) payload.season = s;
      if (!Number.isNaN(e)) payload.episode = e;
      const iso = fromDatetimeLocalInput(publishedAt);
      if (iso) payload.publishedAt = iso;
      return updateLocalEpisode(slug, episode.id, payload);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['episode', slug, episode.id] });
      queryClient.invalidateQueries({ queryKey: ['episodes', slug] });
      setSaved(true);
    },
  });

  const artworkMutation = useMutation({
    mutationFn: (file: File) => uploadLocalEpisodeArtwork(slug, episode.id, file),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['episode', slug, episode.id] }),
  });

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    mutation.mutate();
  };

  return (
    <div className="mb-6">
      <CollapsibleSection title="Edit metadata" defaultOpen={false} storageKey="episode-edit-metadata">
        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label htmlFor="ep-edit-title" className={labelBase}>Title</label>
            <input id="ep-edit-title" type="text" value={title} onChange={(e) => setTitle(e.target.value)} required className={`w-full ${inputBase}`} />
          </div>
          <div>
            <label htmlFor="ep-edit-description" className={labelBase}>Description</label>
            <textarea id="ep-edit-description" value={description} onChange={(e) => setDescription(e.target.value)} rows={6} className={`w-full ${textareaBase}`} />
          </div>
          <div className="grid grid-cols-2 gap-4">
            <div>
              <label htmlFor="ep-edit-season" className={labelBase}>Season</label>
              <input id="ep-edit-season" type="number" min={1} value={season} onChange={(e) => setSeason(e.target.value)} className={`w-full ${inputBase}`} />
            </div>
            <div>
              <label htmlFor="ep-edit-episode" className={labelBase}>Episode</label>
              <input id="ep-edit-episode" type="number" min={1} value={episodeNum} onChange={(e) => setEpisodeNum(e.target.value)} className={`w-full ${inputBase}`} />
            </div>
          </div>
          <div>
            <label htmlFor="ep-edit-published" className={labelBase}>Published</label>
            <input id="ep-edit-published" type="datetime-local" value={publishedAt} onChange={(e) => setPublishedAt(e.target.value)} className={`w-full ${inputBase}`} />
          </div>
          <div>
            <label htmlFor="ep-edit-artwork" className={labelBase}>Artwork</label>
            <input
              id="ep-edit-artwork"
              type="file"
              accept="image/jpeg,image/png"
              onChange={(e) => {
                const file = e.target.files?.[0];
                e.target.value = '';
                if (file) artworkMutation.mutate(file);
              }}
              className={fileInputBase}
            />
            {artworkMutation.isPending && <p className="mt-1 text-sm text-muted-foreground">Uploading...</p>}
            {artworkMutation.isSuccess && <p className="mt-1 text-sm text-success">Artwork updated.</p>}
            {artworkMutation.isError && (
              <p className="mt-1 text-sm text-destructive">{getErrorMessage(artworkMutation.error, 'Could not upload artwork.')}</p>
            )}
          </div>
          {mutation.isError && (
            <p className="text-sm text-destructive">{getErrorMessage(mutation.error, 'Could not save this episode.')}</p>
          )}
          <DemoDisabled>
            <button
              type="submit"
              disabled={mutation.isPending || !title.trim()}
              className={`${btnLg} ${btnPrimary}`}
            >
              {mutation.isPending ? 'Saving...' : saved ? 'Saved' : 'Save metadata'}
            </button>
          </DemoDisabled>
        </form>
      </CollapsibleSection>
    </div>
  );
}

// Save status type for visual feedback
type SaveStatus = 'idle' | 'saving' | 'success' | 'error';

// One spend line in the episode header. An amount with unknown-cost rows
// behind it is labeled as a known-spend floor, never as the full total.
function SpendSummary({ label, spend, title }: {
  label: string;
  spend: { costUsd: string; inputTokens: number; outputTokens: number; hasUnknownCost?: boolean };
  title?: string;
}) {
  return (
    <span className="text-xs text-muted-foreground" title={title}>
      {label}: <CostAmount amount={parseFloat(spend.costUsd)} unpriced={spend.hasUnknownCost} />
      {' '}({formatTokenRange(spend.inputTokens, spend.outputTokens)})
    </span>
  );
}

// Header summary of the upstream transcript diff; hidden when the stage did not run.
function TranscriptDiffBadge({ diff }: { diff?: UpstreamTranscript | null }) {
  if (!diff || diff.status === 'none') return null;
  const match = diff.coverage != null ? formatPercent(diff.coverage) : null;
  const gaps = diff.spans.length;
  const [label, title] = {
    ok: [gaps ? `Transcript diff: ${gaps} ${gaps === 1 ? 'gap' : 'gaps'}` : 'Transcript diff: no gaps',
      `The publisher's transcript matched ${match} of this episode's speech. Gaps in it are treated as likely ads.`],
    unreliable: ['Transcript diff: unreliable',
      `The publisher's transcript matched only ${match} of this episode's speech, so its gaps were not used.`],
    empty: ['Transcript diff: empty', "The publisher's transcript or this episode's transcript had no words to compare."],
    error: ['Transcript diff: failed', "The publisher's transcript could not be fetched or read."],
  }[diff.status];
  return (
    <span
      className={`${badgeBase} ${diff.status === 'ok' && gaps ? tint.teal : tint.neutral}`}
      title={title}
    >
      {label}
    </span>
  );
}

// Why a new run cannot start. Only read once isActionBlocked says it cannot.
function blockedRunReason(jobState?: JobState): string {
  if (jobState === 'queued') return 'This episode is already queued.';
  if (jobState === 'processing') return 'This episode is already processing.';
  return 'A run is already starting.';
}


// ?rate=up|down (or legacy 1-5) from a feed description link, stripped once applied; ?section= is the active tab, ?t= a transcript second to scroll to.
const URL_PARAM_DEFAULTS = { rate: '', section: '', t: '' };

type EpisodeSection = 'ads' | 'transcript' | 'processing';
// Older #anchor links, from when these were stacked sections, still open their tab.
const SECTION_HASHES: Record<string, EpisodeSection> = {
  'held-for-review-section': 'ads',
  'detected-ads-section': 'ads',
  'kept-segments-section': 'ads',
  'detections-not-cut-section': 'ads',
  'cue-matches-section': 'ads',
  'transcript-section': 'transcript',
  'processing-stats-section': 'processing',
  'logs-section': 'processing',
};

function SectionJumpNav({ label, links }: { label: string; links: { id: string; label: string; count: number; tint: string }[] }) {
  return (
    <nav aria-label={label} className={tabStrip}>
      {links.map(({ id, label: text, count, tint: pillTint }) => (
        <a key={id} href={`#${id}`} className={`${tabItem} border-transparent text-muted-foreground hover:text-foreground`}>
          <span>{text}</span>
          <span className={`ml-1.5 ${countPill} ${pillTint}`}>{count}</span>
        </a>
      ))}
    </nav>
  );
}

function safeDecode(value: string): string {
  try { return decodeURIComponent(value); } catch { return value; }
}

// A person confirmed or adjusted this marker; the server reports it as validation.confirmed_span.
function isUserConfirmed(segment: AdSegment): boolean {
  return !!segment.validation?.confirmed_span;
}

// The span a marker row shows: the pre-trim range for reviewer-adjusted markers a person has not corrected.
function displayedSpan(segment: AdSegment): { start: number; end: number } {
  const adjusted = segment.reviewer_verdict === 'adjust'
    && !isUserConfirmed(segment)
    && segment.reviewer_original_start !== undefined
    && segment.reviewer_original_end !== undefined;
  return adjusted
    ? { start: segment.reviewer_original_start!, end: segment.reviewer_original_end! }
    : { start: segment.start, end: segment.end };
}

// Active stream run states that still need periodic polling.
const ACTIVE_STREAM_STATES = new Set(['fetching', 'streaming', 'waiting']);

function EpisodeDetail() {
  const { slug, episodeId } = useParams<{ slug: string; episodeId: string }>();
  const location = useLocation();
  const urlParams = useUrlParams(URL_PARAM_DEFAULTS);
  const focusSeconds = Number.parseFloat(urlParams.read('t'));
  const focusTime = Number.isFinite(focusSeconds) && focusSeconds >= 0 ? focusSeconds : undefined;
  const [showEditor, setShowEditor] = useState(false);
  const [createModeRequested, setCreateModeRequested] = useState(false);
  const [saveStatus, setSaveStatus] = useState<SaveStatus>('idle');
  // Transient banner for a rejected correction or reprocess; the backend's
  // own message is shown verbatim.
  const [correctionError, setCorrectionError] = useState<string | null>(null);
  const voteOffer = useAdSieveVoteOffer();
  const sbVoteOffer = useSponsorBlockVoteOffer();
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [editorSelectedAdIndex, setEditorSelectedAdIndex] = useState(0);
  // Held/rejected row currently open in the standalone waveform editor
  // (issue #563). Independent of showEditor/AdEditor state.
  const [reviewMarker, setReviewMarker] = useState<{ segment: AdSegment; key: string; fromHeld: boolean } | null>(null);
  const [savedScrollY, setSavedScrollY] = useState<number | null>(null);
  const [reviewMode, setReviewMode] = useUiPref('adEditorReviewMode');
  // When a "Confirm & Recut" action fires, this flag signals the correctionMutation
  // onSuccess to chain a recut immediately after the correction is stored.
  const pendingRecutRef = useRef(false);
  // Blocks a second reprocess submit fired before React re-renders the
  // disabled button (double-click, keyboard repeat): state alone lags a
  // synchronous second click by a render.
  const reprocessSubmittingRef = useRef(false);
  // Rejecting the last held marker clears the review set; the banner that follows
  // offers a re-detect.
  const [heldReviewCleared, setHeldReviewCleared] = useState(false);
  const editorRef = useRef<HTMLDivElement>(null);

  const queryClient = useQueryClient();

  const { data: episode, isLoading, error } = useQuery({
    queryKey: ['episode', slug, episodeId],
    queryFn: () => getEpisode(slug!, episodeId!),
    enabled: !!slug && !!episodeId,
    // Poll only while a run is actually executing: active-run spend moves then
    // and nothing else pushes it here. A queued episode can sit for hours, and
    // GlobalStatusBar invalidates ['episode'] when its run starts.
    refetchInterval: (query) => {
      const data = query.state.data;
      if (data?.chaptersRegenerating) return 3000;
      return data?.jobState === 'processing' ? 5000 : false;
    },
  });

  // Fetched only for ``artworkUrl``, the fallback when the episode
  // declares no cover of its own.
  const { data: feed } = useQuery({
    queryKey: ['feed', slug],
    queryFn: () => getFeed(slug!),
    enabled: !!slug,
  });
  const { data: ytSettings } = useQuery({
    queryKey: ['youtubeSettings'],
    queryFn: getYouTubeSettings,
    enabled: feed?.feedType === 'youtube',
  });
  const { data: settings, isPending: chapterSettingsPending, error: chapterSettingsError, refetch: reloadChapterSettings } = useQuery({
    queryKey: ['settings'],
    queryFn: getSettings,
    enabled: !!episode?.transcriptVttAvailable || (!!episode && episode.status !== 'completed'),
  });
  const [streamPlaySignal, setStreamPlaySignal] = useState(0);
  const [streamPlayPending, setStreamPlayPending] = useState(false);
  // Mirror backend stream_eligible so ineligible or already-processed episodes never offer streaming.
  const streamSlots = settings?.streamSlots?.value ?? settings?.defaults?.streamSlots ?? 1;
  const streamJitEnabled = feed?.streamJitOverride
    ?? settings?.streamJitEnabled?.value
    ?? settings?.defaults?.streamJitEnabled ?? false;
  const streamLlmEnabled = isLlmEnabled(settings) && settings?.llmProvider?.value !== 'none';
  const streamMode = feed?.processingMode;
  const episodeFiltered = !!(episode?.titleSkipped || episode?.descriptionSkipped || episode?.durationSkipped);
  const hasProcessedAudio = episode?.status === 'completed' || !!episode?.processedAt;
  const streamEligible = !IS_DEMO
    && !!settings
    && !!feed
    && !!episode
    && !hasProcessedAudio
    && streamSlots > 0
    && streamJitEnabled
    && streamLlmEnabled
    && feed.feedType !== 'youtube'
    && streamMode !== 'passthrough'
    && streamMode !== 'skip_detection'
    && streamMode !== 'cue_only'
    && !episode.passthroughEnabled
    && !episodeFiltered;
  const streamPlayerEnabled = streamEligible
    && (settings?.episodeStreamPlayerEnabled?.value
      ?? settings?.defaults?.episodeStreamPlayerEnabled ?? false);
  const fullRunFollowsStream = feed?.streamFollowupOverride
    ?? settings?.streamFollowupEnabled?.value
    ?? settings?.defaults?.streamFollowupEnabled ?? true;
  const streamPreview = episode?.streamPreview ?? null;
  const previewMarkers = streamPreview?.adMarkers ?? [];
  const { data: streamRuns } = useQuery({
    queryKey: ['streaming-streams', slug, episodeId],
    queryFn: () => getStreamingStreams({ slug: slug!, episodeId: episodeId! }),
    enabled: !IS_DEMO && streamPlayerEnabled && !!slug && !!episodeId && !hasProcessedAudio,
    refetchInterval: streamPlayPending
      ? 4000
      : (query) => {
        const active = query.state.data?.streams.some(
          (r) => r.slug === slug && r.episodeId === episodeId && !r.error && ACTIVE_STREAM_STATES.has(r.state),
        );
        return active ? 4000 : false;
      },
  });
  const streamRun = streamRuns?.streams.find(
    (r) => r.slug === slug && r.episodeId === episodeId && !r.error && r.state !== 'cancelled' && r.state !== 'error',
  );
  const streamState = streamRun?.state ?? streamPreview?.state ?? null;
  const streamLive = streamState === 'fetching' || streamState === 'streaming';
  const streamWaiting = streamState === 'waiting';
  const liveStream = streamRun && (streamLive || streamWaiting) ? streamRun : null;
  const streamAudioUrl = streamRun || streamPreview
    ? mediaUrl({ kind: 'audio', url: apiUrl(`/streaming/${encodeURIComponent(slug!)}/${encodeURIComponent(episodeId!)}/audio`) })
    : null;
  // The audio element can open before the first chunk exists: the streaming
  // route holds the request and starts delivering as soon as the cut file is
  // written. A finished run keeps the player on the complete file until the
  // published episode takes over.
  const streamReady = !!streamRun && (streamRun.outputSeconds ?? 0) > 0;
  const streamStarting = !!liveStream && streamLive && !streamReady;
  const streamFollowupExpected = streamRun?.followupQueued ?? fullRunFollowsStream;
  // Resolve the pending flag during render: an effect here would cascade.
  if (streamPlayPending && streamAudioUrl) {
    setStreamPlayPending(false);
    setStreamPlaySignal((n) => n + 1);
  }
  const unsupportedChapterRoute = isSystemOneChapterRoute(settings);
  const llmDisabled = !isLlmEnabled(settings);
  const instanceHasLlm = useLlmEnabled();
  const chapterRouteWarning = 'System One cannot generate chapters. Select a chat provider and model.';
  const chapterActionTooltip = chapterSettingsError ? 'Load chapter settings before regenerating chapters.'
    : chapterSettingsPending ? 'Loading chapter settings...'
      : llmDisabled ? LLM_DISABLED_REASON
      : unsupportedChapterRoute ? chapterRouteWarning : 'Regenerate chapters from existing transcript';

  const approveMutation = useMutation({
    mutationFn: () => approveEpisode(slug!, episodeId!),
    onSuccess: async () => {
      await Promise.all(APPROVAL_INVALIDATE_KEYS.map((key) => queryClient.invalidateQueries({ queryKey: [key] })));
    },
  });

  const reprocessMutation = useMutation({
    mutationFn: (mode: 'reprocess' | 'full' | 'llm' | 'recut' | 'streaming') => reprocessEpisode(slug!, episodeId!, mode),
    // Awaited so the mutation stays pending until the refetch lands. The POST
    // only queues the run, so returning early would re-enable the button while
    // the cached status still said the episode was idle.
    onSuccess: async (result) => {
      // A later run supersedes the cleared-review banner from an earlier one.
      setHeldReviewCleared(false);
      applyEpisodeJobState(queryClient, slug!, [episodeId!], jobStateOf(result));
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['episode', slug, episodeId] }),
        queryClient.invalidateQueries({ queryKey: ['episodes', slug] }),
        queryClient.invalidateQueries({ queryKey: ['processing-episodes'] }),
        queryClient.invalidateQueries({ queryKey: ['streaming-streams', slug, episodeId] }),
      ]);
    },
    // Processing is serialized by a lock, so a stale cached status leaves the
    // button enabled and the click is refused; showing the 409 stops it just
    // flickering with nothing to explain it (#707).
    onError: async (error) => {
      setStreamPlayPending(false);
      setCorrectionError(getErrorMessage(error, 'Could not start reprocessing.'));
      applyEpisodeJobState(queryClient, slug!, [episodeId!], jobStateFromError(error));
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['episode', slug, episodeId] }),
        queryClient.invalidateQueries({ queryKey: ['episodes', slug] }),
        queryClient.invalidateQueries({ queryKey: ['processing-episodes'] }),
        queryClient.invalidateQueries({ queryKey: ['streaming-streams', slug, episodeId] }),
      ]);
    },
    onSettled: () => {
      reprocessSubmittingRef.current = false;
    },
  });

  // Eligibility for every control that enqueues a reprocess/redetect/recut
  // run, derived from the server-authoritative jobState rather than ad-hoc
  // status checks.
  const reprocessBlocked = isActionBlocked(episode?.jobState, reprocessMutation.isPending);
  const reprocessBlockedReason = reprocessBlocked ? blockedRunReason(episode?.jobState) : null;

  // Guards a same-tick double activation (double-click, keyboard repeat) that
  // would fire two POSTs before the disabled prop re-renders. Above the early
  // returns because correctionMutation's onSuccess calls it after a re-render.
  const handleReprocess = (mode: 'reprocess' | 'full' | 'llm' | 'recut' | 'streaming') => {
    if (reprocessSubmittingRef.current) {
      setStreamPlayPending(false);
      return;
    }
    // The chained recut after a correction reaches this with no disabled
    // button in front of it, so a refusal has to say so rather than vanish.
    if (reprocessBlockedReason) {
      setStreamPlayPending(false);
      setCorrectionError(reprocessBlockedReason);
      return;
    }
    reprocessSubmittingRef.current = true;
    reprocessMutation.mutate(mode);
  };

  const regenerateChaptersMutation = useMutation({
    mutationFn: () => regenerateChapters(slug!, episodeId!),
    // Awaited so isPending covers the refetch; the POST only starts the run,
    // so returning early would re-enable the item before the row reports it.
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ['episode', slug, episodeId] });
    },
    // A 409 means a run the cache did not know about is already in flight,
    // so refetch for the same reason reprocess does.
    onError: async (error) => {
      console.error('Failed to regenerate chapters:', error);
      // A stale page learns the provider is None from the refreshed settings.
      if (isLlmDisabledError(error)) await queryClient.invalidateQueries({ queryKey: ['settings'] });
      await queryClient.invalidateQueries({ queryKey: ['episode', slug, episodeId] });
    },
  });

  // Sets or clears this episode's pass-through override (#746).
  const passthroughMutation = useMutation({
    mutationFn: (enabled: boolean) => setEpisodesPassthrough(slug!, [episodeId!], enabled),
    onSuccess: async (result) => {
      // Apply the returned jobState only when this episode was actually
      // accepted; a rejected one (e.g. a running episode) must not be flipped
      // to idle, which would re-enable reprocess controls mid-run.
      if ((result.accepted ?? []).includes(episodeId!)) {
        applyEpisodeJobState(queryClient, slug!, [episodeId!], jobStateOf(result));
      }
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['episode', slug, episodeId] }),
        queryClient.invalidateQueries({ queryKey: ['episodes', slug] }),
      ]);
    },
    onError: (error) => setCorrectionError(getErrorMessage(error, 'Could not update pass-through.')),
  });

  // Mutation for submitting ad corrections
  const correctionMutation = useMutation({
    mutationFn: (correction: AdCorrection) => {
      if (correction.type === 'create') {
        return submitCorrection(slug!, episodeId!, {
          type: 'create',
          start: correction.start,
          end: correction.end,
          sponsor: correction.sponsor,
          text_template: correction.text_template,
          scope: correction.scope,
          reason: correction.reason,
          category: correction.category,
        });
      }
      const oa = correction.originalAd!;
      return submitCorrection(slug!, episodeId!, {
        type: correction.type,
        original_ad: {
          start: oa.start,
          end: oa.end,
          pattern_id: oa.pattern_id,
          confidence: oa.confidence,
          reason: oa.reason,
          sponsor: oa.sponsor,
        },
        adjusted_start: correction.adjustedStart,
        adjusted_end: correction.adjustedEnd,
        sponsor: correction.sponsor,
        category: correction.category,
      });
    },
    onMutate: () => {
      setSaveStatus('saving');
      setCorrectionError(null);
      // A saved correction can remove the playing row (and its whole section)
      // on refetch, which would leave the windowed preview playing with no
      // visible owner. Stop it up front.
      markerAudition.stop();
    },
    onSuccess: (data, correction) => {
      voteOffer.capture(data);
      sbVoteOffer.capture(data);
      invalidatePatternLists(queryClient);
      setSaveStatus('success');
      setTimeout(() => setSaveStatus('idle'), 2000);
      queryClient.invalidateQueries({ queryKey: ['episode', slug, episodeId] });
      // episode here is the pre-refetch row, so a single held marker
      // matching this reject means the review set just emptied.
      const held = episode?.pendingReviewMarkers ?? [];
      const oa = correction.originalAd;
      if (pendingRecutRef.current) {
        pendingRecutRef.current = false;
        handleReprocess('recut');
      }
      if (correction.type === 'reject' && held.length === 1 && oa
          && held[0].start === oa.start && held[0].end === oa.end) {
        setHeldReviewCleared(true);
      }
    },
    onError: (error) => {
      console.error('Failed to save correction:', error);
      setSaveStatus('error');
      // A keep-resolved marker (409) or any other rejection: surface the
      // backend's own message rather than special-casing the status code.
      setCorrectionError(getErrorMessage(error, 'Could not save the correction.'));
      pendingRecutRef.current = false;
      setTimeout(() => setSaveStatus('idle'), 3000);
    },
  });

  const deleteCorrectionMutation = useMutation({
    mutationFn: (correctionId: number) => deleteEpisodeCorrection(slug!, episodeId!, correctionId),
    onMutate: () => {
      setCorrectionError(null);
      markerAudition.stop();
    },
    onSuccess: () => {
      invalidatePatternLists(queryClient);
      queryClient.invalidateQueries({ queryKey: ['episode', slug, episodeId] });
    },
    onError: (error) => {
      console.error('Failed to delete correction:', error);
      setCorrectionError(getErrorMessage(error, 'Could not remove the correction.'));
    },
  });
  const isDeletingCorrection = (id: number) =>
    deleteCorrectionMutation.isPending && deleteCorrectionMutation.variables === id;
  const correctionBusy = correctionMutation.isPending || deleteCorrectionMutation.isPending;

  // Handle ad corrections from AdEditor
  const handleCorrection = (correction: AdCorrection) => {
    correctionMutation.mutate(correction);
  };

  // Same mutation, awaited: a multi-span create submits several runs in
  // sequence and needs to know each one's outcome before starting the next.
  const handleCorrectionAsync = (correction: AdCorrection): Promise<void> =>
    correctionMutation.mutateAsync(correction).then(() => undefined);

  // Per-row, per-action save status for the Held-for-Review and Detections-Not-Cut rows. Match on the row
  // identity plus the action (confirm / confirm-trimmed / reject) of the in-flight mutation, so a failure on
  // one action does not show "Error!" on the others sharing the row.
  const rowSaveStatus = (
    segment: { start: number; end: number; confidence: number; reason?: string },
    kind: 'confirm' | 'confirm-trimmed' | 'reject',
  ): SaveStatus => {
    const vars = correctionMutation.variables;
    const mutAd = vars?.originalAd;
    const sameRow = mutAd?.start === segment.start &&
      mutAd?.end === segment.end &&
      mutAd?.confidence === segment.confidence &&
      mutAd?.reason === (segment.reason || '');
    if (!sameRow) return 'idle';
    const sameAction = kind === 'reject'
      ? vars?.type === 'reject'
      : kind === 'confirm-trimmed'
      ? vars?.type === 'confirm' && vars?.adjustedStart != null && vars?.adjustedEnd != null
      : vars?.type === 'confirm' && vars?.adjustedStart == null && vars?.adjustedEnd == null;
    return sameAction ? saveStatus : 'idle';
  };

  // Open (or toggle) the editor from a fresh entry point. Reopening must land on the first ad; a stale index
  // would clamp to the last ad (#564). handleEditAd below targets a specific ad, so it skips this reset.
  const openEditorFresh = (createMode: boolean) => {
    if (!showEditor) {
      setSavedScrollY(window.scrollY);
      setEditorSelectedAdIndex(0);
    }
    setCreateModeRequested(createMode);
    setShowEditor(createMode ? true : !showEditor);
  };

  // Open the editor on a specific ad. Sets the selected index so the modal renders that ad (its own effect seeks audio to
  // the ad start); otherwise it stays on the last selected ad (0 on first open).
  const handleEditAd = (adIndex: number) => {
    setEditorSelectedAdIndex(adIndex);
    urlParams.write({ section: 'ads' });
    if (!showEditor) {
      setShowEditor(true);
    }
    setTimeout(() => {
      editorRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }, 100);
  };

  // Convert ad markers to AdEditor format - memoized to prevent stale closures in editor
  const adMarkers = episode?.adMarkers;
  const detectedAds = useMemo(() => {
    if (!adMarkers) return [];
    return adMarkers.map((marker) => ({
      start: marker.start,
      end: marker.end,
      confidence: marker.confidence,
      reason: marker.reason || '',
      sponsor: marker.sponsor,
      category: marker.category ?? null,
      action_applied: marker.actionApplied ?? null,
      pattern_id: undefined,
      detection_stage: marker.detection_stage || 'first_pass',
    }));
  }, [adMarkers]);

  const adBlocks = useMemo(() => {
    const markers = adMarkers ?? [];
    const indexOf = new Map(markers.map((marker, index) => [marker, index]));
    return groupAdBlocks(markers).map((block) => ({
      ...block,
      key: `detected-block-${block.start}-${block.end}`,
      members: block.members.map((marker) => ({ marker, index: indexOf.get(marker) ?? 0 })),
    }));
  }, [adMarkers]);
  const [openAdBlocks, setOpenAdBlocks] = useState<Set<string>>(new Set());
  const toggleAdBlock = (key: string) =>
    setOpenAdBlocks((prev) => {
      const next = new Set(prev);
      if (!next.delete(key)) next.add(key);
      return next;
    });

  const formatFileSize = (bytes?: number) => {
    if (!bytes) return '';
    const mb = bytes / (1024 * 1024);
    return formatStorage(mb);
  };

  // Find the correction for an ad marker. 'create' corrections have original_bounds=null (a net-new marker),
  // so guard the dereference to avoid crashing after a create save.
  // Confirms/adjustments recorded against a different-length download (>1 s) no longer apply to this audio.
  const CONFIRM_AUDIO_DURATION_TOLERANCE_S = 1.0;
  const isStaleDurationConfirm = (c: EpisodeCorrection, originalDuration: number | null | undefined) => {
    if (c.correction_type !== 'confirm' && c.correction_type !== 'boundary_adjustment') {
      return false;
    }
    const saved = c.audio_duration;
    return (
      typeof saved === 'number' && Number.isFinite(saved) && saved > 0
      && typeof originalDuration === 'number' && Number.isFinite(originalDuration) && originalDuration > 0
      && Math.abs(saved - originalDuration) > CONFIRM_AUDIO_DURATION_TOLERANCE_S
    );
  };
  const getAdCorrection = (start: number, end: number) => {
    return episode?.corrections?.find(c =>
      c.original_bounds &&
      c.original_bounds.start === start &&
      c.original_bounds.end === end &&
      !isStaleDurationConfirm(c, episode?.originalDuration)
    );
  };

  // Batch approve (#509): with several held ads, Confirm ad is decision-only and one Apply action recuts once
  // for every confirmed hold. A confirm correction matching a held marker is the durable "approved, not yet
  // applied" state (the card shows it as the Confirmed badge).
  const heldMarkers = episode?.pendingReviewMarkers ?? [];
  const keptCount = episode?.keptMarkers?.length ?? 0;
  const keptMarked = episode?.keptMarkers?.filter((m) => m.actionApplied === 'mark').length ?? 0;
  const keptLinkLabel = keptCount > 0 && keptMarked === keptCount ? 'Marked segments'
    : keptMarked > 0 ? 'Kept and marked' : 'Kept segments';
  // In-tab jump links to the detection sections, in the order they stack.
  const showProvisional = episode?.status !== 'completed' && previewMarkers.length > 0;
  const adsLinks: { id: string; label: string; count: number; tint: string }[] = [
    ...(showProvisional ? [{ id: 'provisional-ads-section', label: 'Detected ads', count: previewMarkers.length, tint: tint.primary }] : []),
    ...((episode?.adMarkers?.length ?? 0) > 0 ? [{ id: 'detected-ads-section', label: 'Detected ads', count: episode!.adMarkers!.length, tint: tint.primary }] : []),
    ...(heldMarkers.length > 0 ? [{ id: 'held-for-review-section', label: 'Held for review', count: heldMarkers.length, tint: tint.warning }] : []),
    ...(keptCount > 0 ? [{ id: 'kept-segments-section', label: keptLinkLabel, count: keptCount, tint: tint.secondary }] : []),
    ...((episode?.rejectedAdMarkers?.length ?? 0) > 0 ? [{ id: 'detections-not-cut-section', label: 'Detections not cut', count: episode!.rejectedAdMarkers!.length, tint: tint.destructive }] : []),
    ...((episode?.cueDetections?.length ?? 0) > 0 && slug && episodeId ? [{ id: 'cue-matches-section', label: 'Cue matches', count: episode!.cueDetections!.length, tint: tint.secondary }] : []),
  ];
  const processingLinks = [
    { id: 'processing-stats-section', label: 'Processing stats', count: episode?.processingRuns?.length ?? 0, tint: tint.secondary },
    { id: 'logs-section', label: 'Logs', count: episode?.processingRuns?.filter((run) => run.hasLog).length ?? 0, tint: tint.secondary },
  ];
  const hasAdsSection = adsLinks.length > 0;
  const hasCueSection = adsLinks.some((link) => link.id === 'cue-matches-section');
  const hasTranscriptSection = !!(episode?.transcript || episode?.originalTranscriptAvailable) && !!slug && !!episodeId;
  const hasProcessingSection = (episode?.processingRuns?.length ?? 0) > 0;
  // Ads is the default tab; the held count is the actionable number.
  const sectionDefs: { value: EpisodeSection; label: string; count?: number; countTint?: string }[] = [
    ...(hasAdsSection ? [{ value: 'ads' as const, label: 'Ads', ...(heldMarkers.length > 0 ? { count: heldMarkers.length, countTint: tint.warning } : {}) }] : []),
    ...(hasTranscriptSection ? [{ value: 'transcript' as const, label: 'Transcript' }] : []),
    ...(hasProcessingSection ? [{ value: 'processing' as const, label: 'Processing', count: episode?.processingRuns?.length, countTint: tint.secondary }] : []),
  ];
  const sectionValues = sectionDefs.map((section) => section.value);
  const hashId = safeDecode(location.hash.slice(1));
  const hashSection = SECTION_HASHES[hashId];
  const requestedRating = parseRateParam(urlParams.read('rate'));
  const rateRequested = !!requestedRating;
  const activeSection = rateRequested && hasAdsSection ? 'ads'
    : sectionValues.includes(hashSection) ? hashSection
    : urlParams.readOneOf('section', sectionValues, sectionValues[0] ?? 'ads');
  // A review-link ?rate= opens the Ads tab and brings the rating card into view.
  useEffect(() => {
    if (rateRequested && hasAdsSection) document.getElementById('episode-rating-card')?.scrollIntoView?.({ block: 'center' });
  }, [rateRequested, hasAdsSection]);
  const selectSection = (value: EpisodeSection) => urlParams.write({ section: value });
  // A tab mounts on first visit and then stays mounted (hidden), so drafts and open editors survive a tab switch.
  const [mountedSections, setMountedSections] = useState<ReadonlySet<EpisodeSection>>(new Set());
  if (sectionValues.length > 0 && !mountedSections.has(activeSection)) {
    setMountedSections(new Set([...mountedSections, activeSection]));
  }
  const mounted = (section: EpisodeSection) => mountedSections.has(section);
  const panelProps = (section: EpisodeSection) => ({
    id: `episode-sections-panel-${section}`,
    hidden: activeSection !== section,
    ...(sectionDefs.length >= 2 ? { role: 'tabpanel', 'aria-labelledby': `episode-sections-tab-${section}` } : {}),
  });
  // A legacy #anchor selects its tab, then scrolls to that section (or to the tab bar when it is absent).
  const deepLinked = !!episode && sectionValues.includes(hashSection);
  useEffect(() => {
    if (!deepLinked) return;
    const section = document.getElementById(hashId);
    if (section && hashSection !== 'transcript') {
      section.tabIndex = -1;
      return revealSection(section, section);
    }
    const target = document.getElementById('episode-sections-nav') ?? document.getElementById(`episode-sections-panel-${hashSection}`);
    if (!target) return;
    return revealSection(target, document.getElementById(`episode-sections-tab-${hashSection}`));
  }, [deepLinked, hashId, hashSection, location.key]);
  // The marker flag is authoritative for 2.51+ approvals; the correction
  // join is the fallback for confirms recorded before the flag existed.
  // An adjustment with no approval (older backends, existing data) is a span
  // the operator already set, so it counts and can be cut like a confirm.
  const isCuttableHeld = (m: AdSegment) =>
    m.approved || ['confirm', 'boundary_adjustment'].includes(getAdCorrection(m.start, m.end)?.correction_type ?? '');
  const approvedHeldCount = heldMarkers.filter(isCuttableHeld).length;
  // True when the server lets this held span grow past the usual +/-0.5 s.
  const isWidenedWindow = (m: AdSegment) =>
    !!m.allowedBounds && (m.allowedBounds.min < m.start - 0.5 - 1e-6 || m.allowedBounds.max > m.end + 0.5 + 1e-6);
  // One-tap Confirm & Recut when this approval completes the review set:
  // a single held ad, or the last unapproved one of several.
  const oneTapRecut = !!episode?.hasOriginalAudio
    && heldMarkers.length - approvedHeldCount === 1;

  // Held rows over the same audio (each covers half the other, or both edges within 0.5 s): the server
  // cannot tell them apart, so deciding one decides both. Rows a correction rejected are out of play.
  const heldOverlaps = useMemo(() => {
    const live = heldMarkers.map((m) => {
      const type = getAdCorrection(m.start, m.end)?.correction_type;
      return !type || type === 'confirm';
    });
    return heldMarkers.map((m, i) => {
      if (!live[i]) return [];
      const found: Array<{ other: number; same: boolean }> = [];
      heldMarkers.forEach((o, j) => {
        if (j === i || !live[j]) return;
        const overlap = Math.min(m.end, o.end) - Math.max(m.start, o.start);
        if (overlap < 1) return;
        const same = (overlap >= 0.5 * (m.end - m.start) && overlap >= 0.5 * (o.end - o.start))
          || (Math.abs(m.start - o.start) <= 0.5 && Math.abs(m.end - o.end) <= 0.5);
        found.push({ other: j, same });
      });
      return found;
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [heldMarkers, episode?.corrections, episode?.originalDuration]);

  // Windowed playback for Held for Review and Detections Not Cut rows. These markers are never cut and their
  // times are in the original-audio timeline, so the retained original is the source. No preload when the
  // original is gone (the play buttons are hidden, so it would be a wasted request).
  const markerAudioUrl = episodeOriginalUrl(slug!, episodeId!);
  const markerAudition = useAuditionPlayer(
    episode?.hasOriginalAudio ? markerAudioUrl : undefined);

  const markerPlayProps = markerAudioUrl ? {} : { disabled: true, title: DEMO_AUDIO_TOOLTIP };

  // Same rule as the review modal: a keep or mark stamp refuses a verdict, and a
  // category the feed leaves in makes one moot, so the row offers no buttons.
  const segmentActions = useFeedSegmentActions(slug);

  const description = episode?.description;
  const chapterNotes = episode?.chapterNotes;
  const descriptionBlock = useMemo(() => {
    if (!description?.trim() && !chapterNotes?.trim()) return null;
    // One block each: RichText collapses whitespace between block tags.
    return (
      <ExpandableText className="mt-4 text-muted-foreground" toggleText={{ more: 'Show more', less: 'Show less' }}>
        {description?.trim() && <RichText html={description} className="block wrap-break-word" />}
        {chapterNotes?.trim() && <RichText html={chapterNotes} className="mt-4 block wrap-break-word" />}
      </ExpandableText>
    );
  }, [description, chapterNotes]);

  if (isLoading) {
    return (
      <div>
        <SkeletonPageHeader />
        <SkeletonRows count={4} />
      </div>
    );
  }

  if (error || !episode) {
    return (
      <div className="text-center py-12">
        <p className="text-destructive">Could not load this episode.</p>
        <Link to={`/feeds/${slug}`} className={`text-primary hover:underline mt-2 inline-block ${focusRing}`}>
          Back to feed
        </Link>
      </div>
    );
  }

  // Server-built when available: it carries the feed auth key, which a hardcoded path lacks.
  const audioUrl = mediaUrl({ kind: 'audio', url: episode.processedUrl ?? `${URL_PREFIX}/episodes/${slug}/${episode.id}.mp3` });

  const shortAskCount = (episode.adMarkers ?? []).filter((m) => m.short_ask === true).length;
  const hasVotableSponsorBlock = (episode.adMarkers ?? []).some((m) => m.source === 'sponsorblock' && !!m.sb_uuid && !m.sbOwn);
  const sbVoteBlock = episode.sponsorBlock?.voteBlockReason ?? null;

  const renderAdMarkerCard = (segment: AdSegment, index: number) => {
    const correction = getAdCorrection(segment.start, segment.end);
    const result = correctionResultText(correction);
    const recutPending = correction?.correction_type === 'false_positive';
    const removableCorrection = correction && correction.correction_type !== 'confirm' ? correction : null;
    const sbVoteButtons = segment.source === 'sponsorblock' && segment.sb_uuid && !segment.sbOwn && slug && sbVoteBlock !== 'disabled' ? (
      <SponsorBlockVoteButtons
        slug={slug}
        episodeId={episode.id}
        uuid={segment.sb_uuid}
        vote={segment.sbVote}
        blockReason={sbVoteBlock}
      />
    ) : null;
    return (
    <div
      key={index}
      className="p-3.5 bg-secondary/35 border border-border rounded-lg"
    >
      {/* Row 1: badges wrap inside their own column so confidence keeps one slot at every width. */}
      <div className="flex items-start gap-2 max-sm:flex-wrap max-sm:items-center">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2 max-sm:contents">
          <span className="font-mono text-sm whitespace-nowrap max-sm:order-1 sm:-order-1">
            {formatTimestamp(displayedSpan(segment).start)} - {formatTimestamp(displayedSpan(segment).end)}
          </span>
          <div className="max-sm:order-3 max-sm:flex max-sm:min-w-0 max-sm:basis-full max-sm:flex-wrap max-sm:items-center max-sm:gap-2 sm:contents">
            <div className="flex items-center gap-2 empty:hidden sm:-order-2">
              {episode.hasOriginalAudio && (
                <AuditionPlayButton {...markerPlayProps}
                  playing={markerAudition.playingKey === `detected-${segment.start}-${segment.end}`}
                  onClick={() => {
                    const shown = displayedSpan(segment);
                    markerAudition.toggle(`detected-${segment.start}-${segment.end}`, markerAudioUrl, shown.start, shown.end);
                  }}
                />
              )}
              {episode.transcript && (
                <button
                  type="button"
                  onClick={() => handleEditAd(index)}
                  aria-label="Edit this ad"
                  title="Edit this ad"
                  className={`${rowActionBtn} max-sm:w-11 max-sm:px-0 bg-primary/10 text-primary-on-tint hover:bg-primary/20 active:bg-primary/30 ${focusRing}`}
                >
                  <Pencil className="w-4 h-4" aria-hidden="true" />
                  <span className="max-sm:sr-only">Edit</span>
                </button>
              )}
            </div>
            <SegmentCategoryBadge category={segment.category} />
            {segment.short_ask === true && <ShortAskBadge />}
            {isKeepLike(segment.actionApplied) && <KeptBadge actionApplied={segment.actionApplied} />}
            {segment.detection_stage && DETECTION_STAGE_META[segment.detection_stage] && (
              <StageBadge stage={segment.detection_stage} />
            )}
            {segment.corroborated_by && CORROBORATION_META[segment.corroborated_by] && (
              <span
                className={`${badgeBase} ${CORROBORATION_CLASS}`}
                title={CORROBORATION_META[segment.corroborated_by].title}
              >
                {CORROBORATION_META[segment.corroborated_by].label}
              </span>
            )}
            {segment.cue_snap && (
              <span
                className={`${badgeBase} ${tint.purple}`}
                title={
                  (segment.cue_snap.start as Record<string, unknown> | undefined)?.cue_type === 'content_transition' ||
                  (segment.cue_snap.end as Record<string, unknown> | undefined)?.cue_type === 'content_transition'
                    ? "An audio cue snapped this ad's edge to the chime via content transition"
                    : "An audio cue snapped this ad's edge to the chime"
                }
              >
                Cue snapped
              </span>
            )}
            {segment.silence_snap && (
              <span
                className={`${badgeBase} ${tint.teal}`}
                title="Ad edge snapped to nearby silence"
              >
                Silence snapped
              </span>
            )}
            {segment.sponsor && <Badge tone="neutral" title="Sponsor">{segment.sponsor}</Badge>}
            {segment.reviewer_verdict === 'confirmed' && (
              <span className={`${badgeBase} ${tint.success}`} title={segment.reviewer_reasoning || 'Confirmed by reviewer'}>
                Reviewer: confirmed
              </span>
            )}
            {segment.reviewer_verdict === 'adjust' && !isUserConfirmed(segment) && (
              <span className={`${badgeBase} ${tint.teal}`} title={segment.reviewer_reasoning || 'Boundaries adjusted by reviewer'}>
                Reviewer: adjusted
              </span>
            )}
            {segment.reviewer_verdict === 'resurrect' && (
              <span className={`${badgeBase} ${tint.warning}`} title={segment.reviewer_reasoning || 'Resurrected by reviewer'}>
                Reviewer: resurrected
              </span>
            )}
            {segment.reviewer_verdict === 'failure' && (
              <span className={`${badgeBase} ${tint.neutral}`} title="Reviewer LLM call failed; original detection kept">
                Reviewer: skipped
              </span>
            )}
            {segment.reviewer_verdict === 'inconclusive' && (
              <span className={`${badgeBase} ${tint.neutral}`} title={segment.reviewer_reasoning || 'Reviewer abstained; original detection kept'}>
                Reviewer abstained
              </span>
            )}
            {segment.detection_stage === 'text_pattern' && segment.pattern_id != null && (
              <AddAudioToPatternButton
                patternId={segment.pattern_id}
                audioState={segment.patternAudioState}
                hasOriginal={!!episode.hasOriginalAudio}
                span={{ podcastSlug: slug!, episodeId: episode.id, ...displayedSpan(segment) }}
              />
            )}
            {/* The result line below says it in words; the badge would repeat it. */}
            {correction && !result && (
              <span className={`${badgeBase} ${
                correction.correction_type === 'confirm'
                  ? tint.success
                  : correction.correction_type === 'false_positive'
                  ? tint.warning
                  : tint.blue
              }`}>
                {correctionBadgeLabel(correction)}
              </span>
            )}
          </div>
        </div>
        <span className="shrink-0 max-sm:order-2 max-sm:ml-auto max-[359px]:text-xs inline-flex items-center min-h-7 pointer-coarse:min-h-11 text-sm text-muted-foreground whitespace-nowrap" title={formatConfidenceTitle(segment)}>
          {formatConfidence(segment)}
        </span>
      </div>
      {(result || removableCorrection) && (
        <div className="mt-2 flex flex-wrap items-center gap-2 text-sm">
          {result && (
            <span data-testid={`ad-result-${index}`} className={recutPending ? 'text-warning' : 'text-success'}>{result}</span>
          )}
          {result && recutPending && episode.hasOriginalAudio && (
            <button
              type="button"
              onClick={() => handleReprocess('recut')}
              disabled={reprocessBlocked}
              title={reprocessBlockedReason ?? 'Recut the audio now so this segment comes back'}
              className={`${rowActionBtn} ${btnSecondary} ${focusRing}`}
            >
              Recut now
            </button>
          )}
          {removableCorrection && (
            <DemoDisabled>
              <button
                type="button"
                onClick={() => deleteCorrectionMutation.mutate(removableCorrection.id)}
                disabled={correctionBusy || reprocessBlocked}
                title={reprocessBlockedReason ?? REMOVE_CORRECTION_TITLE}
                data-testid={`remove-correction-ad-${index}`}
                className={`${rowActionBtn} ${btnSecondary} ${focusRing}`}
              >
                {isDeletingCorrection(removableCorrection.id) ? 'Removing...' : 'Remove correction'}
              </button>
            </DemoDisabled>
          )}
        </div>
      )}
      {/* Detector's note, labelled "Match:" so reviewer-edited text is not read as a sponsor claim. */}
      {segment.reason && sbVoteButtons ? (
        <div className="mt-2 flex flex-col gap-2 sm:flex-row sm:items-end sm:justify-between">
          <ExpandableText
            label="match"
            className="text-sm text-muted-foreground min-w-0 sm:flex-1"
          >
            <span className="font-medium">Match:</span>{' '}
            <PatternLink reason={segment.reason} />
          </ExpandableText>
          {sbVoteButtons}
        </div>
      ) : segment.reason ? (
        <ExpandableText
          label="match"
          className="text-sm text-muted-foreground mt-2"
        >
          <span className="font-medium">Match:</span>{' '}
          <PatternLink reason={segment.reason} />
        </ExpandableText>
      ) : null}
      {segment.reviewer_verdict === 'adjust' && (() => {
        const spanRange = (start: number, end: number) => (
          <span className="font-mono tabular-nums whitespace-nowrap">{formatTimestamp(start)} - {formatTimestamp(end)}</span>
        );
        const confirmed = segment.validation?.confirmed_span;
        if (!confirmed) {
          return (
            <p className="text-sm text-c-teal mt-1">
              Reviewer: {spanRange(segment.start, segment.end)}
            </p>
          );
        }
        const rStart = segment.reviewer_locked_start ?? segment.reviewer_original_start;
        const rEnd = segment.reviewer_locked_end ?? segment.reviewer_original_end;
        const differs = rStart !== undefined && rEnd !== undefined
          && (Math.abs(rStart - confirmed.start) > 0.05 || Math.abs(rEnd - confirmed.end) > 0.05);
        return (
          <p className="text-sm text-c-teal mt-1">
            Confirmed by you: {spanRange(confirmed.start, confirmed.end)}
            {differs && (
              <span className="text-muted-foreground"> Reviewer had {spanRange(rStart!, rEnd!)}.</span>
            )}
          </p>
        );
      })()}
      <CarvedFromHint segment={segment} />
      {audioReviewLine(segment.audioReview)}
      {!segment.reason && sbVoteButtons && (
        <div className="mt-2 flex justify-end">
          {sbVoteButtons}
        </div>
      )}
      {segment.reviewer_verdict && segment.reviewer_reasoning && (
        <ExpandableText
          label="reviewer note"
          clampLines={3}
          className="text-xs text-muted-foreground mt-1 italic"
        >
          Reviewer: {segment.reviewer_reasoning}
        </ExpandableText>
      )}
    </div>
  );
  };

  const sbLabel = sponsorBlockLabel(
    episode.sponsorBlock,
    ytSettings ? (feed?.ytProbeAttemptsOverride ?? ytSettings.sbProbeAttempts) : undefined,
  );
  const sbSubmitLabel = sponsorBlockSubmitLabel(episode.sponsorBlock);
  const failureReason =
    (isFailedStatus(episode.status) || episode.status === 'streamed') && episode.error ? episode.error : undefined;

  const coverageGaps = [
    ['detection', episode.incompleteCoverage?.detection] as const,
    ['verification', episode.incompleteCoverage?.verification] as const,
  ]
    .filter(([, counts]) => counts)
    .map(([pass, counts]) => {
      const head = typeof counts!.total === 'number'
        ? `${counts!.failed} of ${counts!.total} ${pass} windows failed`
        : `${counts!.failed} ${pass} windows failed`;
      const causes = Object.entries(counts!.failureClasses ?? {})
        .map(([cls, n]) => `${n} ${WINDOW_LOSS_LABELS[cls] ?? cls}`);
      return causes.length ? `${head} (${causes.join(', ')})` : head;
    });

  // A pass-through feed's episode that an explicit reprocess processed can re-detect from its transcript.
  const feedIsPassthrough = feed?.processingMode === 'passthrough';
  const processedDespitePassthrough = feedIsPassthrough && !episode.passthroughEnabled
    && !!episode.processedMode && episode.processedMode !== 'passthrough';
  const redetectOff = redetectOffTooltip(feed?.processingMode, processedDespitePassthrough);
  const redetectDisabled = !!redetectOff;
  const chaptersRegenerating = regenerateChaptersMutation.isPending
    || !!episode.chaptersRegenerating;
  const menuCopy = reprocessMenuCopy(feed?.feedType, !llmDisabled);
  const redetectTooltip = redetectOff ?? menuCopy.redetect.tooltip;

  // "Process" vs "Reprocess" is keyed on hasBeenProcessed (processedAt as a
  // pre-field fallback), not status: status cycles back to pending/processing
  // on every reprocess and would flip the label back to "Process".
  const neverProcessed = !(episode.hasBeenProcessed ?? !!episode.processedAt);
  const reprocessLabel = neverProcessed ? 'Process' : 'Reprocess';
  const audioRemoved = showAudioRemoved(episode);
  // A trigger greyed out for minutes has to carry both its state and its why.
  const reprocessTriggerLabel = reprocessMutation.isPending ? `${reprocessLabel}ing...` : reprocessLabel;
  const reprocessTriggerTooltip = reprocessBlockedReason ?? `${reprocessLabel} this episode`;

  // The per-episode toggle is redundant once the whole feed already runs
  // pass-through (#746); disable it with an explanatory tooltip rather than
  // hiding it, matching the redetectDisabled pattern above.
  const passthroughToggleLabel = episode.passthroughEnabled ? 'Clear pass-through' : 'Set pass-through';
  const passthroughToggleDisabled = feedIsPassthrough || reprocessBlocked || passthroughMutation.isPending;
  const passthroughToggleTooltip = feedIsPassthrough
    ? 'This feed already runs in pass-through mode'
    : 'Serve this episode unmodified, with no ad processing';

  // Fetch-then-save rather than a plain link, so a 401 or a swept file
  // shows an error here instead of replacing the page with the JSON body.
  const downloadTo = (kind: 'original' | 'cut') => () => {
    setDownloadError(null);
    downloadEpisodeAudio(slug!, episodeId!, kind)
      .catch((e: unknown) => setDownloadError(getErrorMessage(e, 'Could not download the audio.')));
  };
  const downloadItems: DropdownMenuItem[] = [];
  if (episode?.processedAt) {
    downloadItems.push({ title: 'Cut audio', subtitle: 'Ads removed, current version',
      onClick: downloadTo('cut') });
  }
  if (episode?.hasOriginalAudio) {
    downloadItems.push({ title: 'Original audio', subtitle: 'As published, before any cuts',
      onClick: downloadTo('original') });
  }
  const showVttDownload = !!(episode?.transcriptVttAvailable && episode.transcriptVttUrl && !IS_DEMO);
  const showChaptersDownload = !!(episode?.chaptersAvailable && episode.chaptersUrl && !IS_DEMO);
  if (showVttDownload) {
    downloadItems.push({ title: 'Transcript (VTT)', subtitle: 'Timed text file', href: episodeTextDownloadHref(slug!, episodeId!, 'transcript.vtt'), download: true });
  }
  if (showChaptersDownload) {
    downloadItems.push({ title: 'Chapters', subtitle: 'Chapter markers file', href: episodeTextDownloadHref(slug!, episodeId!, 'chapters'), download: true });
  }
  const downloadKinds = [
    ...(episode?.processedAt || episode?.hasOriginalAudio ? ['audio'] : []),
    ...(showVttDownload ? ['VTT'] : []),
    ...(showChaptersDownload ? ['chapters'] : []),
  ];
  const downloadFullLabel = downloadKinds.length > 1 ? `Download (${downloadKinds.join(', ')})` : 'Download';
  const downloadLabel = downloadKinds.length > 1 ? (
    <>
      Download<span className="hidden sm:inline"> ({downloadKinds.join(', ')})</span>
    </>
  ) : 'Download';

  // Detected-Ads header row 2: pass counts and time saved.
  const showPassCounts = episode.adsRemovedFirstPass !== undefined
    && episode.adsRemovedVerification !== undefined
    && episode.adsRemovedVerification > 0;
  const showTimeSaved = !!(episode.timeSaved && episode.timeSaved > 0);
  const hasPass2 = !!(episode.adsRemovedVerification && episode.adsRemovedVerification > 0);

  // Verification verdict (#519): the pipeline's second scan of the output audio. Read from the latest run's
  // stats blob, which records the count only when the scan completed; adsRemovedVerification defaults to 0, so
  // recuts, crashed scans and pre-feature episodes would otherwise read as clean.
  const audioRuns = (episode.processingRuns ?? []).filter((run) => run.stats?.mode !== 'chapters');
  const latestRun = audioRuns.length ? audioRuns[audioRuns.length - 1] : null;
  const latestCompletedRun = [...audioRuns]
    .reverse()
    .find((run) => run.status === 'completed');
  const thinkingNoticePasses = [...new Set(
    latestCompletedRun?.stats?.thinkingNotices
      ?.map((notice) => THINKING_NOTICE_PASS_LABELS[notice.pass])
      .filter((label): label is string => typeof label === 'string') ?? [],
  )];
  const verificationAdsCut = latestRun?.stats?.verificationAdsCut;
  const verificationVerdict =
    episode.status === 'completed' && verificationAdsCut != null
      ? verificationAdsCut === 0
        ? 'Verified: a second scan found no remaining ads.'
        : `Verified: a second scan found ${verificationAdsCut} more ad${verificationAdsCut === 1 ? '' : 's'} and cut ${verificationAdsCut === 1 ? 'it' : 'them'}.`
      : null;

  const ratingBlock = episode.status === 'completed' && slug && episodeId ? (
    <div id="episode-rating-card" className="bg-card rounded-lg border border-border p-6 mb-6 space-y-4">
      <EpisodeRating
        slug={slug}
        episodeId={episodeId}
        rating={episode.rating}
        requestedRating={requestedRating}
        onRequestedRatingHandled={() => urlParams.write(hasAdsSection ? { rate: '', section: '' } : { rate: '' })}
        upvotesSponsorBlock={!!episode.sponsorBlock?.voteAllowed && hasVotableSponsorBlock}
      />
      {episode.sponsorBlock && (
        <div className="pt-4 border-t border-border">
          <h3 className={`${subHeading} mb-2`}>SponsorBlock</h3>
          <SponsorBlockSubmit
            slug={slug}
            episodeId={episodeId}
            hasOriginalAudio={episode.hasOriginalAudio}
            submitAllowed={episode.sponsorBlock.submitAllowed}
            blockReason={episode.sponsorBlock.submitBlockReason}
          />
        </div>
      )}
    </div>
  ) : null;

  const candidatesBlock = slug && episodeId && episode.hasOriginalAudio ? (
    <div className="mb-6">
      <CueCandidatesSection
        slug={slug}
        episodeId={episodeId}
        episodeTitle={episode.title}
        episodeDuration={episode.originalDuration ?? episode.duration ?? 0}
        hasOriginalAudio={!!episode.hasOriginalAudio}
      />
    </div>
  ) : null;

  return (
    <div>
      <div className="flex items-center justify-between gap-3 mb-4">
        <Link to={`/feeds/${slug}`} className={`text-primary hover:underline inline-block ${focusRing}`}>
          Back to feed
        </Link>
        {episode.navigation && (
          <nav className="flex items-center gap-1.5" aria-label="Adjacent episodes">
            <PrevNextLink
              side="prev"
              label="Newer"
              to={episode.navigation.previous ? `/feeds/${slug}/episodes/${episode.navigation.previous.id}` : null}
              title={episode.navigation.previous ? `Newer episode: ${episode.navigation.previous.title}` : 'No newer episode'}
            />
            <PrevNextLink
              side="next"
              label="Older"
              to={episode.navigation.next ? `/feeds/${slug}/episodes/${episode.navigation.next.id}` : null}
              title={episode.navigation.next ? `Older episode: ${episode.navigation.next.title}` : 'No older episode'}
            />
          </nav>
        )}
      </div>

      {voteOffer.offer && <AdSieveDownvoteOffer offer={voteOffer.offer} onDone={voteOffer.clear} />}
      {sbVoteOffer.offer && slug && episodeId && (
        <SponsorBlockDownvoteOffer slug={slug} episodeId={episodeId} offer={sbVoteOffer.offer} onDone={sbVoteOffer.clear} />
      )}

      {correctionError && (
        <div role="alert" className="mb-4 p-3 rounded-lg border border-destructive/40 bg-destructive/10 text-destructive-on-tint text-sm flex items-center justify-between gap-3">
          <span>{correctionError}</span>
          <CloseButton onClick={() => setCorrectionError(null)} label="Dismiss" className="shrink-0" />
        </div>
      )}

      <div className={`${heroCard} p-4 sm:${sectionPad} mb-6`}>
        <div className="grid grid-cols-[4rem_minmax(0,1fr)] sm:grid-cols-[6rem_minmax(0,1fr)] sm:grid-rows-[auto_1fr] gap-x-4 gap-y-2">
          <div className="w-16 h-16 sm:w-24 sm:h-24 shrink-0 sm:row-span-2">
            <Artwork
              src={episodeArtworkSrc(slug!, episode.id, episode.artworkUrl, feed?.artworkUrl)}
              alt="Podcast artwork"
              className="w-full h-full object-cover rounded-lg"
            />
          </div>
          <h1 className={`${pageTitle} min-w-0`}>{episode.title}</h1>
          <div className="col-span-2 sm:col-span-1 sm:col-start-2 flex flex-col gap-2 min-w-0 text-sm text-muted-foreground">
            {episode.author && (
              <p className="text-sm text-muted-foreground truncate" title={episode.author}>{episode.author}</p>
            )}
            <div className={`flex flex-wrap gap-y-1 items-center gap-2 max-[360px]:gap-1 max-[360px]:text-xs sm:gap-4`}>
              <span className="shrink-0">{formatDate(episode.published)}</span>
              {episode.status === 'completed' && episode.newDuration ? (
                <span className="shrink-0">{formatDuration(episode.newDuration)}</span>
              ) : episode.duration ? (
                <span className="shrink-0">{formatDuration(episode.duration)}</span>
              ) : null}
              <StatusBadge
                status={episode.status}
                jobState={episode.jobState}
                className={`shrink-0 max-[360px]:px-1.5 ${failureReason ? 'cursor-help' : ''}`.trim()}
                title={failureReason}
              />
              {audioRemoved && <AudioRemovedBadge className="shrink-0 max-[360px]:px-1.5" />}
              {episode.chaptersAvailable && (
                <span className={`${badgeBase} ${tint.purple} shrink-0 max-[360px]:px-1.5`}>
                  Chapters
                </span>
              )}
              {episode.awaitingApproval && (
                <span className={`${badgeBase} ${tint.warning} shrink-0 max-[360px]:px-1.5`}>
                  Awaiting approval
                </span>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-2 sm:gap-4 empty:hidden">
              {episode.fileSize && (
                <span>{formatFileSize(episode.fileSize)}</span>
              )}
              {sbLabel && <span className="text-xs text-muted-foreground">{sbLabel}</span>}
              {sbSubmitLabel && <span className="text-xs text-muted-foreground">{sbSubmitLabel}</span>}
              {isPassthroughEpisode(episode) && (
                <span
                  className={`${badgeBase} ${tint.neutral} cursor-help`}
                  title="Served unmodified; ad processing is skipped for this episode"
                >
                  Pass-through
                </span>
              )}
              {episode.lowAdYield && (
                <span
                  className={`${badgeBase} ${tint.warning} cursor-help`}
                  title={`This run removed ${formatDuration(episode.lowAdYield.removedSeconds)} of ads; this feed averages ${formatDuration(episode.lowAdYield.feedAverageSeconds)}. Ad slots may have been unfilled, or ads were missed.`}
                >
                  Low ad yield
                </span>
              )}
              {episode.partialDetection && (
                <span
                  className={`${badgeBase} ${tint.warning} cursor-help`}
                  title={episode.partialDetection.reason}
                >
                  Partial detection
                </span>
              )}
              {episode.transcriptVttAvailable && (
                <span className={`${badgeBase} ${tint.blue}`}>
                  VTT
                </span>
              )}
              {episode.daiDifferential && (
                <span
                  className={`${badgeBase} ${
                    episode.daiDifferential.status === 'ok'
                      ? tint.destructive
                      : tint.neutral
                  }`}
                  title={
                    episode.daiDifferential.status === 'ok'
                      ? 'A second fetch differed from the first in the marked regions: dynamically inserted audio.'
                      : episode.daiDifferential.status === 'no_differential'
                      ? 'A second fetch matched the first. No inserted ads were caught, but the feed can still carry them.'
                      : episode.daiDifferential.status === 'unreliable_reencode'
                      ? 'The second fetch was re-encoded, so nearly the whole file read as differing. The result was discarded to avoid cutting real content.'
                      : episode.daiDifferential.error || 'The second fetch or the comparison failed.'
                  }
                >
                  {episode.daiDifferential.status === 'ok'
                    ? `Cross-fetch: ${episode.daiDifferential.regions.filter((r) => r.kind === 'differential').length} inserted`
                    : episode.daiDifferential.status === 'no_differential'
                    ? 'Cross-fetch: no diff'
                    : episode.daiDifferential.status === 'unreliable_reencode'
                    ? 'Cross-fetch: unreliable (re-encoded)'
                    : 'Cross-fetch: failed'}
                </span>
              )}
              {episode.transcriptSource === 'upstream' && (
                <span
                  className={`${badgeBase} ${tint.neutral} cursor-help`}
                  title="Transcript imported from the publisher's feed, not generated by MinusPod."
                >
                  Publisher transcript
                </span>
              )}
              <TranscriptDiffBadge diff={episode.upstreamTranscript} />
              {episode.activeRunSpend && (
                <SpendSummary
                  label="Active run"
                  spend={episode.activeRunSpend}
                  title="Spend recorded so far by the run currently in flight"
                />
              )}
              {episode.latestRunSpend && (
                <SpendSummary
                  label="Latest run"
                  spend={episode.latestRunSpend}
                  title="The last attempted run, a failed one included"
                />
              )}
              {episode.cumulativeSpend && (
                <SpendSummary
                  label={episode.jobState === 'processing' ? 'Recorded so far' : 'Total spend'}
                  spend={episode.cumulativeSpend}
                  title="Every run this episode has had"
                />
              )}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {episode.awaitingApproval && (
                <DemoDisabled>
                  <button
                    type="button"
                    onClick={() => approveMutation.mutate()}
                    disabled={approveMutation.isPending}
                    className={`${btnBase} ${btnPrimary} ${touchTarget}`}
                    aria-label="Approve and publish"
                  >
                    {approveMutation.isPending ? 'Approving...' : (
                      <>
                        <span className="sm:hidden">Approve</span>
                        <span className="hidden sm:inline">Approve and publish</span>
                      </>
                    )}
                  </button>
                </DemoDisabled>
              )}
              {downloadItems.length > 0 && (
                <DemoDisabled title={DEMO_AUDIO_TOOLTIP}>
                  <DropdownMenu
                    triggerLabel={downloadLabel}
                    ariaLabel={downloadFullLabel}
                    triggerClassName={`${btnBase} ${btnSecondary} shrink-0`}
                    chevronClassName="w-3 h-3"
                    title="Download files"
                    items={downloadItems}
                  />
                </DemoDisabled>
              )}
              <DemoDisabled>
                <DropdownMenu
                  triggerLabel={reprocessTriggerLabel}
                  triggerClassName={`${btnBase} ${btnPrimary} shrink-0`}
                  chevronClassName="w-3 h-3"
                  disabled={reprocessBlocked}
                  title={reprocessTriggerTooltip}
                  items={[
                    ...reprocessMenuItems(
                      {
                        feedType: feed?.feedType,
                        llmEnabled: !llmDisabled,
                        processingMode: feed?.processingMode,
                        neverProcessed,
                        hasOriginalAudio: episode.hasOriginalAudio,
                        transcriptAvailable: !!episode.transcriptAvailable,
                      },
                      (streamEligible
                        ? ['reprocess', 'full', 'recut', 'llm', 'streaming']
                        : ['reprocess', 'full', 'recut', 'llm']) as readonly ReprocessMenuMode[],
                    ).map(({ mode, ...item }) => ({ ...item, onClick: () => handleReprocess(mode) })),
                    ...(episode.transcriptVttAvailable ? [{
                      title: 'Regenerate chapters', subtitle: llmDisabled ? LLM_DISABLED_REASON : 'Use existing transcript',
                      disabled: chaptersRegenerating || chapterSettingsPending || !settings || unsupportedChapterRoute || llmDisabled,
                      tooltip: chapterActionTooltip,
                      onClick: () => regenerateChaptersMutation.mutate() }] : []),
                    { title: passthroughToggleLabel, subtitle: 'Served unmodified, no ad processing',
                      disabled: passthroughToggleDisabled,
                      tooltip: passthroughToggleTooltip,
                      onClick: () => passthroughMutation.mutate(!episode.passthroughEnabled) },
                  ]}
                />
              </DemoDisabled>
            </div>
            {feedIsPassthrough && (
              <p className="text-sm text-muted-foreground">{PASSTHROUGH_OVERRIDE_NOTE}.</p>
            )}
            {approveMutation.isError && (
              <p role="alert" className="text-sm text-destructive">
                {getErrorMessage(approveMutation.error, 'Could not approve this episode.')}
              </p>
            )}
          </div>
        </div>

        {episode.transcriptVttAvailable && unsupportedChapterRoute && (
          <p role="status" className="mt-2 text-sm text-warning">
            {chapterRouteWarning}{' '}
            <Link to="/settings" className={`underline ${focusRing}`}>Open settings</Link>
          </p>
        )}
        {episode.transcriptVttAvailable && chapterSettingsError && (
          <div role="alert" className="mt-2 flex flex-wrap items-center gap-2 text-sm text-destructive">
            <span>{getErrorMessage(chapterSettingsError, 'Could not load chapter settings.')}</span>
            <button type="button" onClick={() => void reloadChapterSettings()} className={`${btnBase} ${btnSecondary}`}>Retry chapter settings</button>
          </div>
        )}
        {verificationVerdict && (
          <p className="mt-2 text-xs text-muted-foreground">{verificationVerdict}</p>
        )}
        {downloadError && (
          <p className="mt-2 text-xs text-destructive">{downloadError}</p>
        )}

        {chaptersRegenerating && (
          <p className="mt-2 text-sm text-muted-foreground flex items-center gap-2">
            <LoadingSpinner size="sm" inline /> Regenerating chapters...
          </p>
        )}
        {regenerateChaptersMutation.isSuccess && !episode.chaptersRegenerating
          && !episode.chaptersRegenError && (
          <p className="mt-2 text-sm text-success">Chapters regenerated.</p>
        )}
        {regenerateChaptersMutation.isError && (
          <p className={`mt-2 text-sm ${isLlmDisabledError(regenerateChaptersMutation.error) ? 'text-muted-foreground' : 'text-destructive'}`}>
            {isLlmDisabledError(regenerateChaptersMutation.error)
              ? `Regenerate chapters is unavailable. ${LLM_DISABLED_REASON}`
              : getErrorMessage(regenerateChaptersMutation.error, 'Could not regenerate chapters.')}
          </p>
        )}
        {!episode.chaptersRegenerating && episode.chaptersRegenError && (
          <p className="mt-2 text-sm text-destructive">
            Could not regenerate chapters: {episode.chaptersRegenError}
          </p>
        )}

        {failureReason && (
          <div className="mt-4 pt-4">
            <div role="alert" className="p-4 rounded-lg border border-destructive/40 bg-destructive/10 text-destructive-on-tint text-sm">
              <p className="font-medium mb-1">
                {episode.status === 'permanently_failed'
                  ? 'Processing failed permanently'
                  : 'Processing failed'}
              </p>
              <p className="break-words">{failureReason}</p>
            </div>
          </div>
        )}

        {episode.partialDetection && (
          <div className="mt-4 pt-4">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-lg border border-warning/40 bg-warning/10 p-3 text-sm text-warning-on-tint">
              <span>
                AI detection failed. Ads were removed using pattern and cross-fetch evidence only, so some may remain.
              </span>
              <DemoDisabled>
                <button
                  type="button"
                  onClick={() => handleReprocess('llm')}
                  disabled={reprocessBlocked}
                  className={`${btnBase} ${btnSecondary} self-start sm:self-auto shrink-0`}
                >
                  Re-detect ads
                </button>
              </DemoDisabled>
            </div>
          </div>
        )}

        {coverageGaps.length > 0 && (
          <div className="mt-4 pt-4">
            <div className="rounded-lg border border-warning/40 bg-warning/10 p-3 text-sm text-warning-on-tint">
              {coverageGaps.join(' and ')}; that part of the episode was not examined for ads.
            </div>
          </div>
        )}

        {thinkingNoticePasses.length > 0 && (
          <div className="mt-4 pt-4">
            <div
              role="status"
              aria-live="polite"
              className="rounded-lg border border-warning/40 bg-warning/10 p-3 text-sm text-warning-on-tint"
            >
              The requested thinking setting was not accepted for {formatList(thinkingNoticePasses)}. This run used provider defaults.
            </div>
          </div>
        )}

        {episode.status === 'completed' && (
          <div className="mt-4 pt-4">
            <EpisodePlayer
              src={audioUrl}
              listening={slug && episodeId ? { slug, episodeId, stored: episode.listening } : undefined}
              chaptersPath={episode.chaptersAvailable && !IS_DEMO ? `/feeds/${slug}/episodes/${episodeId}/chapters` : undefined}
              timeSaved={episode.timeSaved}
              originalDuration={episode.originalDuration}
            />
          </div>
        )}

        {audioRemoved && <AudioRemovedNote local={feed?.feedType === 'local'} actionLabel={reprocessLabel} />}

        {/* Local feeds keep the uploaded original before processing (hasOriginalAudio since 2.93.2), so preview it
            here. Gated to local feeds and non-completed status so the processed player stays the only one after a
            run. !processedAt also excludes a once-processed episode that is mid-reprocess or failed: status cycles
            back through pending/processing, processedAt never clears (see neverProcessed below), and without it
            that episode would misleadingly show "ad removal hasn't run yet". */}
        {streamPlayerEnabled && !hasProcessedAudio && (
          <div className="mt-4 pt-4">
            <EpisodePlayer
              src={streamAudioUrl}
              listening={!liveStream && streamAudioUrl && slug && episodeId
                ? { slug, episodeId, stored: episode.listening }
                : undefined}
              live={!!liveStream}
              projectedDuration={liveStream?.duration != null
                ? Math.max(0, liveStream.duration - (liveStream.adsSeconds ?? 0))
                : undefined}
              timeSaved={streamRun?.adsSeconds ?? streamPreview?.adsSeconds ?? 0}
              originalDuration={streamRun?.duration ?? episode.originalDuration ?? episode.duration ?? undefined}
              onPlayEmpty={() => {
                if (streamPlayPending || streamStarting || reprocessSubmittingRef.current) return;
                if (reprocessBlockedReason) {
                  setCorrectionError(reprocessBlockedReason);
                  return;
                }
                setStreamPlayPending(true);
                handleReprocess('streaming');
              }}
              playSignal={streamPlaySignal}
            />
            <p className="mt-2 text-xs text-muted-foreground">
              {streamPlayPending
                ? 'Starting the stream...'
                : streamStarting
                ? 'Starting the stream. Playback begins automatically.'
                : streamWaiting
                ? 'Waiting for the stream to resume.'
                : streamState === 'paused'
                ? (streamFollowupExpected
                  ? 'Stream paused. Full processing is queued, or press play to resume.'
                  : 'Stream paused. Press play to resume.')
                : streamState === 'done'
                ? (streamFollowupExpected
                  ? 'Stream finished. The player switches to the published episode when it is ready.'
                  : 'Stream finished. Playing the streamed preview.')
                : liveStream
                ? <>Streaming while processing: {liveStream.outputSeconds != null
                    ? formatTimestamp(liveStream.outputSeconds)
                    : '0:00'} of {liveStream.duration != null
                    ? formatTimestamp(liveStream.duration)
                    : '?'} ready.</>
                : streamAudioUrl
                ? null
                : 'Press play to stream this episode while it processes.'}
            </p>
          </div>
        )}

        {!streamPlayerEnabled && episode.status !== 'completed' && !episode.processedAt
          && feed?.feedType === 'local' && episode.hasOriginalAudio && (
          <div className="mt-4 pt-4">
            <EpisodePlayer src={markerAudioUrl} />
            <p className="mt-2 text-xs text-muted-foreground">
              Original audio; ad removal hasn&apos;t run yet.
            </p>
          </div>
        )}

        {descriptionBlock}
      </div>


      {feed?.feedType === 'local' && slug && episodeId && (
        <EpisodeMetadataEditSection slug={slug} episode={episode} />
      )}

      {/* "Add new ad" entry when the LLM found nothing (or before edit). */}
      {episode.status === 'completed' && episode.transcript &&
       (!episode.adMarkers || episode.adMarkers.length === 0) && (
        <div className="bg-card rounded-lg border border-border p-6 mb-6">
          {showEditor && createModeRequested ? (
            <AdEditor
              detectedAds={[]}
              audioDuration={episode.originalDuration ?? 0}
              onCorrection={handleCorrection}
              onCorrectionAsync={handleCorrectionAsync}
              onClose={() => {
                setShowEditor(false);
                setCreateModeRequested(false);
              }}
              createMode={true}
            />
          ) : (
            <div className="flex items-center justify-between gap-3">
              <div className="min-w-0">
                <h2 className={cardTitle}>No ads detected</h2>
                <p className="text-sm text-muted-foreground">
                  Missed an ad? Mark it so the pattern matcher learns it.
                </p>
                {!instanceHasLlm && feed?.feedType !== 'youtube' && (episode.pendingReviewMarkers?.length ?? 0) === 0 && (
                  <p data-testid="no-llm-zero-ads" className="mt-2 text-sm text-muted-foreground">
                    No known pattern matched, and this instance runs without an LLM.{' '}
                    <a
                      href={NO_LLM_DOCS_URL}
                      target="_blank"
                      rel="noopener noreferrer"
                      className={`${touchTarget} text-primary-on-tint underline ${focusRing}`}
                    >
                      Running without an LLM
                    </a>
                  </p>
                )}
              </div>
              <button
                type="button"
                onClick={() => openEditorFresh(true)}
                aria-label="Add ad"
                title="Add ad"
                className={`${btnBase} ${btnPrimary} shrink-0`}
              >
                <Plus className="w-4 h-4" aria-hidden="true" />
                <span>Add ad</span>
              </button>
            </div>
          )}
        </div>
      )}

      {heldReviewCleared && heldMarkers.length === 0 && episode.status !== 'processing'
        && episode.transcriptAvailable && (
        <div
          className="bg-card rounded-lg border border-border p-6 mb-6 flex flex-col sm:flex-row sm:items-center gap-4"
          data-testid="held-review-cleared"
        >
          <p className="text-sm text-muted-foreground flex-1">
            All held detections are marked not an ad. Re-detect ads to look for
            anything the first run missed, or regenerate the chapters so they
            match the segments you kept.
            {llmDisabled && (
              <span id="regenerate-chapters-after-review-reason" className="mt-1 block">
                Regenerate chapters is unavailable. {LLM_DISABLED_REASON}
              </span>
            )}
          </p>
          <div className="flex flex-col sm:flex-row gap-2">
            <DemoDisabled>
              <button
                onClick={() => { setHeldReviewCleared(false); handleReprocess('llm'); }}
                disabled={reprocessBlocked || redetectDisabled}
                title={redetectTooltip}
                data-testid="redetect-after-review"
                className={`w-full sm:w-auto ${btnBase} ${btnPrimary}`}
              >
                Re-detect ads
              </button>
            </DemoDisabled>
            {episode.transcriptVttAvailable && (
              <DemoDisabled>
                <button
                  onClick={() => { setHeldReviewCleared(false); regenerateChaptersMutation.mutate(); }}
                  disabled={chaptersRegenerating || chapterSettingsPending || !settings || unsupportedChapterRoute || llmDisabled}
                  title={chapterActionTooltip}
                  aria-describedby={llmDisabled ? 'regenerate-chapters-after-review-reason' : undefined}
                  data-testid="regenerate-chapters-after-review"
                  className={`w-full sm:w-auto ${btnBase} ${btnSecondary}`}
                >
                  Regenerate chapters
                </button>
              </DemoDisabled>
            )}
          </div>
        </div>
      )}

      {sectionDefs.length >= 2 && (
        <div id="episode-sections-nav" className="scroll-mt-[calc(var(--status-bar-height,0px)+5rem)]">
          <PageTabs id="episode-sections" label="Episode sections" variant="pills" tabs={sectionDefs}
            active={activeSection} onChange={selectSection} />
        </div>
      )}

      {/* Shared windowed player for the Detected Ads, Held for Review, and
          Rejected Detections rows. Gated so the element (and its metadata
          preload) only exists when at least one playable row renders. */}
      {((episode.adMarkers?.length ?? 0) > 0 ||
        (episode.pendingReviewMarkers?.length ?? 0) > 0 ||
        (episode.rejectedAdMarkers?.length ?? 0) > 0) && markerAudition.audioElement}

      {/* Standalone waveform editor for one held/rejected marker (#563). Not routed through AdEditor: its
          moved-boundary submits map to type 'adjust', which does not approve a held marker. Here moved boundaries
          become confirm + adjusted bounds (the trimmed-approve flow), as the row buttons file. Bounds are in the
          original-audio timeline, so the modal is pinned to original audio. */}
      {reviewMarker && (() => {
        const seg = reviewMarker.segment;
        const fromHeld = reviewMarker.fromHeld;
        const originalAd = toOriginalAd(seg);
        // The server's own window when it reports one, else +/-0.5 s.
        const boundsWindow = seg.allowedBounds ?? { min: seg.start - 0.5, max: seg.end + 0.5 };
        return (
          <AdReviewModal
            key={reviewMarker.key}
            mode="review"
            hasNext={false}
            item={{
              podcastSlug: slug!,
              episodeId: episodeId!,
              start: seg.start,
              end: seg.end,
              sponsor: seg.sponsor ?? null,
              reason: seg.reason || '',
              confidence: seg.confidence,
              detectionStage: seg.detection_stage || 'first_pass',
              patternId: null,
              correctedBounds: reviewerProposal(seg),
              category: seg.category ?? null,
              actionApplied: seg.actionApplied ?? null,
            }}
            audioMode="original"
            hasOriginal={!!episode.hasOriginalAudio}
            episodeDuration={episode.originalDuration ?? 0}
            boundsWindow={boundsWindow}
            heldContext={fromHeld
              ? { reasonLabel: holdReasonLabel(seg.hold_reason), approved: !!seg.approved }
              : undefined}
            onSubmit={(s) => {
              if (s.kind === 'recategorize') {
                // A category is a property of the span, not a verdict: stay open and held.
                handleCorrection({ type: 'recategorize', originalAd, category: s.category });
                return;
              }
              if (s.kind === 'reject') {
                handleCorrection({ type: 'reject', originalAd });
              } else {
                // Mirror the held-row Confirm buttons: a confirm that completes the review set chains a one-tap
                // recut, unless "Save, cut later" asked for none or the span was already approved.
                if (fromHeld && oneTapRecut && !s.cutLater && !seg.approved) {
                  pendingRecutRef.current = true;
                }
                if (s.kind === 'adjust') {
                  // boundsWindow keeps the modal's selection inside the
                  // window the backend accepts; this clamp is only a
                  // backstop against float edges.
                  handleCorrection({
                    type: 'confirm',
                    originalAd,
                    adjustedStart: Math.max(s.adjustedStart!, boundsWindow.min),
                    adjustedEnd: Math.min(s.adjustedEnd!, boundsWindow.max),
                    sponsor: s.sponsor,
                  });
                } else {
                  handleCorrection({ type: 'confirm', originalAd, sponsor: s.sponsor });
                }
              }
              setReviewMarker(null);
            }}
            onSkip={() => setReviewMarker(null)}
            onClose={() => setReviewMarker(null)}
          />
        );
      })()}
      {hasAdsSection && (
        <div {...panelProps('ads')}>
          {mounted('ads') && (
            <>
      {adsLinks.length >= 2 && <SectionJumpNav label="Ad sections" links={adsLinks} />}

      {showProvisional && (
        <div id="provisional-ads-section" className="bg-card rounded-lg border border-border p-6 mb-6 scroll-mt-4">
          <h2 className={cardTitle}>{`Detected ads (${previewMarkers.length})`}</h2>
          <p role="note" className="mt-1 text-sm text-muted-foreground">
            {fullRunFollowsStream
              ? 'Provisional. Full processing replaces these markers.'
              : 'Provisional. These come from the streamed preview.'}
          </p>
          {streamPreview?.adsRemoved != null && streamPreview.adsSeconds != null && (
            <p className="mt-1 text-sm text-muted-foreground">
              {`${streamPreview.adsRemoved} ${streamPreview.adsRemoved === 1 ? 'ad' : 'ads'} removed, ${formatDuration(streamPreview.adsSeconds)} saved`}
            </p>
          )}
          <ul className="mt-3 space-y-2 text-sm">
            {previewMarkers.map((marker, i) => (
              <li key={`${marker.start}-${i}`} className="break-words">
                <span className="tabular-nums">{formatTimestamp(marker.start)} - {formatTimestamp(marker.end)}</span>
                {marker.reason && <span className="text-muted-foreground"> {marker.reason}</span>}
              </li>
            ))}
          </ul>
          <p className="mt-3 text-xs text-muted-foreground">
            {fullRunFollowsStream ? 'Corrections open after full processing.' : 'Process the episode to open corrections.'}
          </p>
        </div>
      )}

      {episode.adMarkers && episode.adMarkers.length > 0 && (
        <div id="detected-ads-section" className="bg-card rounded-lg border border-border p-6 mb-6 scroll-mt-4">
          <div className="mb-4">
            {/* Row 1: Title + Edit button */}
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className={cardTitle}>
                {`Detected ads (${adBlocks.length === episode.adMarkers.length
                  ? episode.adMarkers.length
                  : `${adBlocks.length} ${adBlocks.length === 1 ? 'block' : 'blocks'}, ${episode.adMarkers.length} segments`})${shortAskCount > 0 ? ` \u00b7 Short asks (${shortAskCount})` : ''}`}
              </h2>
              {episode.status === 'completed' && episode.transcript && (
                <div className="flex items-center gap-1.5 shrink-0">
                  <button
                    onClick={() => openEditorFresh(false)}
                    aria-label={showEditor ? 'Hide editor' : 'Edit ads'}
                    title={showEditor ? 'Hide editor' : 'Edit ads'}
                    className={`${btnBase} ${btnSecondary}`}
                  >
                    <Pencil className="w-4 h-4" aria-hidden="true" />
                    <span>{showEditor ? 'Hide editor' : 'Edit ads'}</span>
                  </button>
                  <button
                    onClick={() => openEditorFresh(true)}
                    aria-label="Add ad"
                    title="Add ad"
                    className={`${btnBase} ${btnPrimary}`}
                  >
                    <Plus className="w-4 h-4" aria-hidden="true" />
                    <span>Add ad</span>
                  </button>
                </div>
              )}
            </div>
            {/* Row 2: Detection stage info + time saved */}
            {(showPassCounts || showTimeSaved) && (
              <div className="mt-1 text-sm text-muted-foreground">
                {showPassCounts && (
                  <span>{episode.adsRemovedFirstPass} pass 1, {episode.adsRemovedVerification} pass 2</span>
                )}
                {showTimeSaved && (
                  <span className={hasPass2 ? 'ml-2' : ''}>
                    {hasPass2 ? '- ' : ''}{formatDuration(episode.timeSaved!)} time saved
                  </span>
                )}
              </div>
            )}
          </div>

          {hasVotableSponsorBlock && sbVoteBlock === 'disabled' && (
            <p className="text-xs text-muted-foreground mb-3">
              SponsorBlock voting is off.{' '}
              <Link to="/settings#youtube" className={`text-primary underline underline-offset-2 ${focusRing}`}>
                Enable in YouTube settings
              </Link>.
            </p>
          )}
          {hasVotableSponsorBlock && sbVoteBlock === 'no_user_id' && (
            <p className="text-xs text-warning mb-3">
              SponsorBlock voting needs a private user ID.{' '}
              <Link to="/settings#youtube" className={`text-primary underline underline-offset-2 ${focusRing}`}>
                Open YouTube settings
              </Link>.
            </p>
          )}

          {/* AdEditor for reviewing/editing ad detections. The Processed/Original toggle and "Add ad" button live
              inside the modal header so they stay reachable once the editor is open. */}
          {showEditor && episode.status === 'completed' && (
            <div className="mb-4" ref={editorRef}>
              <AdEditor
                detectedAds={detectedAds}
                audioDuration={episode.originalDuration ?? 0}
                audioUrl={audioUrl}
                audioMode={reviewMode}
                hasOriginal={!!episode.hasOriginalAudio}
                onAudioModeChange={setReviewMode}
                onCorrection={handleCorrection}
                onCorrectionAsync={handleCorrectionAsync}
                onClose={() => {
                  setShowEditor(false);
                  setCreateModeRequested(false);
                  if (savedScrollY !== null) {
                    setTimeout(() => window.scrollTo(0, savedScrollY), 0);
                    setSavedScrollY(null);
                  }
                }}
                selectedAdIndex={editorSelectedAdIndex}
                onSelectedAdIndexChange={setEditorSelectedAdIndex}
                createMode={createModeRequested}
              />
            </div>
          )}

          <div className="space-y-3">
            {adBlocks.map((block) => {
              const { key, members } = block;
              if (members.length === 1) return renderAdMarkerCard(members[0].marker, members[0].index);
              const open = openAdBlocks.has(key);
              const panelId = `${key}-panel`;
              const categories = [...new Set(members.map(({ marker }) => marker.category ?? ''))];
              return (
                <div key={key}>
                  <div className="p-3 bg-secondary/50 rounded-lg">
                    <div className="flex items-start gap-2 max-sm:flex-wrap max-sm:items-center">
                      <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2 max-sm:contents">
                        <div className="flex items-center gap-2 max-sm:order-1 sm:-order-1">
                          <span className="font-mono text-sm whitespace-nowrap">
                            {formatTimestamp(block.start)} - {formatTimestamp(block.end)}
                          </span>
                          <span className="font-mono text-sm text-muted-foreground whitespace-nowrap">
                            {formatDuration(block.end - block.start)}
                          </span>
                        </div>
                        <div className="max-sm:order-3 max-sm:flex max-sm:min-w-0 max-sm:basis-full max-sm:flex-wrap max-sm:items-center max-sm:gap-2 sm:contents">
                          <div className="flex items-center gap-2 empty:hidden sm:-order-2">
                            {episode.hasOriginalAudio && (
                              <AuditionPlayButton {...markerPlayProps}
                                playing={markerAudition.playingKey === key}
                                onClick={() => markerAudition.toggle(key, markerAudioUrl, block.start, block.end)}
                              />
                            )}
                          </div>
                          {categories.map((c) => (
                            <SegmentCategoryBadge key={c} category={c || null} />
                          ))}
                          {members.some(({ marker }) => marker.short_ask === true) && <ShortAskBadge />}
                        </div>
                      </div>
                      <button
                        type="button"
                        onClick={() => toggleAdBlock(key)}
                        aria-expanded={open}
                        aria-controls={panelId}
                        className={`shrink-0 max-sm:order-2 max-sm:ml-auto max-[359px]:text-xs whitespace-nowrap inline-flex items-center gap-1 min-h-11 sm:min-h-7 pointer-coarse:min-h-11 text-sm text-primary hover:underline ${focusRing}`}
                      >
                        {members.length} segments
                        <ChevronDown size={16} className={`transition-transform motion-reduce:transition-none ${open ? 'rotate-180' : ''}`} />
                      </button>
                    </div>
                  </div>
                  {open && (
                    <div id={panelId} className="mt-3 space-y-3 ml-4 sm:ml-6 border-l-2 border-border pl-3 min-w-0">
                      {members.map(({ marker, index }) => renderAdMarkerCard(marker, index))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {heldMarkers.length > 0 && (
        <div id="held-for-review-section" className="bg-card rounded-lg border border-warning/30 p-6 mb-6 scroll-mt-4" data-testid="held-for-review-section">
          <h2 className={`${cardTitle} mb-4`}>
            Held for review ({heldMarkers.length})
          </h2>
          <div className="space-y-3">
            {heldMarkers.map((segment, index) => {
              const correction = getAdCorrection(segment.start, segment.end);
              const holdTitle = holdReasonTitle(segment.hold_reason);
              const holdLabel = holdReasonLabel(segment.hold_reason);
              const confirmStatus = rowSaveStatus(segment, 'confirm');
              const trimmedStatus = rowSaveStatus(segment, 'confirm-trimmed');
              const rejectStatus = rowSaveStatus(segment, 'reject');
              const proposal = reviewerProposal(segment);
              const proposalText = proposal && proposalButtonText(segment, proposal);
              const heldKey = `held-${segment.start}-${segment.end}`;
              const heldPlaying = markerAudition.playingKey === heldKey;
              const originalAd = toOriginalAd(segment);
              const pass2Review = segment.pass2_hold_review;
              return (
                <div
                  key={index}
                  className="p-3 bg-warning/10 rounded-lg"
                >
                  <div className="flex items-start gap-2 max-sm:flex-wrap max-sm:items-center">
                    <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2 max-sm:contents">
                      <span className="font-mono text-sm whitespace-nowrap max-sm:order-1 sm:-order-1">
                        {formatTimestamp(segment.start)} - {formatTimestamp(segment.end)}
                      </span>
                      <div className="max-sm:order-3 max-sm:flex max-sm:min-w-0 max-sm:basis-full max-sm:flex-wrap max-sm:items-center max-sm:gap-2 sm:contents">
                        <div className="flex items-center gap-2 empty:hidden sm:-order-2">
                          {episode.hasOriginalAudio && (
                            <AuditionPlayButton {...markerPlayProps}
                              playing={heldPlaying}
                              onClick={() => markerAudition.toggle(heldKey, markerAudioUrl, segment.start, segment.end)}
                            />
                          )}
                          {/* Gone once decided, unless the server allows a wider window: then an approved
                              uncut row keeps it so the span can still change. A reject removes it. */}
                          {episode.hasOriginalAudio && ((!correction && !segment.approved)
                            || (isWidenedWindow(segment) && correction?.correction_type !== 'false_positive')) && (
                            <OpenEditorButton
                              onClick={() => setReviewMarker({ segment, key: heldKey, fromHeld: true })}
                              testId={`open-editor-held-${index}`}
                            />
                          )}
                        </div>
                        <SegmentCategoryBadge category={segment.category} />
                        {isKeepLike(segment.actionApplied) && <KeptBadge actionApplied={segment.actionApplied} />}
                        {segment.detection_stage && DETECTION_STAGE_META[segment.detection_stage] && (
                          <StageBadge stage={segment.detection_stage} />
                        )}
                        {segment.corroborated_by && CORROBORATION_META[segment.corroborated_by] && (
                          <span
                            className={`${badgeBase} ${CORROBORATION_CLASS}`}
                            title={CORROBORATION_META[segment.corroborated_by].title}
                          >
                            {CORROBORATION_META[segment.corroborated_by].label}
                          </span>
                        )}
                        <span
                          className={`${badgeBase} ${tint.warning}`}
                          title={holdTitle}
                        >
                          {holdLabel}
                        </span>
                        {segment.reviewer_verdict === 'inconclusive' && (
                          <span
                            className={`${badgeBase} ${tint.neutral}`}
                            title={segment.reviewer_reasoning || 'Reviewer abstained; marker remains held'}
                          >
                            Reviewer abstained
                          </span>
                        )}
                        {(correction || segment.approved) && (
                          <span className={`${badgeBase} ${
                            segment.approved || correction?.correction_type === 'confirm'
                              ? tint.success
                              : tint.warning
                          }`}>
                            {correction?.correction_type === 'confirm' ? correctionBadgeLabel(correction)
                             : segment.approved ? 'Confirmed'
                             : correction ? correctionBadgeLabel(correction) : 'Not ad'}
                          </span>
                        )}
                      </div>
                    </div>
                    <span className="shrink-0 max-sm:order-2 max-sm:ml-auto max-[359px]:text-xs inline-flex items-center min-h-7 pointer-coarse:min-h-11 text-sm text-muted-foreground whitespace-nowrap" title={formatConfidenceTitle(segment)}>
                      {formatConfidence(segment)}
                    </span>
                  </div>
                  <p className="text-sm text-muted-foreground mt-1" data-testid={`held-why-${index}`}>
                    {holdTitle}
                  </p>
                  {segment.validation?.flags && segment.validation.flags.length > 0 && (
                    <p className="text-sm text-warning mt-2">
                      {segment.validation.flags.join(', ')}
                    </p>
                  )}
                  <CarvedFromHint segment={segment} />
                  {audioReviewLine(segment.audioReview)}
                  {segment.reason && (
                    <p className="text-sm text-muted-foreground mt-1">
                      <span className="font-medium">Match:</span>{' '}
                      {segment.reason}
                    </p>
                  )}
                  {(segment.hold_reason === 'reviewer_contradiction'
                    || segment.hold_reason === 'reviewer_boundary_conflict'
                    || segment.hold_reason === 'reviewer_inconclusive_bounds'
                    || segment.hold_reason === 'reviewer_failed'
                    || segment.hold_reason === 'reviewer_reject_conflict'
                    || segment.reviewer_verdict === 'inconclusive')
                    && segment.reviewer_reasoning && (
                    <p className="text-sm text-muted-foreground mt-1">
                      <span className="font-medium">Reviewer:</span>{' '}
                      {segment.reviewer_reasoning}
                    </p>
                  )}
                  {pass2Review && (
                    <p className="text-sm text-muted-foreground mt-1">
                      <span className="font-medium">
                        Pass-2 review of {formatTimestamp(pass2Review.span[0])}-{formatTimestamp(pass2Review.span[1])}:
                      </span>{' '}
                      {pass2Review.verdict}. {pass2Review.reason}
                    </p>
                  )}
                  {heldOverlaps[index]?.map(({ other, same }, k) => {
                    const o = heldMarkers[other];
                    const span = `${formatTimestamp(o.start)} - ${formatTimestamp(o.end)}`;
                    return (
                      <div
                        key={other}
                        className="mt-2 text-sm text-warning"
                        data-testid={k === 0 ? `overlap-warning-${index}` : `overlap-warning-${index}-${k}`}
                      >
                        {same
                          ? `Same audio as the held span ${span}. Deciding one decides both.`
                          : `Overlaps the held span ${span}.`}
                      </div>
                    );
                  })}
                  {(correction?.correction_type === 'confirm' || correction?.correction_type === 'boundary_adjustment' || segment.approved) && (
                    <p className="mt-2 text-sm text-muted-foreground" data-testid={`held-result-${index}`}>
                      {!segment.approved && correction?.correction_type === 'boundary_adjustment'
                        ? `Adjusted to ${formatTimestamp(correction.corrected_bounds?.start ?? segment.start)} - ${formatTimestamp(correction.corrected_bounds?.end ?? segment.end)}. Not cut yet.`
                        : segment.reviewer_original_start != null && segment.reviewer_original_end != null
                        && (Math.abs(segment.reviewer_original_start - segment.start) > 0.05
                          || Math.abs(segment.reviewer_original_end - segment.end) > 0.05)
                        ? `Confirmed ${formatTimestamp(segment.start)} - ${formatTimestamp(segment.end)} (was ${formatTimestamp(segment.reviewer_original_start)} - ${formatTimestamp(segment.reviewer_original_end)}). Not cut yet.`
                        : `Confirmed ${formatTimestamp(segment.start)} - ${formatTimestamp(segment.end)}. Not cut yet.`}
                    </p>
                  )}
                  {!segment.approved && correction?.correction_type === 'boundary_adjustment' && (
                    <div className="flex flex-col sm:flex-row gap-2 mt-3">
                      <button
                        onClick={() => handleCorrection({ type: 'reject', originalAd })}
                        disabled={correctionMutation.isPending || reprocessBlocked}
                        data-testid={`dismiss-${index}`}
                        className={`flex-1 sm:flex-none ${rowActionBtn} ${btnClass(rejectStatus, `${btnDestructive} active:bg-destructive/80`)} ${focusRing}`}
                      >
                        {btnLabel(rejectStatus, rejectLabel(segment.category))}
                      </button>
                    </div>
                  )}
                  {!correction && !segment.approved && (
                    <div className="flex flex-col sm:flex-row gap-2 mt-3">
                      <DemoDisabled>
                        <button
                          onClick={() => {
                            if (oneTapRecut) {
                              pendingRecutRef.current = true;
                            }
                            handleCorrection({ type: 'confirm', originalAd });
                          }}
                          disabled={correctionMutation.isPending || reprocessBlocked}
                          data-testid={`approve-recut-${index}`}
                          className={`flex-1 sm:flex-none ${rowActionBtn} ${btnClass(confirmStatus, btnPrimary)} ${focusRing}`}
                        >
                          {btnLabel(confirmStatus, oneTapRecut ? 'Confirm and recut' : confirmLabel(segment.category))}
                        </button>
                      </DemoDisabled>
                      {proposal && proposalText && (
                        <DemoDisabled>
                          <button
                            onClick={() => {
                              if (oneTapRecut) {
                                pendingRecutRef.current = true;
                              }
                              handleCorrection({
                                type: 'confirm',
                                originalAd,
                                adjustedStart: proposal.start,
                                adjustedEnd: proposal.end,
                              });
                            }}
                            disabled={correctionMutation.isPending || reprocessBlocked}
                            data-testid={`approve-trimmed-${index}`}
                            title={proposalText.title}
                            className={`flex-1 sm:flex-none ${rowActionBtn} ${btnClass(trimmedStatus, btnSecondary)} ${focusRing}`}
                          >
                            {btnLabel(trimmedStatus, proposalText.label)}
                          </button>
                        </DemoDisabled>
                      )}
                      {!episode.hasOriginalAudio
                        && (confirmStatus === 'success' || trimmedStatus === 'success' || rejectStatus === 'success') && (
                        <span className="text-xs text-muted-foreground italic self-center">
                          Saved - applies on next reprocess
                        </span>
                      )}
                      <DemoDisabled>
                        <button
                          onClick={() => handleCorrection({ type: 'reject', originalAd })}
                          disabled={correctionMutation.isPending || reprocessBlocked}
                          data-testid={`dismiss-${index}`}
                          className={`flex-1 sm:flex-none ${rowActionBtn} ${btnClass(rejectStatus, `${btnDestructive} active:bg-destructive/80`)} ${focusRing}`}
                        >
                          {btnLabel(rejectStatus, rejectLabel(segment.category))}
                        </button>
                      </DemoDisabled>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
          {episode.hasOriginalAudio && approvedHeldCount > 0 && (
            <div className="mt-4 pt-4 border-t border-warning/20 flex justify-end">
              <DemoDisabled>
                <button
                  onClick={() => handleReprocess('recut')}
                  disabled={correctionMutation.isPending || reprocessBlocked}
                  data-testid="apply-approved-recut"
                  className={`w-full sm:w-auto ${rowActionBtn} ${btnPrimary} ${focusRing}`}
                >
                  {`Apply ${approvedHeldCount} confirmed and recut`}
                </button>
              </DemoDisabled>
            </div>
          )}
        </div>
      )}

      {episode.keptMarkers && episode.keptMarkers.length > 0 && (
        <div id="kept-segments-section" className="mb-6 scroll-mt-4" data-testid="kept-segments-section">
          <CollapsibleSection
            title={keptSectionTitle(episode.keptMarkers)}
            subtitle="Detected, and left in the audio by your category actions"
            defaultOpen={false}
            storageKey="episode-kept-segments"
          >
            <div className="space-y-3">
              {episode.keptMarkers.map((segment, index) => (
                <div
                  key={index}
                  className="p-3 bg-secondary/50 rounded-lg"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    {episode.hasOriginalAudio && (
                      <AuditionPlayButton {...markerPlayProps}
                        label="this segment"
                        playing={markerAudition.playingKey === `kept-${segment.start}-${segment.end}`}
                        onClick={() => markerAudition.toggle(
                          `kept-${segment.start}-${segment.end}`,
                          markerAudioUrl,
                          segment.start,
                          segment.end,
                        )}
                      />
                    )}
                    <span className="font-mono text-sm">
                      {formatTimestamp(segment.start)} - {formatTimestamp(segment.end)}
                    </span>
                    <SegmentCategoryBadge category={segment.category} />
                    <KeptBadge actionApplied={segment.actionApplied} />
                  </div>
                  {audioReviewLine(segment.audioReview)}
                </div>
              ))}
            </div>
          </CollapsibleSection>
        </div>
      )}

      {episode.rejectedAdMarkers && episode.rejectedAdMarkers.length > 0 && (
        <div id="detections-not-cut-section" className="mb-6 scroll-mt-4">
          <CollapsibleSection
            title={`Detections not cut (${episode.rejectedAdMarkers.length})`}
            subtitle="Flagged but kept in audio"
            defaultOpen={true}
            storageKey="episode-rejected-detections"
          >
          <p className="text-sm text-muted-foreground mb-4">
            Left in the audio: rejected by validation or marked not an ad.
          </p>
          <div className="space-y-3">
            {episode.rejectedAdMarkers.map((segment, index) => (
              <div
                key={index}
                className="p-3 bg-destructive/10 rounded-lg"
              >
                {(() => {
                  const correction = getAdCorrection(segment.start, segment.end);
                  const confirmStatus = rowSaveStatus(segment, 'confirm');
                  const rejectStatus = rowSaveStatus(segment, 'reject');
                  const rejectedKey = `rejected-${segment.start}-${segment.end}`;
                  const originalAd = toOriginalAd(segment);
                  const rejectedPlaying = markerAudition.playingKey === rejectedKey;
                  const verdictRefused = isKeepLike(segment.actionApplied);
                  const keptByPick = isKeptByCategory(segment.category, segment.actionApplied, segmentActions);
                  const categoryLeftIn = keptByPick
                    || (verdictRefused && resolveCategoryAction(segment.category, segmentActions) === null);
                  return (
                    <>
                      <div className="flex items-start gap-2 max-sm:flex-wrap max-sm:items-center">
                        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2 max-sm:contents">
                          <span className="font-mono text-sm whitespace-nowrap max-sm:order-1 sm:-order-1">
                            {formatTimestamp(segment.start)} - {formatTimestamp(segment.end)}
                          </span>
                          <div className="max-sm:order-3 max-sm:flex max-sm:min-w-0 max-sm:basis-full max-sm:flex-wrap max-sm:items-center max-sm:gap-2 sm:contents">
                            <div className="flex items-center gap-2 empty:hidden sm:-order-2">
                              {episode.hasOriginalAudio && (
                                <AuditionPlayButton {...markerPlayProps}
                                  playing={rejectedPlaying}
                                  onClick={() => markerAudition.toggle(rejectedKey, markerAudioUrl, segment.start, segment.end)}
                                />
                              )}
                              {episode.hasOriginalAudio && (!correction || correction.correction_type === 'false_positive') && (
                                <OpenEditorButton
                                  onClick={() => setReviewMarker({ segment, key: rejectedKey, fromHeld: false })}
                                  testId={`open-editor-rejected-${index}`}
                                />
                              )}
                            </div>
                            <SegmentCategoryBadge category={segment.category} />
                            {isKeepLike(segment.actionApplied) && <KeptBadge actionApplied={segment.actionApplied} />}
                            <span className={`${badgeBase} ${tint.destructive}`}>
                              Not cut
                            </span>
                            {segment.reviewer_verdict === 'reject' && (
                              <span className={`${badgeBase} ${tint.destructive}`} title={segment.reviewer_reasoning || 'Rejected by reviewer'}>
                                Reviewer: rejected
                              </span>
                            )}
                            {segment.reviewer_verdict === 'failure' && segment.source === 'reviewer' && (
                              <span className={`${badgeBase} ${tint.neutral}`} title="Reviewer LLM call failed; validator decision kept">
                                Reviewer: skipped
                              </span>
                            )}
                            {correction && (
                              <span className={`${badgeBase} ${
                                correction.correction_type === 'confirm'
                                  ? tint.success
                                  : tint.warning
                              }`}>
                                {correctionBadgeLabel(correction)}
                              </span>
                            )}
                          </div>
                        </div>
                        <span className="shrink-0 max-sm:order-2 max-sm:ml-auto max-[359px]:text-xs inline-flex items-center min-h-7 pointer-coarse:min-h-11 text-sm text-muted-foreground whitespace-nowrap" title={formatConfidenceTitle(segment)}>
                          {formatConfidence(segment)}
                        </span>
                      </div>
                      {segment.validation?.flags && segment.validation.flags.length > 0 && (
                        <p className="text-sm text-destructive mt-2">
                          {segment.validation.flags.join(', ')}
                        </p>
                      )}
                      <CarvedFromHint segment={segment} />
                      {audioReviewLine(segment.audioReview)}
                      {segment.reason && (
                        <ExpandableText
                          label="match"
                          className="text-sm text-muted-foreground mt-1"
                        >
                          {segment.reason}
                        </ExpandableText>
                      )}
                      {segment.autoClosed && (
                        <AutoClosedNote
                          reason={segment.closedHoldReason}
                          className="mt-2 block text-sm text-muted-foreground"
                          testId={`rejected-auto-closed-${index}`}
                        />
                      )}
                      {!correction && (keptByPick || verdictRefused) && (
                        <p className="text-sm text-muted-foreground mt-2" data-testid={`rejected-kept-hint-${index}`}>
                          {categoryLeftIn
                            ? 'Left in by its category. Change it in the editor to cut this span.'
                            : 'This category is not left in. Recut the episode to apply it.'}
                        </p>
                      )}
                      {!correction && !keptByPick && !verdictRefused && (
                        <div className="flex flex-col sm:flex-row gap-2 mt-3">
                          <DemoDisabled>
                            <button
                              type="button"
                              onClick={() => handleCorrection({ type: 'confirm', originalAd })}
                              disabled={correctionBusy || reprocessBlocked}
                              title={reprocessBlockedReason ?? undefined}
                              className={`flex-1 sm:flex-none ${rowActionBtn} ${btnClass(confirmStatus, btnPrimary)} ${focusRing}`}
                            >
                              {btnLabel(confirmStatus, confirmLabel(segment.category))}
                            </button>
                          </DemoDisabled>
                          <DemoDisabled>
                            <button
                              type="button"
                              onClick={() => handleCorrection({ type: 'reject', originalAd })}
                              disabled={correctionBusy || reprocessBlocked}
                              title={reprocessBlockedReason ?? undefined}
                              className={`flex-1 sm:flex-none ${rowActionBtn} ${btnClass(rejectStatus, `${btnDestructive} active:bg-destructive/80`)} ${focusRing}`}
                            >
                              {btnLabel(rejectStatus, rejectLabel(segment.category))}
                            </button>
                          </DemoDisabled>
                        </div>
                      )}
                      {correction && (
                        <div className="flex flex-col sm:flex-row gap-2 mt-3">
                          {correction.correction_type === 'false_positive' && !keptByPick && !verdictRefused && (
                            <DemoDisabled>
                              <button
                                type="button"
                                onClick={() => handleCorrection({ type: 'confirm', originalAd })}
                                disabled={correctionBusy || reprocessBlocked}
                                title={reprocessBlockedReason ?? undefined}
                                className={`flex-1 sm:flex-none ${rowActionBtn} ${btnClass(confirmStatus, btnPrimary)} ${focusRing}`}
                              >
                                {btnLabel(confirmStatus, confirmLabel(segment.category))}
                              </button>
                            </DemoDisabled>
                          )}
                          {correction.correction_type === 'confirm' && episode.hasOriginalAudio && (
                            <DemoDisabled>
                              <button
                                type="button"
                                onClick={() => handleReprocess('recut')}
                                disabled={correctionBusy || reprocessBlocked}
                                title={reprocessBlockedReason ?? 'Recut the audio now so this segment is cut'}
                                className={`flex-1 sm:flex-none ${rowActionBtn} ${btnPrimary} ${focusRing}`}
                              >
                                Recut now
                              </button>
                            </DemoDisabled>
                          )}
                          <DemoDisabled>
                            <button
                              type="button"
                              onClick={() => deleteCorrectionMutation.mutate(correction.id)}
                              disabled={correctionBusy || reprocessBlocked}
                              title={reprocessBlockedReason ?? REMOVE_CORRECTION_TITLE}
                              data-testid={`remove-correction-rejected-${index}`}
                              className={`flex-1 sm:flex-none ${rowActionBtn} ${btnSecondary} ${focusRing}`}
                            >
                              {isDeletingCorrection(correction.id) ? 'Removing...' : 'Remove correction'}
                            </button>
                          </DemoDisabled>
                        </div>
                      )}
                    </>
                  );
                })()}
              </div>
            ))}
          </div>
          </CollapsibleSection>
        </div>
      )}

      {hasCueSection && (
        <div id="cue-matches-section" className="mb-6 scroll-mt-4">
          <CueDetectionsSection
            slug={slug!}
            episodeId={episodeId!}
            detections={episode.cueDetections!}
          />
        </div>
      )}
      {candidatesBlock}
              {ratingBlock}
            </>
          )}
        </div>
      )}

      {hasTranscriptSection && (
        <div {...panelProps('transcript')}>
          {mounted('transcript') && (
            <div id="transcript-section" className="scroll-mt-4">
              <TranscriptViewer slug={slug!} episodeId={episodeId!} episode={episode} focusTime={focusTime} />
            </div>
          )}
        </div>
      )}

      {hasProcessingSection && (
        <div {...panelProps('processing')}>
          {mounted('processing') && (
            <TabPanelCard title="Processing">
              <SectionJumpNav label="Processing sections" links={processingLinks} />
              <div className="space-y-6">
                <section id="processing-stats-section" className="scroll-mt-4" aria-labelledby="processing-stats-heading">
                  <h3 id="processing-stats-heading" className={subHeading}>Processing stats</h3>
                  <p className="text-sm text-muted-foreground mb-3">What each run downloaded, detected, and cut</p>
                  <ProcessingRunsTable runs={episode.processingRuns!} rssDuration={episode.rssDuration} feedType={feed?.feedType} />
                </section>
                <section id="logs-section" className="scroll-mt-4" aria-labelledby="logs-heading">
                  <h3 id="logs-heading" className={subHeading}>Logs</h3>
                  <p className="text-sm text-muted-foreground mb-3">Saved logs for each run</p>
                  <EpisodeLogsCard slug={slug!} episodeId={episodeId!} runs={episode.processingRuns!} />
                </section>
              </div>
            </TabPanelCard>
          )}
        </div>
      )}

      {!hasAdsSection && candidatesBlock}
      {!hasAdsSection && ratingBlock}

    </div>
  );
}

// Keyed on the episode so per-episode transient state does not carry over when
// Newer/Older swaps the episode under the same route.
export function KeyedEpisodeDetail() {
  const { slug, episodeId } = useParams<{ slug: string; episodeId: string }>();
  return <EpisodeDetail key={`${slug ?? ''}/${episodeId ?? ''}`} />;
}

export default EpisodeDetail;
