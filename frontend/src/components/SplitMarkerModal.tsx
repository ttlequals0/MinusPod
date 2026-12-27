import { useId, useMemo, useRef, useState } from 'react';
import { DEMO_AUDIO_TOOLTIP } from '../demo/copy';
import { useQuery } from '@tanstack/react-query';
import {
  getSplitCandidates, submitSplit, type SplitPiece,
} from '../api/patterns';
import { episodeOriginalUrl } from '../api/feeds';
import { getSponsors } from '../api/sponsors';
import { useAuditionPlayer } from '../hooks/useAuditionPlayer';
import { useDraftClose } from '../hooks/useDraftClose';
import { Modal, dialogFooterBtn } from './Modal';
import { DemoDisabled } from './DemoDisabled';
import { SkeletonRows } from './Skeleton';
import { AuditionPlayButton } from './AuditionPlayButton';
import { Pin } from './ad-editor/Pin';
import { usePeaks } from './ad-editor/usePeaks';
import { usePeakSlice } from './ad-editor/usePeakSlice';
import { useWaveformWindow } from './ad-editor/useWaveformWindow';
import ZoomControl from './ad-editor/ZoomControl';
import { WaveformError, WaveformLoading } from './ad-editor/WaveformStatus';
import { SponsorInput, type SponsorOption } from './ad-editor/SponsorInput';
import {
  commitTimeInput, formatTime, timeInputKeyDown,
} from '../utils/adReviewHelpers';
import { Plus } from 'lucide-react';
import { btnBase, btnPrimary, btnOutline, btnGhost } from './buttonStyles';
import { inputBase } from './fieldStyles';

// Matches MIN_AD_DURATION in src/config.py. A piece shorter than this is not an
// ad the validator would accept, so the server rejects it too.
const MIN_PIECE_SECONDS = 7.0;

const ZOOM_MIN = 1;
const ZOOM_MAX = 50;

interface SplitMarkerTarget {
  podcastSlug: string;
  episodeId: string;
  start: number;
  end: number;
}

interface Props {
  target: SplitMarkerTarget;
  onClose: () => void;
  onSplit: (result: { markerCount: number; patternIds: number[] }) => void;
}

interface PieceView {
  start: number;
  end: number;
  text: string;
  sponsor: string;
}

function piecesFrom(
  start: number, end: number, dividers: number[], base: SplitPiece[],
  sponsors: Array<string | undefined>,
): PieceView[] {
  const bounds = [start, ...dividers, end];
  const out: PieceView[] = [];
  for (let i = 0; i < bounds.length - 1; i += 1) {
    // Text is a preview from the server's original geometry, so after a drag it stays the nearest piece's words:
    // enough to name the sponsor, with no refetch per pointer move. Most-overlapping wins, or a nudged divider
    // would flip the guess to whichever piece it barely touches.
    let nearest: SplitPiece | undefined;
    let bestOverlap = 0;
    for (const p of base) {
      const overlap = Math.min(p.end, bounds[i + 1]) - Math.max(p.start, bounds[i]);
      if (overlap > bestOverlap) {
        bestOverlap = overlap;
        nearest = p;
      }
    }
    out.push({
      start: bounds[i],
      end: bounds[i + 1],
      text: nearest?.text ?? '',
      sponsor: sponsors[i] ?? nearest?.sponsor ?? '',
    });
  }
  return out;
}

function tooShort(pieces: PieceView[]): number | null {
  const idx = pieces.findIndex((p) => p.end - p.start < MIN_PIECE_SECONDS);
  return idx === -1 ? null : idx;
}

// Amplitude strip for the span. Renders the peak slice directly rather than
// mounting a third WaveSurfer instance: splitting needs to see where speech
// stops, not scrub a decorative region, and the peaks are already fetched.
function PeakStrip({ peaks }: { peaks: number[] | null }) {
  if (!peaks || peaks.length === 0) {
    return <div className="h-20 bg-secondary rounded" aria-hidden />;
  }
  // ~200 gapless bars: per-bar gaps at this density would out-measure the
  // bars themselves on a phone-width strip and render as empty space.
  const step = Math.max(1, Math.ceil(peaks.length / 200));
  const bars: number[] = [];
  for (let i = 0; i < peaks.length; i += step) {
    let v = 0;
    for (let j = i; j < Math.min(i + step, peaks.length); j += 1) {
      v = Math.max(v, peaks[j]);
    }
    bars.push(v);
  }
  const max = Math.max(...bars, 0.01);
  return (
    <div className="h-20 bg-secondary rounded flex items-center overflow-hidden" aria-hidden>
      {bars.map((v, i) => (
        <div
          key={i}
          className="flex-1 bg-primary min-w-0"
          style={{ height: `${Math.max(2, (v / max) * 100)}%` }}
        />
      ))}
    </div>
  );
}

export default function SplitMarkerModal({ target, onClose, onSplit }: Props) {
  const { podcastSlug, episodeId, start, end } = target;
  const titleId = useId();
  const containerRef = useRef<HTMLDivElement>(null);
  const playheadRef = useRef((start + end) / 2);
  const audition = useAuditionPlayer();
  const originalUrl = episodeOriginalUrl(podcastSlug, episodeId);

  const [dividers, setDividers] = useState<number[] | null>(null);
  // Sparse array parallel to pieces: sponsors[i] overrides piece i's sponsor.
  const [sponsors, setSponsors] = useState<Array<string | undefined>>([]);
  // Draft text for the divider time inputs while one is being typed in;
  // null re-derives every field from the divider values (drags stay live).
  const [divInputs, setDivInputs] = useState<Record<number, string> | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ['splitCandidates', podcastSlug, episodeId, start, end],
    queryFn: () => getSplitCandidates(podcastSlug, episodeId, start, end),
  });
  const sponsorsQuery = useQuery({ queryKey: ['sponsors'], queryFn: () => getSponsors() });
  const sponsorOptions: SponsorOption[] = useMemo(
    () => (sponsorsQuery.data ?? []).map((s) => ({ id: s.id, name: s.name })),
    [sponsorsQuery.data],
  );

  // Server candidates seed the dividers once; after that the user owns them.
  // Memoized so the fallback array identity is stable across renders.
  const effectiveDividers = useMemo(
    () => dividers ?? (data ? data.candidates.map((c) => c.time) : []),
    [dividers, data],
  );

  const span = Math.max(0.5, end - start);
  const window_ = useWaveformWindow(
    end, (start + end) / 2, playheadRef, ZOOM_MIN, ZOOM_MAX,
    Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, end / span)),
  );
  // Fetch peaks from episode start: usePeakSlice indexes by absolute time,
  // so a window-scoped fetch would slice past the array and render nothing.
  const { peaks, peakResolutionMs, peaksError, loading: peaksLoading, retry: retryPeaks } = usePeaks(
    podcastSlug, episodeId, 0, end, 0);
  const windowPeaks = usePeakSlice(
    peaks, peakResolutionMs, window_.windowStart, window_.windowEnd);

  const pieces = useMemo(
    () => piecesFrom(start, end, effectiveDividers, data?.pieces ?? [], sponsors),
    [start, end, effectiveDividers, data?.pieces, sponsors],
  );
  const shortIdx = tooShort(pieces);

  const setDivider = (i: number, t: number) => {
    const next = [...effectiveDividers];
    // Clamp within the raw neighbours instead of sorting, so divider order
    // never changes after seeding and index-keyed sponsors stay aligned.
    const lo = i === 0 ? start : next[i - 1];
    const hi = i === next.length - 1 ? end : next[i + 1];
    next[i] = Math.min(Math.max(t, lo), hi);
    setDividers(next);
    setDivInputs(null);
  };

  // `at` must fall inside pieceIndex and leave both halves above the floor.
  const insertDivider = (at: number, pieceIndex: number) => {
    setDividers([...effectiveDividers, at].sort((a, b) => a - b));
    setDivInputs(null);
    // The piece splits in two; its new second half has no override yet.
    setSponsors((prev) => {
      const next = [...prev];
      next.splice(pieceIndex + 1, 0, undefined);
      return next;
    });
  };

  const addDivider = () => {
    // Drop it in the middle of the longest piece, which is where another ad is
    // most likely hiding and where there is room for one.
    let best = 0;
    pieces.forEach((p, i) => {
      if (p.end - p.start > pieces[best].end - pieces[best].start) best = i;
    });
    insertDivider((pieces[best].start + pieces[best].end) / 2, best);
  };

  // Placing a divider by dragging is unreachable on a phone once the waveform
  // is zoomed, so this puts one where you are listening. Falls back to the
  // midpoint rule when the playhead sits too close to an existing boundary.
  const addDividerAtPlayhead = () => {
    const at = playheadRef.current;
    const i = pieces.findIndex((p) => at > p.start && at < p.end);
    const fits = i >= 0
      && at - pieces[i].start >= MIN_PIECE_SECONDS
      && pieces[i].end - at >= MIN_PIECE_SECONDS;
    if (fits) insertDivider(at, i);
    else addDivider();
  };

  const removeDivider = (i: number) => {
    setDividers(effectiveDividers.filter((_, idx) => idx !== i));
    setDivInputs(null);
    // Pieces i and i+1 merge; the merged piece keeps the earlier override.
    setSponsors((prev) => {
      const next = [...prev];
      next.splice(i, 2, prev[i] ?? prev[i + 1]);
      return next;
    });
  };

  const submit = async () => {
    setSaving(true);
    setSaveError(null);
    try {
      const result = await submitSplit(
        podcastSlug, episodeId, { start, end }, effectiveDividers,
        pieces.map((p) => ({ sponsor: p.sponsor || undefined })),
      );
      onSplit(result);
    } catch (e) {
      console.error('Split failed', e);
      setSaveError('Could not split ad block. Try again.');
    } finally {
      setSaving(false);
    }
  };

  const windowDuration = Math.max(0.001, window_.windowEnd - window_.windowStart);
  // Clamped to the window so off-window pieces collapse to zero width
  // instead of getting phantom widths that misalign the strip.
  const pctOf = (t: number) => Math.min(100, Math.max(
    0, ((t - window_.windowStart) / windowDuration) * 100));

  const sponsorWrapRefs = useRef<Array<HTMLDivElement | null>>([]);
  const focusSponsor = (i: number) => {
    sponsorWrapRefs.current[i]?.querySelector('input')?.focus();
  };

  const dirty = dividers !== null || sponsors.some((s) => s !== undefined);
  const { requestClose, confirmation } = useDraftClose(dirty, onClose, saving);

  const timeInputCls = `w-24 ${inputBase} font-mono disabled:opacity-60`;

  // Editable divider time field; the outer block bounds render disabled.
  const dividerField = (dividerIdx: number, label: string) => {
    const t = effectiveDividers[dividerIdx];
    return (
      <input
        type="text"
        inputMode="numeric"
        aria-label={label}
        className={timeInputCls}
        value={divInputs?.[dividerIdx] ?? formatTime(t)}
        onChange={(e) => setDivInputs({
          ...(divInputs ?? {}), [dividerIdx]: e.target.value,
        })}
        onBlur={(e) => commitTimeInput(
          e.target.value, t, end,
          (v) => setDivider(dividerIdx, v),
          () => setDivInputs(null),
        )}
        onKeyDown={timeInputKeyDown(t, () => setDivInputs(null))}
      />
    );
  };

  return (
    <>
    <Modal
      ariaLabelledBy={titleId}
      onClose={requestClose}
      closeDisabled={saving}
      closeOnEscape={!saving}
      panelClassName="max-w-4xl w-full"
      header={(
        <div className="min-w-0">
          <h2 id={titleId} className="text-lg font-semibold text-foreground">Split ad block</h2>
          <p className="text-sm text-muted-foreground mt-1">
            Add or drag dividers between ads.
          </p>
        </div>
      )}
      footer={!isLoading && !isError ? (
        <div className="flex items-center gap-2 flex-wrap max-sm:w-full max-sm:grid max-sm:grid-cols-2">
          <button
            type="button"
            onClick={addDivider}
            disabled={saving}
            className={`${dialogFooterBtn} ${btnOutline}`}
          >
            <Plus className="w-4 h-4" aria-hidden="true" />
            Add divider
          </button>
          <button
            type="button"
            onClick={addDividerAtPlayhead}
            disabled={saving}
            className={`${dialogFooterBtn} ${btnOutline}`}
          >
            <span className="md:hidden">At playhead</span>
            <span className="hidden md:inline">Add divider at playhead</span>
          </button>
          <button
            type="button"
            onClick={requestClose}
            disabled={saving}
            className={`${dialogFooterBtn} ${btnOutline}`}
          >
            Cancel
          </button>
          <DemoDisabled>
            <button
              type="button"
              onClick={submit}
              disabled={saving || shortIdx !== null || effectiveDividers.length === 0}
              className={`${dialogFooterBtn} ${btnPrimary} max-sm:w-full`}
            >
              {saving ? 'Splitting...' : `Split into ${pieces.length} ${pieces.length === 1 ? 'ad' : 'ads'}`}
            </button>
          </DemoDisabled>
        </div>
      ) : undefined}
    >
      <div className="p-4 space-y-4">
        {isLoading && <SkeletonRows count={3} />}

        {isError && (
          <div className="space-y-3">
            <p className="text-sm text-destructive" role="alert">
              Could not load suggested dividers.
            </p>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => refetch()}
                className={`${dialogFooterBtn} ${btnOutline}`}
              >
                Retry
              </button>
              <button
                type="button"
                onClick={requestClose}
                className={`${dialogFooterBtn} ${btnGhost}`}
              >
                Cancel
              </button>
            </div>
          </div>
        )}

        {!isLoading && !isError && (
          <>
            {data && data.candidates.length === 0 && dividers === null && (
              <p className="text-sm text-warning">
                No sponsor transition found. Add a divider where one ad
                ends.
              </p>
            )}

            {/* Waveform plus the dividers laid over it. */}
            <div ref={containerRef} className="relative">
              <PeakStrip peaks={windowPeaks} />
              {peaksLoading && (
                <WaveformLoading className="absolute left-2 top-2 z-20 rounded bg-secondary/90 px-1 pointer-events-none" />
              )}
              {effectiveDividers.map((t, i) => (
                <Pin
                  key={i}
                  kind="divider"
                  boundary={t}
                  windowStart={window_.windowStart}
                  windowDuration={windowDuration}
                  containerRef={containerRef}
                  onChange={(next) => setDivider(i, next)}
                  minBoundary={i === 0 ? start : effectiveDividers[i - 1]}
                  maxBoundary={i === effectiveDividers.length - 1
                    ? end : effectiveDividers[i + 1]}
                  minSeparation={MIN_PIECE_SECONDS}
                  totalDuration={end}
                />
              ))}
            </div>

            {/* Outside the pin overlay so no divider crosses it. */}
            {peaksError && <WaveformError onRetry={retryPeaks} />}

            {/* The piece strip: one segment per resulting ad, gapped so the
                boundaries read as boundaries rather than a colour change. */}
            <div className="flex gap-0.5 min-h-6 pointer-coarse:min-h-11" data-testid="piece-strip">
              {pieces.map((p, i) => {
                const width = pctOf(p.end) - pctOf(p.start);
                // Off-window pieces get no segment; their rows below remain.
                if (width <= 0) return null;
                return (
                  <button
                    type="button"
                    key={i}
                    onClick={() => focusSponsor(i)}
                    className={`rounded text-[10px] flex items-center justify-center gap-1 px-1 overflow-hidden focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring ${
                      i === shortIdx
                        ? 'bg-destructive/20 text-destructive-on-tint border border-destructive'
                        : 'bg-primary/20 text-primary-on-tint'
                    }`}
                    style={{ width: `${Math.max(2, width)}%` }}
                    title={`${formatTime(p.start)} to ${formatTime(p.end)}`}
                  >
                    {p.sponsor && <span className="truncate min-w-0">{p.sponsor}</span>}
                    <span className="shrink-0">{Math.round(p.end - p.start)}s</span>
                  </button>
                );
              })}
            </div>

            <ZoomControl
              value={window_.zoom}
              min={ZOOM_MIN}
              max={ZOOM_MAX}
              onChange={(z) => window_.setZoom(z)}
              onZoomIn={window_.zoomIn}
              onZoomOut={window_.zoomOut}
            />

            {/* One row per resulting ad: play it, name its sponsor. */}
            <div className="space-y-2" data-testid="piece-rows">
              {pieces.map((p, i) => (
                <div key={i} className="flex items-center gap-2 flex-wrap">
                  <AuditionPlayButton
                    playing={audition.playingKey === `piece-${i}`}
                    onClick={() => audition.toggle(
                      `piece-${i}`, originalUrl,
                      p.start, p.end)}
                    disabled={!originalUrl}
                    title={originalUrl ? undefined : DEMO_AUDIO_TOOLTIP}
                    size="field"
                  />
                  <span className="flex items-center gap-1 shrink-0">
                    {i === 0 ? (
                      <input type="text" disabled className={timeInputCls}
                        aria-label={`Ad ${i + 1} start time`}
                        title="The block's own start"
                        value={formatTime(p.start)} readOnly />
                    ) : dividerField(i - 1, `Ad ${i + 1} start time`)}
                    <span className="text-xs text-muted-foreground">to</span>
                    {i === pieces.length - 1 ? (
                      <input type="text" disabled className={timeInputCls}
                        aria-label={`Ad ${i + 1} end time`}
                        title="The block's own end"
                        value={formatTime(p.end)} readOnly />
                    ) : dividerField(i, `Ad ${i + 1} end time`)}
                  </span>
                  <div
                    className="flex-1 min-w-[180px] sm:max-w-72"
                    ref={(el) => { sponsorWrapRefs.current[i] = el; }}
                  >
                    <SponsorInput
                      value={p.sponsor}
                      onChange={(v) => setSponsors((prev) => {
                        const next = [...prev];
                        next[i] = v;
                        return next;
                      })}
                      sponsors={sponsorOptions}
                      placeholder="Choose or type a sponsor"
                      ariaLabel={`Ad ${i + 1} sponsor`}
                    />
                  </div>
                  {i > 0 && (
                    <button
                      type="button"
                      onClick={() => removeDivider(i - 1)}
                      className={`${btnBase} sm:min-h-10 ${btnOutline}`}
                    >
                      Remove divider
                    </button>
                  )}
                </div>
              ))}
            </div>

            {shortIdx !== null && (
              <p className="text-sm text-destructive" role="alert">
                Ad {shortIdx + 1} is {(pieces[shortIdx].end - pieces[shortIdx].start).toFixed(1)}s,{' '}
                {(MIN_PIECE_SECONDS - (pieces[shortIdx].end - pieces[shortIdx].start)).toFixed(1)}s
                short of the {MIN_PIECE_SECONDS}s minimum. Move that divider or remove it.
              </p>
            )}
            {saveError && (
              <p className="text-sm text-destructive" role="alert">{saveError}</p>
            )}
          </>
        )}
      </div>
      {audition.audioElement}
    </Modal>
    {confirmation}
    </>
  );
}
