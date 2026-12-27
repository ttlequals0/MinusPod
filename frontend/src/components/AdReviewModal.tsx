import { formatPercent } from '../utils/format';
import { mediaUrl } from '../utils/mediaUrl';
import { DEMO_AUDIO_TOOLTIP } from '../demo/copy';
import { useDraftClose } from '../hooks/useDraftClose';
import { useFeedSegmentActions } from '../hooks/useFeedSegmentActions';
import { isTopDialog, useEscape, useFocusTrap } from './Modal';
import SpanEditorFooter from './SpanEditorFooter';
import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertCircle, Plus, RotateCcw } from 'lucide-react';
import CloseButton from './CloseButton';
import WaveSurfer from 'wavesurfer.js';
import RegionsPlugin from 'wavesurfer.js/dist/plugins/regions.esm.js';
import { getErrorMessage } from '../api/client';
import { getTranscriptSpan } from '../api/feeds';
import { startEpisodeRecut } from '../pages/patterns/useDetectionCorrections';
import { getSponsors } from '../api/sponsors';
import SplitMarkerModal from './SplitMarkerModal';
import { SponsorInput, type SponsorOption } from './ad-editor/SponsorInput';
import { Pin } from './ad-editor/Pin';
import { usePeaks } from './ad-editor/usePeaks';
import { usePeakSlice } from './ad-editor/usePeakSlice';
import { useWaveformWindow } from './ad-editor/useWaveformWindow';
import TextSelectionPanel, { type TextRun, runKey } from './ad-editor/TextSelectionPanel';
import TransportBar from './ad-editor/TransportBar';
import ZoomControl from './ad-editor/ZoomControl';
import { WindowScrubber } from './ad-editor/WindowScrubber';
import { WaveformError, WaveformLoading } from './ad-editor/WaveformStatus';
import { edgeBtn } from './ad-editor/controlStyles';
import {
  formatTime,
  commitTimeInput,
  timeInputKeyDown,
  getThemeWaveformColors,
} from '../utils/adReviewHelpers';
import Checkbox from './Checkbox';
import { useUiPref } from '../utils/uiPrefs';
import {
  SEGMENT_CATEGORIES,
  SEGMENT_CATEGORY_DESCRIPTIONS,
  SEGMENT_CATEGORY_LABELS,
  confirmLabel,
  isKeepLike,
  isKeptByCategory,
  rejectLabel,
  resolveCategoryAction,
  type SegmentCategory,
} from '../utils/segmentCategory';
import { btnBase, btnPrimary, btnOutline, btnDestructive } from './buttonStyles';
import { focusRing, inputBase, selectBase, textareaBase, labelBase, filterLabel } from './fieldStyles';
import { tint } from './badgeStyles';
import { apiUrl } from '../urlPrefix';
import { DemoDisabled } from './DemoDisabled';
import { IS_DEMO } from '../demo/flag';
import { MODE_CAPABILITIES, type AdReviewMode } from './adReviewModes';

// Shape used by the per-episode AdEditor: enough to render the waveform editor for one detected ad and
// submit a correction back.
export interface AdReviewItem {
  podcastSlug: string;
  episodeId: string;
  start: number;
  end: number;
  sponsor: string | null;
  reason: string | null;
  confidence: number | null;
  detectionStage: string | null;
  patternId: number | null;
  correctedBounds: { start: number; end: number } | null;
  // Null when the detector left it uncategorized (resolves as Sponsor).
  category?: SegmentCategory | null;
  // 'keep' when the feed's category action leaves this span in the audio.
  actionApplied?: string | null;
}

export interface AdReviewSubmit {
  kind: 'confirm' | 'reject' | 'adjust' | 'recategorize';
  adjustedStart?: number;
  adjustedEnd?: number;
  sponsor?: string;
  // recategorize only; null clears the category back to uncategorized.
  category?: SegmentCategory | null;
  // Held editor only: "Save, cut later" asks the host not to chain the
  // one-tap recut, even when this save completes the review set.
  cutLater?: boolean;
}

export interface AdCreateSubmit {
  kind: 'create';
  start: number;
  end: number;
  sponsor: string;
  textTemplate: string;
  scope: 'podcast' | 'global';
  reason: string;
  // null means the user left it Uncategorized (resolves as Sponsor).
  category: SegmentCategory | null;
}

type RunStatus = 'pending' | 'saved' | 'failed';

// Same key format TextSelectionPanel uses, so saved-run lookups agree.
const runStatusKey = runKey;

interface Props {
  item: AdReviewItem;
  onClose: () => void;
  // Called when the user confirms / rejects / adjusts. The host owns the
  // queue (or single-item) lifecycle; this component just emits intent.
  onSubmit: (s: AdReviewSubmit) => void;
  // Skip = advance UI without mutating DB.
  onSkip: () => void;
  // Hides the "& Next" button text when there's no queue.
  hasNext?: boolean;
  // Audio mode: 'processed' plays the post-cut file, 'original' plays the
  // retained pre-cut file. Original is forced in create mode (you can't
  // mark a new ad on already-cut audio).
  audioMode?: 'processed' | 'original';
  onAudioModeChange?: (m: 'processed' | 'original') => void;
  hasOriginal?: boolean;
  processedAudioUrl?: string | null;
  // Optional: total episode duration so create mode can default
  // end-of-selection to the end of the file.
  episodeDuration?: number;
  // 'review' (default) is the existing flow; 'create' is net-new-ad mode against the original audio: empty
  // boundaries, editable sponsor and text_template, and a different submit signature via onCreate.
  mode?: AdReviewMode;
  // 'span' edits one region on the original audio and saves it through
  // onSaveSpan; a rejection's message is shown beside the action.
  onSaveSpan?: (s: { start: number; end: number }) => Promise<void>;
  // `meta.silent` marks a multi-span run: the host defers its closing side
  // effects until onCreateDone fires once every run has saved.
  onCreate?: (s: AdCreateSubmit, meta?: { silent?: boolean }) => Promise<void> | void;
  // Fires once after a multi-span submit's last run saves. Single-run create
  // closes from its own onCreate call instead.
  onCreateDone?: () => void;
  // Optional: surface a "+ Add new ad" entry inside the modal so the
  // user can switch into create mode without closing the modal first.
  onAddNew?: () => void;
  // Optional hard window for the selection. Held/not-cut review files a trimmed confirm and the corrections
  // API rejects bounds outside the detected span (plus 0.5s tolerance); enforcing it here keeps the display
  // honest instead of silently clamping at submit.
  boundsWindow?: { min: number; max: number };
  // Detected Ads opens already-cut ads, where a plain confirm has nothing
  // to do; the host disables it and only adjust/reject apply.
  hideConfirm?: boolean;
  // Called after the in-modal Split saves. When absent the modal refreshes
  // queries and triggers the recut itself, then closes.
  onSplitSaved?: (result: { markerCount: number; patternIds: number[] }) => void;
  // Set when the editor was opened from the Held for review section: the
  // copy says why the span is held and that saving approves without cutting.
  heldContext?: { reasonLabel: string; approved: boolean };
}

// Cap the default visible window: some heuristic detections (notably post-roll) flag dozens of minutes as one
// "ad", which would squeeze the whole episode into the fit-zoom view. Six minutes gives context; the user can
// still zoom out.
const DEFAULT_MAX_WINDOW_SECONDS = 360;
const WINDOW_STEP_SECONDS = 60;
// Padding on each side of a detected ad's pins when the modal opens in
// review mode. Small enough to show boundary detail; user can expand via
// wheel-zoom, the +1m buttons, or by typing far-away timestamps.
const CONTEXT_SECONDS = 30;
const MIN_AD_DURATION = 1.0;
const ADD_AD_HINT = ' To cover more audio, use Add ad.';

// 12.5 to '12.5', 60.0 to '60'.
// Shown limits round inward to a tenth of a second, so the text never promises more than the server accepts.
const EDGE_EPS = 1e-6;
const tenthsIn = (w: { min: number; max: number }) => ({
  min: Math.ceil((w.min - EDGE_EPS) * 10) / 10,
  max: Math.floor((w.max + EDGE_EPS) * 10) / 10,
});
const formatLimit = (seconds: number) => {
  const tenths = Math.round(Math.max(0, seconds) * 10);
  if (tenths % 10 === 0) {
    const t = tenths / 10;
    return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, '0')}`;
  }
  const t = Math.floor(tenths / 10);
  return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, '0')}.${tenths % 10}`;
};

function CategoryOptions() {
  return (
    <>
      <option value="">Uncategorized (counts as Sponsor)</option>
      {SEGMENT_CATEGORIES.map((c) => (
        <option key={c} value={c} title={SEGMENT_CATEGORY_DESCRIPTIONS[c]}>
          {SEGMENT_CATEGORY_LABELS[c]}
        </option>
      ))}
    </>
  );
}

// Playhead cursor: ref-driven DOM updates from the RAF loop, not React state, so it updates at 60fps without
// re-rendering the modal tree (which fights wavesurfer and the regions plugin).

// ----------------------------------------------------------------------

function AdReviewModal({
  item, onClose, onSubmit, onSkip, hasNext = false,
  audioMode = 'original', onAudioModeChange, hasOriginal = true,
  processedAudioUrl, episodeDuration,
  mode = 'review', onCreate, onCreateDone, onAddNew, boundsWindow, onSaveSpan,
  hideConfirm = false, onSplitSaved, heldContext,
}: Props) {
  const caps = MODE_CAPABILITIES[mode];
  const heading = mode === 'review' && heldContext ? `Held for review: ${heldContext.reasonLabel}` : caps.heading;
  const dialogRef = useRef<HTMLDivElement>(null);
  useFocusTrap(dialogRef, true);
  const containerRef = useRef<HTMLDivElement>(null);   // waveform host
  const overlayRef = useRef<HTMLDivElement>(null);     // relative wrapper around waveform + pins
  const cursorRef = useRef<HTMLDivElement>(null);      // playhead, position-updated from RAF
  const scrubberRef = useRef<HTMLDivElement>(null);    // full-episode play scrubber (seeks audio)
  const waveformScrollRef = useRef<HTMLDivElement>(null);
  const audioRef = useRef<HTMLAudioElement>(null);
  // The timeupdate listener that stops "Play selection" at the ad END. Held in
  // a ref so togglePlay/stopPlayback can cancel it, otherwise a stale listener
  // would pause unrelated playback the next time the playhead crosses adEnd.
  const selectionStopRef = useRef<(() => void) | null>(null);
  const wsRef = useRef<WaveSurfer | null>(null);
  const regionsRef = useRef<ReturnType<typeof RegionsPlugin.create> | null>(null);
  const adRegionRef = useRef<ReturnType<InstanceType<typeof RegionsPlugin>['addRegion']> | null>(null);

  // Defaults for Reset, derived from the original detection. Create mode spans the entire episode so any moment
  // can be pinned without zooming; review mode centers on the ad with a small context margin.
  const defaults = useMemo(() => {
    const fullDuration = Math.max(0, episodeDuration ?? 0);
    const safeEnd = fullDuration > 0 ? fullDuration : DEFAULT_MAX_WINDOW_SECONDS;
    if (caps.fullEpisodeWindow) {
      return {
        windowStart: 0,
        windowEnd: safeEnd,
        adStart: 0,
        adEnd: Math.min(60, safeEnd),
      };
    }
    const windowStart = Math.max(0, item.start - CONTEXT_SECONDS);
    const naturalEnd = item.end + CONTEXT_SECONDS;
    const cappedEnd = windowStart + DEFAULT_MAX_WINDOW_SECONDS;
    return {
      windowStart,
      windowEnd: Math.min(naturalEnd, cappedEnd, safeEnd),
      adStart: (item.correctedBounds ?? item).start,
      adEnd: (item.correctedBounds ?? item).end,
    };
  }, [caps, episodeDuration, item]);

  // Whole-episode duration the windowed waveform spans. Falls back to the
  // default cap when the episode length is unknown so the window math has a
  // finite total to slice against.
  const rawDuration = Math.max(0, episodeDuration ?? 0);
  const totalDuration = rawDuration > 0 ? rawDuration : DEFAULT_MAX_WINDOW_SECONDS;

  const ZOOM_MIN = 1;
  // Review mode opens zoomed onto the ad and the user can zoom deep into
  // boundary detail on long episodes, so allow the same deep zoom the cue
  // editor uses.
  const ZOOM_MAX = 500;

  // Derive the opening view from the detection-derived defaults: center on
  // the default window and pick a zoom that frames it. Create mode's default
  // window is the whole episode -> ~1x; review mode is a tight window -> zoomed.
  const initialCenter = (defaults.windowStart + defaults.windowEnd) / 2;
  const initialZoom = Math.max(
    1,
    totalDuration / Math.max(0.001, defaults.windowEnd - defaults.windowStart),
  );

  // Playhead time mirrored into a ref so a zoom can recenter on the live
  // cursor without re-running the RAF loop. Seeded at the initial center so a
  // zoom BEFORE playback (currentTime still 0) recenters on the ad, not t=0.
  const playheadRef = useRef(initialCenter);
  const {
    zoom, setZoom, zoomIn, zoomOut, windowStart, windowEnd, windowCenter,
    setWindowCenter, reset: resetWindow,
  } = useWaveformWindow(
    totalDuration, initialCenter, playheadRef, ZOOM_MIN, ZOOM_MAX, initialZoom,
  );

  const [spanSaving, setSpanSaving] = useState(false);
  const [spanError, setSpanError] = useState<string | null>(null);
  const [adStart, setAdStart] = useState(defaults.adStart);
  const [adEnd, setAdEnd] = useState(defaults.adEnd);
  // String mirror of the timestamp inputs. Lets the user type partial
  // values (`0:3`) without each keystroke being clobbered by a parent
  // numeric update. Commits to adStart/adEnd on blur or Enter.
  const [startInput, setStartInput] = useState(() => formatTime(defaults.adStart));
  const [endInput, setEndInput] = useState(() => formatTime(defaults.adEnd));

  const [isPlaying, setIsPlaying] = useState(false);
  const [currentTime, setCurrentTime] = useState(0);
  const [playbackRate, setPlaybackRate] = useState(1);
  // Bumped by resetView to force a clean re-fetch of peaks. Belt-and-suspenders
  // so Reset always lands a known-good state.
  const [resetTick, setResetTick] = useState(0);
  // Fetch the whole episode's peaks ONCE and slice the visible window out
  // client-side (windowPeaks below). Re-fetching per window would null `peaks`
  // on every zoom/pan tick, flashing the pins and waveform.
  const { peaks, peakResolutionMs, peaksError, loading: peaksLoading, retry: retryPeaks } = usePeaks(
    item.podcastSlug,
    item.episodeId,
    0,
    totalDuration,
    resetTick,
  );
  const [playWhileDrag, setPlayWhileDrag] = useUiPref('adInboxPlayWhileDragging');
  const wasPlayingBeforeDragRef = useRef(false);
  // Save the playhead position before a pin drag (with playWhileDrag) so
  // we can put it back where the user was listening, instead of stranding
  // it at the new pin position.
  const positionBeforePinDragRef = useRef<number | null>(null);
  const [sponsorInput, setSponsorInput] = useState(item.sponsor ?? '');
  const [showSponsorPrompt, setShowSponsorPrompt] = useState(!item.sponsor);
  // Review-mode Split: opens the same split editor Detected Ads uses, on
  // this marker's detected bounds.
  const [showSplit, setShowSplit] = useState(false);
  const queryClient = useQueryClient();
  // Sponsor catalog for the SponsorInput combobox in create mode. Cached
  // under the same ['sponsors'] key PatternDetailModal uses, so remounting
  // the modal (every ad step) reuses the cached list instead of refetching.
  const sponsorsQuery = useQuery({ queryKey: ['sponsors'], queryFn: () => getSponsors() });
  const sponsorsData = sponsorsQuery.data;
  const sponsorOptions: SponsorOption[] = useMemo(
    () => (sponsorsData ?? []).map((s) => ({ id: s.id, name: s.name })),
    [sponsorsData],
  );
  // Create-mode only: a text template the user can edit before submit.
  // Left empty here so the host can wire a transcript-span fetch into it.
  const [textTemplateInput, setTextTemplateInput] = useState('');
  const [scopeInput, setScopeInput] = useState<'podcast' | 'global'>('podcast');
  const [categoryInput, setCategoryInput] = useState<SegmentCategory | ''>('');
  // Review-mode category is held locally so the pick stays on screen; the
  // prop only catches up when the list refetches.
  const [reviewCategory, setReviewCategory] = useState<SegmentCategory | ''>(
    (item.category ?? '') as SegmentCategory | '');
  const segmentActions = useFeedSegmentActions(caps.categoryField ? item.podcastSlug : null);
  const [reasonInput, setReasonInput] = useState('');
  // 'audio' uses the waveform + pins, 'text' uses transcript selection.
  // adStart/adEnd are shared across modes so toggling preserves work.
  const [inputMode, setInputMode] = useState<'audio' | 'text'>('audio');
  const textModeActive = caps.createFields && inputMode === 'text';
  // True once the user has committed a text-mode selection; suppresses the
  // audio-mode transcript-span fetch from clobbering the user's chosen text
  // when they toggle back to audio for fine-tuning.
  const textTemplateFromSelectionRef = useRef(false);
  // Multi-span: frozen runs plus the current one, from TextSelectionPanel.
  // Saved identities stay available when the selection changes shape.
  const [runs, setRuns] = useState<TextRun[]>([]);
  const [runStatusByKey, setRunStatusByKey] = useState(() => new Map<string, RunStatus>());
  const [multiSubmitting, setMultiSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  // React-recommended "adjust state when a prop changes without an effect"
  // (see matchSearchKey/currentMatch in TextSelectionPanel): reset during
  // render instead of in a useEffect, which would cascade an extra render.
  const [wasTextModeActive, setWasTextModeActive] = useState(textModeActive);
  if (wasTextModeActive !== textModeActive) {
    setWasTextModeActive(textModeActive);
    if (!textModeActive) {
      setRuns([]);
      setSubmitError(null);
    }
  }
  const orderedRuns = useMemo(() => [...runs].sort((a, b) => a.start - b.start), [runs]);
  const runStatuses = orderedRuns.map((run) => runStatusByKey.get(runStatusKey(run)));
  const singleRunStatus = runStatusByKey.get(runStatusKey({
    start: adStart,
    end: adEnd,
    text: textTemplateInput,
  }));
  const showRunStatuses = runStatuses.some((status) => status !== undefined);
  const isMultiSpan = orderedRuns.length > 1;
  const hasSavedRun = [...runStatusByKey.values()].includes('saved');
  const lockMultiFields = multiSubmitting || hasSavedRun;
  const savedRunKeys = useMemo(
    () => new Set([...runStatusByKey].filter(([, status]) => status === 'saved').map(([key]) => key)),
    [runStatusByKey],
  );
  const shortRun = isMultiSpan
    ? orderedRuns.find((r) => r.text.trim().length < 50)
    : undefined;

  // One `create` correction per run, in time order. Stops on the first
  // failure; already-saved runs are not re-submitted, and the modal stays
  // open with each run's outcome visible.
  const submitRuns = async () => {
    if (!onCreate) return;
    setMultiSubmitting(true);
    setSubmitError(null);
    const statuses: RunStatus[] = orderedRuns.map((run) => (
      runStatusByKey.get(runStatusKey(run)) === 'saved' ? 'saved' : 'pending'
    ));
    setRunStatusByKey((previous) => {
      const next = new Map(previous);
      orderedRuns.forEach((run, i) => {
        if (statuses[i] !== 'saved') next.set(runStatusKey(run), 'pending');
      });
      return next;
    });
    for (let i = 0; i < orderedRuns.length; i++) {
      if (statuses[i] === 'saved') continue;
      const run = orderedRuns[i];
      const key = runStatusKey(run);
      try {
        await onCreate({
          kind: 'create',
          start: run.start,
          end: run.end,
          sponsor: sponsorInput.trim(),
          textTemplate: run.text.trim(),
          scope: scopeInput,
          reason: reasonInput,
          category: categoryInput === '' ? null : categoryInput,
        }, { silent: true });
        statuses[i] = 'saved';
        setRunStatusByKey((previous) => new Map(previous).set(key, 'saved'));
      } catch (err) {
        setSubmitError(getErrorMessage(err, 'Could not save.'));
        statuses[i] = 'failed';
        setRunStatusByKey((previous) => new Map(previous).set(key, 'failed'));
        setMultiSubmitting(false);
        return;
      }
    }
    setMultiSubmitting(false);
    onCreateDone?.();
  };

  // Create mode is always against original audio (you can't mark a new ad
  // on already-cut audio). Review mode honors the parent's audioMode.
  const effectiveAudioMode = caps.followsAudioMode ? audioMode : 'original';
  const audioUrl =
    effectiveAudioMode === 'original' || !processedAudioUrl
      ? mediaUrl({ kind: 'audio', url: apiUrl(`/feeds/${item.podcastSlug}/episodes/${item.episodeId}/original.mp3`) })
      : processedAudioUrl;
  const windowDuration = Math.max(0.001, windowEnd - windowStart);

  // Peaks for just the visible window (a slice of the full-episode peaks).
  const windowPeaks = usePeakSlice(peaks, peakResolutionMs, windowStart, windowEnd);

  // Create mode only: auto-populate the text template from the selected transcript span. Debounced; fills only
  // when empty so edits are not clobbered.
  useEffect(() => {
    if (!caps.createFields) return;
    if (inputMode === 'text') return;
    // If the template already comes from a text-mode selection, leave it; the
    // text the user picked is what they want, regardless of where the pins land.
    if (textTemplateFromSelectionRef.current) return;
    if (!(adStart >= 0 && adEnd > adStart)) return;
    const t = setTimeout(() => {
      getTranscriptSpan(item.podcastSlug, item.episodeId, adStart, adEnd)
        .then((res) => {
          setTextTemplateInput(res.text);
        })
        .catch(() => {});
    }, 250);
    return () => clearTimeout(t);
  }, [caps, inputMode, item.podcastSlug, item.episodeId, adStart, adEnd]);

  // Mount wavesurfer when peaks/window arrive. The region is decorative (drag/resize disabled); the Pin
  // components own that interaction.
  useEffect(() => {
    if (!containerRef.current || !windowPeaks) return;

    wsRef.current?.destroy();
    wsRef.current = null;

    const regions = RegionsPlugin.create();
    const ws = WaveSurfer.create({
      container: containerRef.current,
      peaks: [windowPeaks],
      duration: windowDuration,
      ...getThemeWaveformColors(),
      cursorColor: 'transparent', // we render our own playhead -- see <Cursor /> below
      barWidth: 2,
      barGap: 1,
      barRadius: 2,
      height: 120,
      interact: true,
      plugins: [regions],
    });

    regionsRef.current = regions;
    wsRef.current = ws;

    const region = regions.addRegion({
      start: Math.max(0, adStart - windowStart),
      end: Math.min(windowDuration, adEnd - windowStart),
      color: 'rgba(245, 158, 11, 0.18)',
      drag: false,
      resize: false,
    });
    adRegionRef.current = region;

    // Stop the region swallowing pointer events so clicks in the ad band reach wavesurfer's seek and our cursor
    // scrub overlay.
    const regionEl = (region as unknown as { element?: HTMLElement }).element;
    if (regionEl) {
      regionEl.style.pointerEvents = 'none';
    }

    ws.on('interaction', (relTime: number) => {
      if (audioRef.current) {
        audioRef.current.currentTime = windowStart + relTime;
      }
    });

    return () => {
      ws.destroy();
      wsRef.current = null;
      regionsRef.current = null;
      adRegionRef.current = null;
    };
    // Intentionally only re-mount on window/peaks change, not on bound moves.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [windowPeaks, windowStart, windowDuration]);

  // Reflect ad-boundary state into the existing region without rebuilding ws.
  useEffect(() => {
    const region = adRegionRef.current;
    if (!region) return;
    try {
      region.setOptions({
        start: Math.max(0, adStart - windowStart),
        end: Math.min(windowDuration, adEnd - windowStart),
      });
    } catch {
      /* region torn down mid-update */
    }
  }, [adStart, adEnd, windowStart, windowDuration]);

  // Apply playback speed to the <audio> element whenever it changes.
  useEffect(() => {
    if (audioRef.current) audioRef.current.playbackRate = playbackRate;
  }, [playbackRate]);

  // Cursor sync: <audio> drives the cursor by direct DOM update (no re-render). React state updates only ~10
  // times/s for the time readout; full-rate state would re-render the modal at 60fps and stutter the cursor.
  useEffect(() => {
    let raf = 0;
    let lastReportedRoundedTime = -1;
    const loop = () => {
      const audio = audioRef.current;
      const cursor = cursorRef.current;
      if (audio && cursor) {
        const t = audio.currentTime;
        playheadRef.current = t;
        const rel = (t - windowStart) / windowDuration;
        if (Number.isFinite(rel) && rel >= 0 && rel <= 1) {
          cursor.style.left = `${rel * 100}%`;
          cursor.style.display = '';
        } else {
          cursor.style.display = 'none';
        }
        // Throttled state push for the transport readout.
        const rounded = Math.round(t * 10) / 10;
        if (rounded !== lastReportedRoundedTime) {
          lastReportedRoundedTime = rounded;
          setCurrentTime(t);
        }
      }
      raf = requestAnimationFrame(loop);
    };
    raf = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf);
  }, [windowStart, windowDuration]);

  // Seed audio.currentTime near the ad on first loadedmetadata and whenever the active item changes. Otherwise
  // Play starts at t=0 and a post-roll window (e.g. 6980-7200s) never contains the cursor. Seeds to adStart - 2
  // for a short pre-roll.
  useEffect(() => {
    const audio = audioRef.current;
    if (!audio) return;
    const seek = () => {
      audio.currentTime = Math.max(0, adStart - 2);
    };
    if (audio.readyState >= 1 /* HAVE_METADATA */) {
      seek();
    } else {
      audio.addEventListener('loadedmetadata', seek, { once: true });
      return () => audio.removeEventListener('loadedmetadata', seek);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [item.podcastSlug, item.episodeId, item.start, item.end, resetTick, audioUrl]);

  // ------------------------------------------------------------------
  // Audio playback.
  const clearSelectionStop = () => {
    if (selectionStopRef.current) selectionStopRef.current();
    selectionStopRef.current = null;
  };

  // Play only the ad span (adStart -> adEnd), then pause. Seeks after metadata loads (a pre-load seek is dropped
  // by Chrome/Safari). The audition ends on the first user seek after ours (scrub, pin drag, keyboard, reset)
  // so the stop listener cannot fire on unrelated playback; the stop point is adEnd at play time.
  const playSelection = () => {
    const audio = audioRef.current;
    if (!audio) return;
    clearSelectionStop();
    const begin = () => {
      const stop = () => {
        const a = audioRef.current;
        if (a && a.currentTime >= adEnd) {
          a.pause();
          setIsPlaying(false);
          clearSelectionStop();
        }
      };
      // Our own seek to adStart below fires one 'seeked' (browsers fire it even
      // when already at that position); skip exactly that one. Any later seek is
      // the user taking over, so cancel the audition.
      let skipInitialSeek = true;
      const onSeeked = () => {
        if (skipInitialSeek) { skipInitialSeek = false; return; }
        clearSelectionStop();
      };
      audio.addEventListener('timeupdate', stop);
      audio.addEventListener('seeked', onSeeked);
      selectionStopRef.current = () => {
        audio.removeEventListener('timeupdate', stop);
        audio.removeEventListener('seeked', onSeeked);
      };
      audio.currentTime = adStart;
      audio.play().then(() => setIsPlaying(true)).catch(() => setIsPlaying(false));
    };
    if (audio.readyState >= 1) {
      begin();
    } else {
      audio.addEventListener('loadedmetadata', begin, { once: true });
      selectionStopRef.current = () => audio.removeEventListener('loadedmetadata', begin);
    }
  };

  const togglePlay = () => {
    const audio = audioRef.current;
    if (!audio) return;
    clearSelectionStop();
    if (audio.paused) {
      // Safety net: if the cursor is parked far before the visible window (e.g. episode origin), snap to the ad
      // start so the first Play does not play the intro. A deliberate scrub near the window is kept.
      if (caps.seekIntoAdOnPlay && adStart > 1 && audio.currentTime < adStart - 5) {
        audio.currentTime = Math.max(0, adStart - 2);
      }
      audio.play().then(() => setIsPlaying(true)).catch(() => setIsPlaying(false));
    } else {
      audio.pause();
      setIsPlaying(false);
    }
  };

  const seekTo = (t: number) => {
    const audio = audioRef.current;
    if (!audio) return;
    audio.currentTime = Math.max(0, t);
  };
  const seekRelative = (delta: number) => {
    const audio = audioRef.current;
    if (!audio) return;
    audio.currentTime = Math.max(0, audio.currentTime + delta);
  };
  const seekToAdStart = () => seekTo(adStart);
  const seekToAdEnd = () => seekTo(adEnd);
  const stopPlayback = () => {
    const audio = audioRef.current;
    if (!audio) return;
    clearSelectionStop();
    audio.pause();
    audio.currentTime = adStart;
    setIsPlaying(false);
  };

  // Full-episode scrubber: click/drag to seek anywhere in the audio,
  // independent of the waveform window. Uses pointer events so a single
  // handler covers mouse, touch, and stylus.
  const onScrubberPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    const el = scrubberRef.current;
    const audio = audioRef.current;
    const dur = episodeDuration ?? audio?.duration ?? 0;
    if (!el || !audio || !dur) return;
    e.preventDefault();
    el.setPointerCapture(e.pointerId);
    const seekFrom = (clientX: number) => {
      const rect = el.getBoundingClientRect();
      const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
      audio.currentTime = ratio * dur;
    };
    seekFrom(e.clientX);
    // rAF-throttle moves: pointermove fires at input-device rate (often
    // >100Hz on trackpads). Without this we'd issue a seek per event,
    // which on remote/HLS audio stalls the media element.
    let pendingX: number | null = null;
    let raf = 0;
    const flush = () => {
      raf = 0;
      if (pendingX !== null) {
        seekFrom(pendingX);
        pendingX = null;
      }
    };
    const onMove = (ev: PointerEvent) => {
      pendingX = ev.clientX;
      if (!raf) raf = requestAnimationFrame(flush);
    };
    const onUp = () => {
      if (raf) cancelAnimationFrame(raf);
      el.removeEventListener('pointermove', onMove);
      el.removeEventListener('pointerup', onUp);
      el.removeEventListener('pointercancel', onUp);
    };
    el.addEventListener('pointermove', onMove);
    el.addEventListener('pointerup', onUp);
    el.addEventListener('pointercancel', onUp);
  };

  // ------------------------------------------------------------------
  // Pin drag → optional audio scrub. Plays a tiny preview at the pin's
  // current time so the user can hear what they're aligning to.
  const onPinDragStart = () => {
    const audio = audioRef.current;
    if (!audio) return;
    wasPlayingBeforeDragRef.current = !audio.paused;
    positionBeforePinDragRef.current = audio.currentTime;
    if (playWhileDrag) {
      audio.play().catch(() => {});
    } else if (!audio.paused) {
      audio.pause();
    }
  };
  const onPinDragMove = (next: number) => {
    const audio = audioRef.current;
    if (!audio) return;
    audio.currentTime = next;
  };
  const onPinDragEnd = () => {
    const audio = audioRef.current;
    if (!audio) return;
    // Put the playhead back where the user was before they grabbed a
    // pin. Adjusting an ad boundary shouldn't permanently move the
    // listening position.
    if (positionBeforePinDragRef.current !== null) {
      audio.currentTime = positionBeforePinDragRef.current;
      positionBeforePinDragRef.current = null;
    }
    // Restore the play/pause state from before the drag started, so
    // adjusting a boundary never feels like it pressed Pause.
    if (wasPlayingBeforeDragRef.current) {
      audio.play()
        .then(() => setIsPlaying(true))
        .catch(() => setIsPlaying(false));
    } else {
      audio.pause();
      setIsPlaying(false);
    }
  };

  // Window pan / reset. The rendered view is the window, so `,`/`.` pan windowCenter; span size changes via zoom.
  const panBack = () => setWindowCenter((c) => c - WINDOW_STEP_SECONDS);
  const panForward = () => setWindowCenter((c) => c + WINDOW_STEP_SECONDS);
  const resetView = () => {
    resetWindow(initialCenter);
    // Anchor the zoom on initialCenter, not the playhead, so Reset lands on the
    // detected ad rather than wherever the user last paused.
    setZoom(initialZoom, initialCenter);
    setAdStart(defaults.adStart);
    setAdEnd(defaults.adEnd);
    // usePeaks clears + re-fetches on resetTick change; the bump is
    // sufficient to force a fresh fetch + waveform rebuild.
    setResetTick((n) => n + 1);
    const audio = audioRef.current;
    if (audio) {
      audio.pause();
      audio.currentTime = defaults.adStart;
      setIsPlaying(false);
    }
  };

  // Mouse-wheel zoom, anchored on the time under the cursor. The rendered view is the window, so setZoom
  // recenters it on the cursor time directly (no horizontal scroll to re-anchor).
  useEffect(() => {
    const waveform = waveformScrollRef.current;
    if (!waveform) return undefined;
    const onWheel = (e: WheelEvent) => {
      // Only act on vertical wheel (deltaY); leave horizontal wheel alone.
      if (Math.abs(e.deltaY) < Math.abs(e.deltaX)) return;
      e.preventDefault();
      const overlay = overlayRef.current;
      if (!overlay) return;
      const rect = overlay.getBoundingClientRect();
      const frac = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
      const cursorTime = windowStart + frac * windowDuration;
      const factor = e.deltaY < 0 ? 1.15 : 1 / 1.15;
      setZoom(+(zoom * factor).toFixed(3), cursorTime);
    };
    waveform.addEventListener('wheel', onWheel, { passive: false });
    return () => waveform.removeEventListener('wheel', onWheel);
  }, [peaks, windowStart, windowDuration, zoom, setZoom]);

  // Submission: the host owns the API call (so it can refresh the episode view, navigate, etc.); we only emit.

  // Mirror adStart/adEnd into the input strings when boundaries change from something other than typing (pin
  // drag, reset, keyboard nudge). Skip while an input is focused so keystrokes are not fought.
  const startInputRef = useRef<HTMLInputElement | null>(null);
  const endInputRef = useRef<HTMLInputElement | null>(null);
  useEffect(() => {
    if (document.activeElement !== startInputRef.current) {
      setStartInput(formatTime(adStart));
    }
  }, [adStart]);
  useEffect(() => {
    if (document.activeElement !== endInputRef.current) {
      setEndInput(formatTime(adEnd));
    }
  }, [adEnd]);

  // Undo every boundary edit: back to the span the editor opened on.
  const resetBounds = () => {
    setAdStart(item.start);
    setAdEnd(item.end);
    setStartInput(formatTime(item.start));
    setEndInput(formatTime(item.end));
  };

  // setWindowCenter recenters so the just-committed pin stays visible when
  // zoomed; cross-field validation (Start < End) is enforced at Save time.
  const commitStartInput = () =>
    commitTimeInput(startInput, adStart, episodeDuration ?? Number.POSITIVE_INFINITY,
      setAdStart, setStartInput, setWindowCenter);
  const commitEndInput = () =>
    commitTimeInput(endInput, adEnd, episodeDuration ?? Number.POSITIVE_INFINITY,
      setAdEnd, setEndInput, setWindowCenter);

  // Place a boundary at the playhead; pin drag is unreachable on a phone once zoomed. The opposite edge is
  // pushed just enough to keep the span legal; anything outside the detected span still surfaces through
  // boundaryError rather than being clamped.
  const maxTime = episodeDuration ?? Number.POSITIVE_INFINITY;
  // The requested edge is held far enough from the episode bounds to leave
  // room for the other one, so a tap always lands a legal span rather than a
  // zero-length one the Save button would then refuse.
  const setStartAtPlayhead = () => {
    const t = Math.min(Math.max(0, currentTime), maxTime - MIN_AD_DURATION);
    setAdStart(t);
    if (adEnd - t < MIN_AD_DURATION) setAdEnd(t + MIN_AD_DURATION);
  };
  const setEndAtPlayhead = () => {
    const t = Math.max(Math.min(currentTime, maxTime), MIN_AD_DURATION);
    setAdEnd(t);
    if (t - adStart < MIN_AD_DURATION) setAdStart(t - MIN_AD_DURATION);
  };

  const boundariesMoved =
    Math.abs(adStart - item.start) > 0.05 || Math.abs(adEnd - item.end) > 0.05;

  // Plain const: three primitive comparisons are cheaper than useMemo's
  // dep-tracking overhead, and the string|null result has no referential
  // identity worth preserving for downstream memo consumers.
  const shown = boundsWindow ? tenthsIn(boundsWindow) : null;
  const boundaryError: string | null =
    adStart < 0
      ? 'Start must be at least 0:00.'
      : adEnd <= adStart
        ? 'Start must be before end.'
        : adEnd - adStart < MIN_AD_DURATION
          ? `Selection must be at least ${MIN_AD_DURATION}s long.`
          : caps.maxSelectionSeconds !== null && adEnd - adStart > caps.maxSelectionSeconds
            ? `Selection must be at most ${caps.maxSelectionSeconds}s long.`
          : !boundsWindow || (adStart >= boundsWindow.min && adEnd <= boundsWindow.max)
            ? null
            : !heldContext
              ? `Selection must stay within the detected span (${formatTime(boundsWindow.min)} - ${formatTime(boundsWindow.max)}).`
              : adStart < boundsWindow.min
                ? `Start must be at or after ${formatLimit(shown!.min)}.${ADD_AD_HINT}`
                : `End must be at or before ${formatLimit(shown!.max)}.${ADD_AD_HINT}`;
  // Held editor helper line: what saving does and how far the span can grow.
  let heldHelper = '';
  if (heldContext) {
    const g1 = shown ? Math.max(0, Math.floor(item.start - shown.min + EDGE_EPS)) : 0;
    const g2 = shown ? Math.max(0, Math.floor(shown.max - item.end + EDGE_EPS)) : 0;
    const notCut = 'not cut until the confirmed spans are cut.';
    if (boundariesMoved) {
      heldHelper = `Saving keeps ${formatTime(adStart)} - ${formatTime(adEnd)} (was ${formatTime(item.start)} - ${formatTime(item.end)}). It is ${notCut}`;
    } else if (g1 >= 1 || g2 >= 1) {
      const grow = g1 >= 1 && g2 >= 1
        ? `grow it by up to ${g1} s earlier and ${g2} s later`
        : g1 >= 1
          ? `grow it by up to ${g1} s earlier (it cannot grow later)`
          : `grow it by up to ${g2} s later (it cannot grow earlier)`;
      heldHelper = `You can shrink this span, or ${grow}. Saving approves it; it is ${notCut}`;
    } else {
      heldHelper = `You can shrink this span. To cover more audio, use Add ad. Saving approves it; it is ${notCut}`;
    }
    if (heldContext.approved) heldHelper = `Already confirmed, not cut yet. ${heldHelper}`;
  }
  const inputBorderClass = boundaryError ? 'border-destructive' : '';

  // With Confirm hidden (Detected Ads), an unmoved-boundary save would emit
  // a plain confirm the host discards, so the button and C shortcut go inert.
  const confirmInert = hideConfirm && !boundariesMoved;
  // A keep or mark marker's fate is decided by its category, and the
  // corrections endpoint refuses a verdict on one. Offering Save and Not an
  // ad here only produced a 409, so the category picker is the action instead.
  const verdictRefused = isKeepLike(item.actionApplied);
  // A recut sorts markers by their category's action before it reads any
  // verdict, so once the picked category is kept for this feed neither button
  // changes the audio. The stamp above only catches up at that recut.
  const pickedAction = resolveCategoryAction(reviewCategory, segmentActions);
  // A pattern or a differential cuts a marker whatever its category says, and
  // stamps it remove or beep, so until the category is changed the stamp wins.
  const categoryUnchanged = (item.category ?? '') === reviewCategory;
  const keptByPick = isKeptByCategory(reviewCategory, item.actionApplied, segmentActions, categoryUnchanged);
  const keptByCategory = verdictRefused || keptByPick;
  // The review footer names the category picked above, not the create-mode
  // field, so an intro or a self-promo is not confirmed or rejected as an ad.
  const confirmText = confirmLabel(reviewCategory);
  const rejectText = rejectLabel(reviewCategory);

  const handleConfirm = (cutLater = false) => {
    // Guards the C shortcut too; the buttons are hidden but the key is not.
    if (confirmInert || keptByCategory) return;
    const later = cutLater ? { cutLater: true } : {};
    onSubmit(
      boundariesMoved
        ? {
            kind: 'adjust',
            adjustedStart: adStart,
            adjustedEnd: adEnd,
            sponsor: sponsorInput.trim() || undefined,
            ...later,
          }
        : { kind: 'confirm', sponsor: sponsorInput.trim() || undefined, ...later }
    );
  };

  const handleReject = () => {
    if (keptByCategory) return;
    onSubmit({ kind: 'reject' });
  };

  const saveSpan = async () => {
    if (!onSaveSpan || boundaryError) return;
    setSpanSaving(true);
    setSpanError(null);
    try {
      await onSaveSpan({ start: adStart, end: adEnd });
    } catch (e) {
      setSpanError(e instanceof Error && e.message ? e.message : 'Could not save audio.');
    } finally {
      setSpanSaving(false);
    }
  };

  const handleSplitSaved = async (result: { markerCount: number; patternIds: number[] }) => {
    setShowSplit(false);
    if (onSplitSaved) {
      onSplitSaved(result);
      return;
    }
    // No host handler: refresh what a split can change and recut here. A recut
    // failure only reaches the console; the modal has closed by then.
    onClose();
    if (hasOriginal) {
      await startEpisodeRecut(queryClient, item.podcastSlug, item.episodeId);
    } else {
      queryClient.invalidateQueries({ queryKey: ['detections'] });
      queryClient.invalidateQueries({ queryKey: ['episode', item.podcastSlug, item.episodeId] });
    }
  };

  // ------------------------------------------------------------------
  // Hotkeys
  const dirty = adStart !== defaults.adStart || adEnd !== defaults.adEnd || sponsorInput !== (item.sponsor ?? '')
    || reasonInput !== ''
    || (caps.createFields && (textTemplateInput !== '' || categoryInput !== '' || runs.length > 0));
  const { requestClose, confirmation } = useDraftClose(dirty, onClose, multiSubmitting || spanSaving);
  const boundaryErrorId = useId();
  const selectionLabelId = useId();
  useEscape(requestClose, !showSplit && !multiSubmitting && !spanSaving, dialogRef);
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if (showSplit || multiSubmitting || e.defaultPrevented || e.isComposing || e.repeat || e.ctrlKey || e.metaKey || e.altKey) return;
      const target = document.activeElement as HTMLElement | null;
      if (!isTopDialog(dialogRef.current) || !dialogRef.current?.contains(target)) return;
      if (target?.closest('input,textarea,select,button,a,[contenteditable="true"],[role="combobox"],[role="slider"]')) return;
      if (e.key === ' ')      { e.preventDefault(); togglePlay(); return; }
      if (e.key === ',')      { e.preventDefault(); panBack(); return; }
      if (e.key === '.')      { e.preventDefault(); panForward(); return; }
      if (!caps.decisionShortcuts) return;
      if (e.key === 'c' || e.key === 'C') { e.preventDefault(); if (!IS_DEMO && !boundaryError) handleConfirm(false); return; }
      if (e.key === 'r' || e.key === 'R') { e.preventDefault(); if (!IS_DEMO) handleReject(); return; }
      if (e.key === 's' || e.key === 'S') { e.preventDefault(); onSkip(); return; }
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
        const audio = audioRef.current;
        if (!audio) return;
        e.preventDefault();
        const delta = e.shiftKey ? 5 : 1;
        audio.currentTime += e.key === 'ArrowRight' ? delta : -delta;
      }
    };
    window.addEventListener('keydown', handler);
    return () => window.removeEventListener('keydown', handler);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [onClose, sponsorInput, adStart, adEnd, item.start, item.end, showSplit, multiSubmitting, keptByCategory, confirmInert]);

  // Style helpers: explicit hover treatments so buttons visibly highlight on mouseover.

  // ------------------------------------------------------------------

  return (
    <div
      className="modal-backdrop fixed inset-0 z-60 flex items-center justify-center bg-background/95 backdrop-blur-sm p-4"
      onMouseDown={(e) => {
        // Close only when the bare backdrop is the mousedown target; clicks inside the panel (including child popups)
        // are ignored without child stopPropagation. Create mode never auto-closes on backdrop click, since an
        // accidental tap would lose the user's data entry.
        if (e.target !== e.currentTarget) return;
        if (!caps.backdropCloses) return;
        requestClose();
      }}
    >
      <div
        ref={dialogRef}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-label={caps.ariaLabel}
        className="bg-card rounded-lg border border-border w-full max-w-4xl shadow-2xl"
        data-split
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header: action chrome up top (one row on mobile), title only at sm:+, detection metadata wrapping onto
            its own line below. */}
        <div className="shrink-0 px-4 sm:px-6 py-3 sm:py-4 border-b border-border space-y-2">
          <div className="flex items-start justify-between gap-2">
            <h2 className={`${caps.headingOnPhone ? '' : 'hidden sm:block '}text-lg font-semibold text-foreground my-auto line-clamp-2 sm:line-clamp-1 min-w-0`}
              title={heading}>
              {heading}
            </h2>
            <div className="flex items-center gap-1.5 sm:gap-2 ml-auto shrink-0">
              {/* Processed / Original toggle. Hidden in create mode (always original). */}
              {caps.audioToggle && onAudioModeChange && (
                <div className="inline-flex rounded-md border border-input overflow-hidden" role="group" aria-label="Audio source">
                  <button
                    type="button"
                    aria-pressed={audioMode === 'processed'}
                    onClick={() => onAudioModeChange('processed')}
                    className={`px-2 py-1 text-xs transition-colors max-sm:min-h-11 ${
                      audioMode === 'processed'
                        ? 'bg-primary text-primary-foreground'
                        : 'bg-background text-muted-foreground hover:bg-secondary'
                    } ${focusRing}`}
                    title="Play the post-cut audio"
                  >
                    Processed
                  </button>
                  <button
                    type="button"
                    disabled={!hasOriginal}
                    aria-pressed={audioMode === 'original' && hasOriginal}
                    onClick={() => onAudioModeChange('original')}
                    className={`px-2 py-1 text-xs transition-colors max-sm:min-h-11 ${
                      audioMode === 'original' && hasOriginal
                        ? 'bg-primary text-primary-foreground'
                        : 'bg-background text-muted-foreground hover:bg-secondary'
                    } ${!hasOriginal ? 'opacity-40 cursor-not-allowed' : ''} ${focusRing}`}
                    title={hasOriginal
                      ? "Play the pre-cut audio at the ad's original timestamps"
                      : 'Original audio not retained for this episode'}
                  >
                    Original
                  </button>
                </div>
              )}
              {/* + Add new ad. Icon-only on mobile, full label on sm:+. */}
              {caps.addNewButton && onAddNew && (
                <button
                  type="button"
                  onClick={onAddNew}
                  aria-label="Add new ad"
                  title="Add new ad"
                  className={`${btnBase} ${btnPrimary} max-sm:min-w-11`}
                >
                  <Plus className="w-4 h-4" aria-hidden="true" />
                  <span className="hidden sm:inline">Add new ad</span>
                </button>
              )}
              <CloseButton
                onClick={requestClose}
                disabled={(caps.createFields && multiSubmitting) || spanSaving}
                label="Close dialog"
              />
            </div>
          </div>
          {/* Detection metadata sits on its own row below the action chrome
              so it can't push the toggle/close into a wrap on narrow screens. */}
          {caps.detectionMeta && (
            <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground">
              <span>Stage: {item.detectionStage ?? '-'}</span>
              {item.confidence !== null && <span>{formatPercent(item.confidence)} confidence</span>}
              {item.patternId !== null && <span>Pattern #{item.patternId}</span>}
              {item.reason && <span className="basis-full italic line-clamp-2" title={item.reason}>{item.reason}</span>}
            </div>
          )}
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto">

        {/* Window controls + reset */}
        {/* Window header strip. The keyboard (`,` / `.`) handler expands/shrinks the window and pin drag sets the
            ad boundaries. Window time labels are prefixed so they are not a bare pair of numbers. */}
        <div className={`px-4 sm:px-6 pt-3 sm:pt-4 flex items-center justify-between gap-3 flex-wrap text-xs text-muted-foreground tabular-nums ${textModeActive ? 'hidden' : ''}`}>
          <span>
            Window: {formatTime(windowStart)} - {formatTime(windowEnd)}
          </span>
          <div className="flex items-center gap-3 flex-wrap">
            <Checkbox
              className="select-none"
              checked={playWhileDrag}
              onChange={setPlayWhileDrag}
              label="Play audio while dragging pin"
              labelClassName=""
            />
            <button type="button" onClick={resetView}
              className={`${btnBase} ${btnOutline}`}
              title="Reset waveform window and ad bounds to defaults">
              <RotateCcw className="w-4 h-4" aria-hidden="true" />
              Reset
            </button>
          </div>
        </div>

        {/* Full-episode pan scrubber: shows where the zoomed window sits and pans the rendered window across the
            episode (only useful when zoomed). Does not seek audio. */}
        {!textModeActive && zoom > 1 && totalDuration > 0 && (
          <WindowScrubber
            ariaLabel="Waveform window position"
            className="px-4 sm:px-6 pt-2"
            totalDuration={totalDuration}
            windowStart={windowStart}
            windowEnd={windowEnd}
            windowCenter={windowCenter}
            playheadTime={currentTime}
            onPan={setWindowCenter}
          />
        )}

        {caps.createFields && (
          <div className="px-4 sm:px-6 pt-3">
            <div className="inline-flex rounded-md border border-input overflow-hidden" role="group" aria-label="Selection mode">
              <button
                type="button"
                disabled={multiSubmitting}
                aria-pressed={inputMode === 'audio'}
                onClick={() => setInputMode('audio')}
                className={`px-3 py-1.5 text-xs transition-colors max-sm:min-h-11 ${
                  inputMode === 'audio'
                    ? 'bg-primary text-primary-foreground'
                    : 'bg-background text-muted-foreground hover:bg-secondary'
                } ${focusRing}`}
                title="Mark the ad on the waveform"
              >
                By audio
              </button>
              <button
                type="button"
                disabled={multiSubmitting}
                aria-pressed={inputMode === 'text'}
                onClick={() => setInputMode('text')}
                className={`px-3 py-1.5 text-xs transition-colors max-sm:min-h-11 ${
                  inputMode === 'text'
                    ? 'bg-primary text-primary-foreground'
                    : 'bg-background text-muted-foreground hover:bg-secondary'
                } ${focusRing}`}
                title="Mark the ad by selecting transcript text"
              >
                By text
              </button>
            </div>
          </div>
        )}

        {textModeActive && (
          <TextSelectionPanel
            slug={item.podcastSlug}
            episodeId={item.episodeId}
            episodeDuration={episodeDuration}
            audioRef={audioRef}
            adStart={adStart}
            adEnd={adEnd}
            onSelectionChange={(start, end, text) => {
              setAdStart(start);
              setAdEnd(end);
              setTextTemplateInput(text);
              textTemplateFromSelectionRef.current = true;
              setSubmitError(null);
            }}
            onRunsChange={(next) => {
              setRuns(next);
              setSubmitError(null);
            }}
            savedKeys={savedRunKeys}
            disabled={multiSubmitting}
            playbackRate={playbackRate}
            setPlaybackRate={setPlaybackRate}
          />
        )}

        {/* Waveform + pin overlay. Hidden when text mode is active. */}
        <div className={`px-3 sm:px-6 py-3 sm:py-4 ${textModeActive ? 'hidden' : ''}`}>
          <div className="bg-secondary/40 rounded-lg p-3 min-h-[180px]">
            {peaksError ? (
              <WaveformError onRetry={retryPeaks} />
            ) : peaksLoading ? (
              <WaveformLoading />
            ) : (
              <div
                ref={waveformScrollRef}
                className="overflow-hidden pt-5"
              >
                <div className="relative w-full" ref={overlayRef}>
                  {/* Header strip: gives the pinheads room inside the overlay's box so they are not clipped. */}
                  <div className="h-9" />
                  {/* Pins share the waveform host's (overlayRef) coordinate system, always exactly the visible window width,
                      so pin `left: %` of windowDuration tracks the time at any zoom. */}
                  <Pin
                    kind="start"
                    boundary={adStart}
                    windowStart={windowStart}
                    windowDuration={windowDuration}
                    containerRef={overlayRef}
                    otherBoundary={adEnd}
                    totalDuration={totalDuration}
                    onChange={setAdStart}
                    onDragStart={onPinDragStart}
                    onDragMove={playWhileDrag ? onPinDragMove : undefined}
                    onDragEnd={onPinDragEnd}
                  />
                  <Pin
                    kind="end"
                    boundary={adEnd}
                    windowStart={windowStart}
                    windowDuration={windowDuration}
                    containerRef={overlayRef}
                    otherBoundary={adStart}
                    totalDuration={totalDuration}
                    onChange={setAdEnd}
                    onDragStart={onPinDragStart}
                    onDragMove={playWhileDrag ? onPinDragMove : undefined}
                    onDragEnd={onPinDragEnd}
                  />
                  <div
                    ref={cursorRef}
                    className="group/cursor absolute inset-y-0 -translate-x-1/2 z-20"
                    style={{ left: '0%', display: 'none', touchAction: 'none' }}
                    aria-hidden
                    onPointerDown={(e) => {
                      // Drag the cursor pinhead to scrub audio. Scrub is bounded by the visible window, not the ad boundary, so
                      // the user can listen anywhere in context.
                      const overlay = overlayRef.current;
                      const audio = audioRef.current;
                      if (!overlay || !audio) return;
                      e.preventDefault();
                      e.stopPropagation();
                      (e.target as HTMLElement).setPointerCapture(e.pointerId);
                      const rect = overlay.getBoundingClientRect();
                      // Same opt-in as the boundary pins: only start playback
                      // while scrubbing when "Play audio while dragging pin" is on.
                      if (playWhileDrag && audio.paused) {
                        audio.play()
                          .then(() => setIsPlaying(true))
                          .catch(() => {});
                      }
                      const compute = (clientX: number) => {
                        const xPct = (clientX - rect.left) / rect.width;
                        const clamped = Math.max(0, Math.min(1, xPct));
                        return windowStart + clamped * windowDuration;
                      };
                      const onMove = (ev: PointerEvent) => {
                        audio.currentTime = compute(ev.clientX);
                      };
                      const onUp = (ev: PointerEvent) => {
                        audio.currentTime = compute(ev.clientX);
                        window.removeEventListener('pointermove', onMove);
                        window.removeEventListener('pointerup', onUp);
                        window.removeEventListener('pointercancel', onUp);
                      };
                      window.addEventListener('pointermove', onMove);
                      window.addEventListener('pointerup', onUp);
                      window.addEventListener('pointercancel', onUp);
                    }}
                  >
                    {/* Compact circle pinhead at top. */}
                    <div className="absolute top-1 left-1/2 -translate-x-1/2 w-3.5 h-3.5 rounded-full border-2 border-card bg-warning shadow-md cursor-ew-resize" />
                    {/* Time label: hover, moving, or always on touch. */}
                    <div className="absolute -top-5 left-1/2 -translate-x-1/2 px-1.5 py-0.5 rounded bg-warning text-warning-foreground text-[10px] font-bold whitespace-nowrap shadow-md transition-opacity duration-100 pointer-events-none opacity-0 group-hover/cursor:opacity-100 pointer-coarse:opacity-100">
                      {formatTime(currentTime)}
                    </div>
                    {/* Stem */}
                    <div className="absolute top-[20px] bottom-0 left-1/2 -translate-x-1/2 w-0.5 bg-warning shadow-[0_0_4px_rgba(245,158,11,0.8)] pointer-events-none" />
                    {/* Wider hit area */}
                    <div className="absolute inset-y-0 -inset-x-4 cursor-ew-resize" />
                  </div>
                  <div ref={containerRef} className="w-full" />
                </div>
              </div>
            )}
          </div>

          {/* Zoom: shared with the "Mark cue" editor. */}
          <ZoomControl
            value={zoom}
            min={ZOOM_MIN}
            max={ZOOM_MAX}
            step={0.1}
            onChange={(z) => setZoom(z)}
            onZoomIn={zoomIn}
            onZoomOut={zoomOut}
          />

          {/* Full-episode scrubber: dim band = visible waveform window,
              bright fill = playback progress. */}
          {(() => {
            const epDur = episodeDuration ?? 0;
            const pct = (t: number) => (epDur > 0 ? (t / epDur) * 100 : 0);
            const onScrubberKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
              const audio = audioRef.current;
              if (!audio || !epDur) return;
              const step = e.shiftKey ? 10 : 5;
              let next: number;
              if (e.key === 'ArrowLeft') next = Math.max(0, audio.currentTime - step);
              else if (e.key === 'ArrowRight') next = Math.min(epDur, audio.currentTime + step);
              else if (e.key === 'Home') next = 0;
              else if (e.key === 'End') next = epDur;
              else return;
              e.preventDefault();
              audio.currentTime = next;
            };
            return (
              <div className="mt-2 flex items-center gap-2 text-xs tabular-nums text-muted-foreground">
                <span className="min-w-12 text-right shrink-0">{formatTime(currentTime)}</span>
                <div
                  ref={scrubberRef}
                  role="slider"
                  aria-label="Episode progress"
                  aria-valuemin={0}
                  aria-valuemax={epDur}
                  aria-valuenow={currentTime}
                  tabIndex={0}
                  onPointerDown={onScrubberPointerDown}
                  onKeyDown={onScrubberKeyDown}
                  className={`group flex-1 min-h-6 pointer-coarse:min-h-11 flex items-center rounded-full cursor-pointer touch-none ${focusRing}`}
                >
                  <div className="relative w-full h-3 rounded-full bg-background border border-border">
                    {episodeDuration ? (
                      <>
                        <div
                          aria-hidden="true"
                          className="absolute inset-y-0 bg-muted-foreground/25 pointer-events-none"
                          style={{
                            left: `${pct(windowStart)}%`,
                            width: `${pct(windowEnd - windowStart)}%`,
                          }}
                        />
                        <div
                          aria-hidden="true"
                          className="absolute inset-y-0 left-0 rounded-l-full bg-primary pointer-events-none"
                          style={{ width: `${pct(currentTime)}%` }}
                        />
                        <div
                          aria-hidden="true"
                          className="absolute top-1/2 -translate-y-1/2 -translate-x-1/2 w-3.5 h-3.5 rounded-full bg-primary ring-2 ring-background shadow-sm pointer-events-none group-hover:scale-110 group-focus:scale-110 transition-transform"
                          style={{ left: `${pct(currentTime)}%` }}
                        />
                      </>
                    ) : null}
                  </div>
                </div>
                <span className="min-w-12 text-left shrink-0">{formatTime(epDur)}</span>
              </div>
            );
          })()}

          {/* Boundaries readout. The timestamps are editable inputs (M:SS, MM:SS, H:MM:SS, or raw seconds) that
              commit on blur or Enter; the pin handles update them live during drag. */}
          <div className="mt-3 text-sm text-muted-foreground tabular-nums">
            <span id={selectionLabelId} className={filterLabel}>Selection</span>
            <div role="group" aria-labelledby={selectionLabelId} className="flex items-end gap-2">
              <div className="flex flex-col gap-1 max-sm:flex-1 max-sm:min-w-0">
                <span className="text-xs">Start (m:ss or seconds)</span>
                <input
                  ref={startInputRef}
                  disabled={lockMultiFields}
                  type="text"
                  inputMode="decimal"
                  value={startInput}
                  aria-label="Selection start time"
                  aria-invalid={boundaryError !== null}
                  aria-describedby={boundaryError ? boundaryErrorId : undefined}
                  onChange={(e) => setStartInput(e.target.value)}
                  onBlur={commitStartInput}
                  onKeyDown={timeInputKeyDown(adStart, setStartInput)}
                  className={`w-24 max-sm:w-full max-sm:min-w-0 ${inputBase} text-success font-medium text-center tabular-nums ${inputBorderClass}`}
                />
              </div>
              <span className="pb-2">-</span>
              <div className="flex flex-col gap-1 max-sm:flex-1 max-sm:min-w-0">
                <span className="text-xs">End (m:ss or seconds)</span>
                <input
                  ref={endInputRef}
                  disabled={lockMultiFields}
                  type="text"
                  inputMode="decimal"
                  value={endInput}
                  aria-label="Selection end time"
                  aria-invalid={boundaryError !== null}
                  aria-describedby={boundaryError ? boundaryErrorId : undefined}
                  onChange={(e) => setEndInput(e.target.value)}
                  onBlur={commitEndInput}
                  onKeyDown={timeInputKeyDown(adEnd, setEndInput)}
                  className={`w-24 max-sm:w-full max-sm:min-w-0 ${inputBase} text-destructive font-medium text-center tabular-nums ${inputBorderClass}`}
                />
              </div>
              <span className="text-xs shrink-0 pb-2">({Math.round((adEnd - adStart) * 10) / 10}s)</span>
            </div>
            {shown && (
              <p className="mt-1 text-xs" data-testid="bounds-range">
                Allowed: {formatLimit(shown.min)} - {formatLimit(shown.max)}
              </p>
            )}
            {boundariesMoved && !boundaryError && (
              <p className="mt-1 text-xs text-warning">
                (originally {formatTime(item.start)} - {formatTime(item.end)})
              </p>
            )}
            {mode === 'review' && boundariesMoved && (
              <button
                type="button"
                data-testid="reset-bounds"
                onClick={resetBounds}
                className={`mt-1 ${btnBase} ${btnOutline} text-xs`}
              >
                Reset to original
              </button>
            )}
          </div>
          {boundaryError && (
            <div
              id={boundaryErrorId}
              role="alert"
              className={`mt-1.5 flex items-start gap-1.5 rounded px-2.5 py-1.5 text-xs ${tint.destructive}`}
            >
              <AlertCircle className="w-3.5 h-3.5 shrink-0 mt-0.5" aria-hidden="true" />
              <span className="min-w-0 break-words">{boundaryError}</span>
            </div>
          )}

          {audioUrl && (
            <audio
              ref={audioRef}
              src={audioUrl}
              preload="metadata"
              onPlay={() => setIsPlaying(true)}
              onPause={() => setIsPlaying(false)}
              onEnded={() => setIsPlaying(false)}
            />
          )}

          {/* Playback transport: shared with the "Mark cue" editor. */}
          <TransportBar
            isPlaying={isPlaying}
            onTogglePlay={togglePlay}
            onSeekToStart={seekToAdStart}
            onSeekToEnd={seekToAdEnd}
            onSeekRelative={seekRelative}
            onStop={stopPlayback}
            playbackRate={playbackRate}
            onPlaybackRateChange={setPlaybackRate}
            currentTime={currentTime}
            selectionDuration={adEnd - adStart}
            inSelection={currentTime >= adStart && currentTime <= adEnd}
            selectionLabel="inside ad"
            onPlaySelection={playSelection}
            disabledTitle={audioUrl ? undefined : DEMO_AUDIO_TOOLTIP}
          />

          <div className="flex flex-wrap items-center gap-2 mt-2">
            <button
              type="button"
              className={`${edgeBtn} text-success ${focusRing}`}
              onClick={setStartAtPlayhead}
            >
              <span className="sm:hidden">Set START</span>
              <span className="hidden sm:inline">Set START at playhead</span>
            </button>
            <button
              type="button"
              className={`${edgeBtn} text-destructive ${focusRing}`}
              onClick={setEndAtPlayhead}
            >
              <span className="sm:hidden">Set END</span>
              <span className="hidden sm:inline">Set END at playhead</span>
            </button>
          </div>

          <div className="mt-2 text-xs text-muted-foreground">
            <span className="text-success font-semibold">Set START</span> /{' '}
            <span className="text-destructive font-semibold">Set END</span> put a boundary at the
            playhead; the pins above the waveform drag to the same place.{' '}
            <kbd>Space</kbd> play, <kbd>,</kbd>/<kbd>.</kbd> expand window, mouse-wheel to zoom{caps.decisionShortcuts && <>, <kbd>C</kbd> confirm, <kbd>R</kbd> not ad, <kbd>S</kbd> skip</>}
          </div>
        </div>

        {/* Sponsor prompt + (in create mode) text-template + scope */}
        {caps.createFields ? (
          <div className="px-4 sm:px-6 py-3 sm:py-4 border-t border-border bg-secondary/30 space-y-3">
            {hasSavedRun && (
              <p className="text-xs text-muted-foreground">
                A span is already saved, so shared pattern details stay locked for the remaining spans.
              </p>
            )}
            <label className={labelBase}>
              Sponsor name
              <div className="mt-1">
                <SponsorInput
                  value={sponsorInput}
                  onChange={setSponsorInput}
                  sponsors={sponsorOptions}
                  disabled={lockMultiFields}
                                  />
              </div>
            </label>
            <label className={labelBase}>
              Category
              <span className="ml-2 text-xs font-normal text-muted-foreground">
                (each feed's segment actions decide what happens to matches)
              </span>
              <select
                value={categoryInput}
                onChange={(e) => setCategoryInput(e.target.value as SegmentCategory | '')}
                disabled={lockMultiFields}
                className={`mt-1 w-full ${selectBase}`}
              >
                <CategoryOptions />
              </select>
            </label>
            {isMultiSpan ? (
              <p className="text-xs text-muted-foreground">
                Each span uses the transcript text you selected.
              </p>
            ) : (
              <label className={labelBase}>
                Text template
                <span className="ml-2 text-xs font-normal text-muted-foreground">
                  (filled from the transcript; edit before save)
                </span>
                <textarea
                  value={textTemplateInput}
                  onChange={(e) => setTextTemplateInput(e.target.value)}
                  rows={4}
                  disabled={lockMultiFields}
                  className={`mt-1 w-full ${textareaBase} text-xs font-mono`}
                />
                <div className={`text-xs mt-1 ${textTemplateInput.trim().length < 50 ? 'text-destructive' : 'text-muted-foreground'}`}>
                  {textTemplateInput.trim().length} / 50 chars min
                </div>
              </label>
            )}
            <label className="block text-sm">
              <span className={labelBase}>Reason (optional)</span>
              <input
                type="text" value={reasonInput}
                onChange={(e) => setReasonInput(e.target.value)}
                disabled={lockMultiFields}
                placeholder="Why this is an ad"
                className={`w-full ${inputBase}`}
              />
            </label>
            <Checkbox
              checked={scopeInput === 'global'}
              onChange={(v) => setScopeInput(v ? 'global' : 'podcast')}
              disabled={lockMultiFields}
              label="Apply across all podcasts (global pattern)"
              labelClassName="text-sm"
            />
            {isMultiSpan && shortRun && (
              <p className="text-xs text-destructive">
                The {formatTime(shortRun.start)} - {formatTime(shortRun.end)} span is only{' '}
                {shortRun.text.trim().length} characters; each span needs at least 50.
              </p>
            )}
            {showRunStatuses && (
              <ul className="space-y-0.5 text-xs text-muted-foreground">
                {orderedRuns.map((run, i) => (
                  <li key={`${run.start.toFixed(3)}-${run.end.toFixed(3)}`}>
                    {formatTime(run.start)} - {formatTime(run.end)}:{' '}
                    {runStatuses[i] === 'saved'
                      ? 'Saved'
                      : runStatuses[i] === 'failed'
                        ? 'Could not save'
                        : 'Not submitted'}
                  </li>
                ))}
              </ul>
            )}
          </div>
        ) : !caps.sponsorPrompt ? null : showSponsorPrompt ? (
          <div className="px-4 sm:px-6 py-3 sm:py-4 border-t border-border bg-secondary/30">
            <label htmlFor="sponsor" className={labelBase}>
              Sponsor name
              <span className="ml-2 text-xs font-normal text-muted-foreground">
                (leave blank to skip pattern creation)
              </span>
            </label>
            <input
              id="sponsor" type="text" value={sponsorInput}
              onChange={(e) => setSponsorInput(e.target.value)}
              placeholder="e.g. BetterHelp, Squarespace, Progressive"
              className={`w-full ${inputBase}`}
            />
          </div>
        ) : (
          <div className="px-6 py-2 border-t border-border text-xs text-muted-foreground flex flex-wrap items-center gap-x-4 gap-y-2">
            <span>
              Sponsor: <span className="text-foreground">{item.sponsor}</span>{' '}
              <button type="button" onClick={() => setShowSponsorPrompt(true)}
                className={`ml-2 underline transition-colors hover:text-foreground ${focusRing}`}>Edit</button>
            </span>
          </div>
        )}

        {/* Category sits outside the sponsor branch: a span with no sponsor shows the sponsor prompt there, and those
            outro/self-promo reads are the ones whose category needs changing. It decides which segment action
            applies, so it is the lever for a span the feed is currently keeping. */}
        {caps.categoryField && (
          <div className="px-6 py-2 border-t border-border text-xs text-muted-foreground">
            <label className="flex flex-wrap items-center gap-2">
              Category
              <select
                aria-label="Segment category"
                value={reviewCategory}
                onChange={(e) => {
                  const next = e.target.value === ''
                    ? null : (e.target.value as SegmentCategory);
                  setReviewCategory(next ?? '');
                  onSubmit({ kind: 'recategorize', category: next });
                }}
                className={`${selectBase} max-w-full`}
              >
                <CategoryOptions />
              </select>
              <span>Decides whether this span is cut, beeped, kept, or marked as a chapter.</span>
            </label>
          </div>
        )}

        </div>

        {/* Action bar */}
        <div className="shrink-0 px-4 sm:px-6 py-3 sm:py-4 border-t border-border bg-secondary/40 flex items-center justify-between gap-2 sm:gap-3 flex-wrap">
          {caps.footer === 'create' ? (
            <>
              {submitError && (
                <p role="alert" className="w-full text-xs text-destructive break-words">{submitError}</p>
              )}
              <div className="text-xs text-muted-foreground">
                Save creates a manual ad pattern.
              </div>
              <div className="flex items-center gap-2">
                <button type="button" onClick={requestClose} disabled={multiSubmitting}
                  className={`${btnBase} ${btnOutline}`}>
                  Cancel
                </button>
                <DemoDisabled>
                  <button
                    type="button"
                    disabled={
                      !sponsorInput.trim() ||
                      multiSubmitting ||
                      (isMultiSpan
                        ? shortRun !== undefined
                        : singleRunStatus !== 'saved' &&
                          (textTemplateInput.trim().length < 50 || boundaryError !== null))
                    }
                    onClick={() => {
                      if (!onCreate) return;
                      if (!isMultiSpan) {
                        if (singleRunStatus === 'saved') {
                          onCreateDone?.();
                          return;
                        }
                        const result = onCreate({
                          kind: 'create',
                          start: adStart,
                          end: adEnd,
                          sponsor: sponsorInput.trim(),
                          textTemplate: textTemplateInput.trim(),
                          scope: scopeInput,
                          reason: reasonInput,
                          category: categoryInput === '' ? null : categoryInput,
                        });
                        if (result && typeof (result as Promise<void>).catch === 'function') {
                          (result as Promise<void>).catch(() => {});
                        }
                        return;
                      }
                      void submitRuns();
                    }}
                    className={`${btnBase} ${btnPrimary}`}>
                    {multiSubmitting
                      ? 'Saving...'
                      : isMultiSpan
                        ? `Mark ad (${orderedRuns.length} spans)`
                        : singleRunStatus === 'saved' ? 'Close' : 'Save'}
                  </button>
                </DemoDisabled>
              </div>
            </>
          ) : caps.footer === 'span' ? (
            <SpanEditorFooter
              error={spanError}
              saving={spanSaving}
              canSave={boundaryError === null && !!onSaveSpan}
              onCancel={requestClose}
              onSave={saveSpan}
            />
          ) : (
            <>
              <div className="flex items-center gap-2 sm:gap-3 min-w-0">
                <button
                  type="button"
                  onClick={() => setShowSplit(true)}
                  className={`${btnBase} ${btnOutline}`}
                  title="Split this ad block into separate ads"
                >
                  Split
                </button>
                <div className="text-xs text-muted-foreground">
                  {keptByPick || (verdictRefused && pickedAction === null)
                    ? 'Left in by its category. Change it above to cut this span.'
                    : verdictRefused
                    ? 'This category is not left in. Recut the episode to apply it.'
                    : heldContext
                      ? heldHelper
                      : boundariesMoved
                      ? 'Confirm will save adjusted boundaries.'
                      : hideConfirm
                        ? 'This ad is already cut. Move a boundary to save an adjustment.'
                        : 'Confirm will record this ad as-detected.'}
                </div>
              </div>
              {/* Equal-width buttons across viewports; 4-button held review wraps to a 2x2 grid on phones. */}
              <div className={`${!keptByCategory && heldContext ? 'grid grid-cols-2 sm:flex sm:items-stretch' : 'flex items-stretch'} gap-1.5 sm:gap-2 w-full sm:w-auto`}>
                <button type="button" onClick={onSkip}
                  className={`${btnBase} ${btnOutline} flex-1 sm:flex-none sm:min-w-[7rem] basis-0`}
                  title={keptByCategory
                    ? (hasNext ? 'Go to the next ad (S)' : 'Close (S)')
                    : (hasNext ? 'Skip and advance to the next ad (S)' : 'Skip (S)')}>
                  {/* With no verdict to give, a category change is already saved: nothing is skipped. */}
                  {keptByCategory ? (hasNext ? 'Next' : 'Close') : (
                    <>
                      <span className="sm:hidden">Skip</span>
                      <span className="hidden sm:inline">{hasNext ? 'Skip and next' : 'Skip'}</span>
                    </>
                  )}
                </button>
                {!keptByCategory && (
                  <DemoDisabled>
                    <button type="button" onClick={handleReject}
                      className={`${btnBase} ${btnDestructive} flex-1 sm:flex-none sm:min-w-[7rem] basis-0`}
                      title={`${rejectText} (R)`}>
                      <span className="sm:hidden">{rejectText}</span>
                      <span className="hidden sm:inline">{hasNext ? `${rejectText} and next` : rejectText}</span>
                    </button>
                  </DemoDisabled>
                )}
                {!keptByCategory && heldContext && (
                  <DemoDisabled>
                    <button type="button" onClick={() => handleConfirm(true)}
                      disabled={boundaryError !== null || confirmInert}
                      className={`${btnBase} ${btnOutline} flex-1 sm:flex-none sm:min-w-[7rem] basis-0`}
                      title={boundaryError
                        ?? 'Saves this span and does not cut yet. Use Cut now in the section when you are ready.'}>
                      Save, cut later
                    </button>
                  </DemoDisabled>
                )}
                {!keptByCategory && (
                  <DemoDisabled>
                    <button type="button" onClick={() => handleConfirm(false)}
                      disabled={boundaryError !== null || confirmInert}
                      className={`${btnBase} ${btnPrimary} flex-1 sm:flex-none sm:min-w-[7rem] basis-0`}
                      title={boundaryError
                        ?? (confirmInert
                          ? 'Already cut. Move a boundary to save an adjustment.'
                          : `${confirmText} (C)`)}>
                      <span className="sm:hidden">Confirm</span>
                      <span className="hidden sm:inline">{hasNext ? `${confirmText} and next` : confirmText}</span>
                    </button>
                  </DemoDisabled>
                )}
              </div>
            </>
          )}
        </div>
      </div>
      {confirmation}
      {showSplit && (
        <SplitMarkerModal
          target={{
            podcastSlug: item.podcastSlug,
            episodeId: item.episodeId,
            start: item.start,
            end: item.end,
          }}
          onClose={() => setShowSplit(false)}
          onSplit={handleSplitSaved}
        />
      )}
    </div>
  );
}

export default AdReviewModal;
