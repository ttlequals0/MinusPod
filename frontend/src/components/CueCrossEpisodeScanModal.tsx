import { Modal, dialogFooterBtn } from './Modal';
import { IS_DEMO } from '../demo/flag';
import { DEMO_AUDIO_TOOLTIP } from '../demo/copy';
import { DemoDisabled } from './DemoDisabled';
import { useId, useState } from 'react';
import { useQueries, useQuery } from '@tanstack/react-query';
import { ChevronDown, ChevronRight, Play, Square } from 'lucide-react';
import LoadingSpinner from './LoadingSpinner';
import QueryError from './QueryError';
import CueMarkModal from './CueMarkModal';
import { ghostBtn, primaryBtn } from './cueScanStyles';
import { useScanQuery } from '../hooks/useScanQuery';
import {
  crossEpisodeScan,
  type CrossEpisodeCandidate,
  type CrossEpisodeScanResponse,
} from '../api/cueTemplates';
import { episodeOriginalUrl, getEpisode, getEpisodes } from '../api/feeds';
import type { Episode } from '../api/types';
import { formatDate, formatTimestamp } from '../utils/format';
import { useAuditionPlayer } from '../hooks/useAuditionPlayer';
import Checkbox from './Checkbox';
import { btnOutline, btnPrimary } from './buttonStyles';
import { focusRing } from './fieldStyles';
import { badgeBase, tint } from './badgeStyles';
import { cardTitle } from './pageStyles';

const PICKER_PAGE_SIZE = 50;
// Maximum episodes a user may select for the cross-episode scan (server cap).
const CROSS_EPISODE_MAX = 5;
const CROSS_EPISODE_MIN = 2;

interface CueCrossEpisodeScanModalProps {
  slug: string;
  captureMinSeconds: number;
  captureMaxSeconds: number;
  captureMaxIntroSeconds: number;
  captureMaxOutroSeconds: number;
  onClose: () => void;
  onSaved: () => void;
}

export default function CueCrossEpisodeScanModal({
  slug,
  captureMinSeconds,
  captureMaxSeconds,
  captureMaxIntroSeconds,
  captureMaxOutroSeconds,
  onClose,
  onSaved,
}: CueCrossEpisodeScanModalProps) {
  const titleId = useId();
  const [pickerPage, setPickerPage] = useState(0);
  // Selected episodes in click order (first = target). Full objects, not ids,
  // so title/duration survive paging away from the page they were picked on.
  const [selected, setSelected] = useState<Episode[]>([]);
  // Phase: picker -> results (scanning/ready/error handled in scanQuery state).
  const [phase, setPhase] = useState<'picker' | 'results'>('picker');
  // Seed for CueMarkModal when a candidate's "Make template" is clicked.
  const [seed, setSeed] = useState<CrossEpisodeCandidate | null>(null);
  // Per-candidate breakdown expansion (one at a time), keyed `${start}-${end}`.
  const [expandedKey, setExpandedKey] = useState<string | null>(null);
  // Shared windowed playback for candidate rows and per-match chips. No
  // preloadSrc: rows play different episodes' originals.
  const { playingKey, toggle: togglePlayback, stop: stopPlayback, audioElement } =
    useAuditionPlayer();

  const pickerQuery = useQuery({
    queryKey: ['cue-template-picker', slug, pickerPage],
    queryFn: () =>
      getEpisodes(slug, {
        limit: PICKER_PAGE_SIZE,
        offset: pickerPage * PICKER_PAGE_SIZE,
        status: 'completed',
        sortBy: 'published',
        sortDir: 'desc',
      }),
    enabled: !!slug,
  });

  const pickerEpisodes = (pickerQuery.data?.episodes ?? [])
    .filter((ep) => ep.hasOriginalAudio !== false);
  const pickerTotal = pickerQuery.data?.total ?? 0;
  const pickerTotalPages = Math.max(1, Math.ceil(pickerTotal / PICKER_PAGE_SIZE));

  const selectedIds = selected.map((ep) => ep.id);

  // React Query scan: enabled once user advances to results phase.
  // Polling stops when status is no longer 'scanning'.
  const scanQueryKey = ['cue-cross-episode-scan', slug, selectedIds];
  const { data: scanData, scanning, scanError, rescan } =
    useScanQuery<CrossEpisodeScanResponse>({
      queryKey: scanQueryKey,
      queryFn: () => crossEpisodeScan(slug, selectedIds),
      rescanFn: () => crossEpisodeScan(slug, selectedIds, true),
      enabled: phase === 'results' && selected.length >= CROSS_EPISODE_MIN,
      savedErrorFallback: 'Could not scan episodes.',
      thrownError: 'Could not scan episodes. Try again.',
    });

  const candidates: CrossEpisodeCandidate[] = scanData?.candidates ?? [];
  // Total episodes the badge denominator refers to (M); prefer the response's
  // set, fall back to the current selection while no response has arrived.
  const episodeCount = scanData?.episodeIds?.length ?? selectedIds.length;

  // Candidate times are in the response's targetEpisodeId frame. The server cache keys on the sorted id set, so
  // a cached scan queued in another order returns a different episode's timeline than selected[0]. Take the
  // display/seed episode from the response; fall back to selected[0] until one arrives.
  const targetEpId = scanData?.targetEpisodeId ?? selected[0]?.id;
  const knownTargetEp =
    selected.find((ep) => ep.id === targetEpId) ??
    pickerEpisodes.find((ep) => ep.id === targetEpId);

  // If the response names an episode we do not hold metadata for (cached scan
  // from another order/page), fetch the minimal metadata it needs.
  const fetchedTargetQuery = useQuery({
    queryKey: ['cue-xep-target-episode', slug, targetEpId],
    queryFn: () => getEpisode(slug, targetEpId as string),
    enabled: !!slug && !!targetEpId && !knownTargetEp,
  });
  const targetEp: Episode | undefined =
    knownTargetEp ?? fetchedTargetQuery.data ?? undefined;

  // One key format for playWindow and the playingKey comparisons in the rows.
  const playKey = (episodeId: string, start: number, end: number) =>
    `${episodeId}:${start}:${end}`;

  // Play [start, end] of one episode's retained original; clicking the owning
  // button again stops it.
  const audioAvailable = !IS_DEMO;
  const playWindow = (episodeId: string, start: number, end: number) =>
    togglePlayback(
      playKey(episodeId, start, end),
      episodeOriginalUrl(slug, episodeId),
      start,
      end,
    );

  // Titles for the per-episode breakdown: known metadata first, then fetch ids the modal never held (cached scan
  // from another selection/page). The target id is excluded; fetchedTargetQuery above fetches it.
  const breakdownIds = scanData?.episodeIds ?? [];
  const titleById = new Map<string, string>();
  for (const ep of [...selected, ...pickerEpisodes]) {
    if (!titleById.has(ep.id)) titleById.set(ep.id, ep.title);
  }
  if (targetEp) titleById.set(targetEp.id, targetEp.title);
  const unknownTitleQueries = useQueries({
    queries: breakdownIds
      .filter((id) => id !== targetEpId && !titleById.has(id))
      .map((id) => ({
        queryKey: ['cue-xep-episode-title', slug, id],
        queryFn: () => getEpisode(slug, id),
        enabled: !!slug,
      })),
  });
  for (const q of unknownTitleQueries) {
    if (q.data) titleById.set(q.data.id, q.data.title);
  }

  const toggleEpisode = (ep: Episode) => {
    setSelected((prev) => {
      if (prev.some((p) => p.id === ep.id)) return prev.filter((p) => p.id !== ep.id);
      if (prev.length >= CROSS_EPISODE_MAX) return prev;
      return [...prev, ep];
    });
  };

  // Picker phase
  if (phase === 'picker') {
    return (
      <Modal
        onClose={onClose}
        ariaLabelledBy={titleId}
        panelClassName="text-foreground w-full max-w-2xl"
        header={(
          <div className="min-w-0">
            <h2 id={titleId} className={cardTitle}>Find cues across episodes</h2>
            <p className="mt-0.5 text-xs text-muted-foreground">
              Select {CROSS_EPISODE_MIN} to {CROSS_EPISODE_MAX} episodes. Results use the first selected episode&apos;s timeline.
            </p>
          </div>
        )}
        footer={(
          <div className="w-full space-y-2.5">
            <p className="text-xs text-muted-foreground truncate">
              {selected.length === 0 && 'Select at least 2 episodes.'}
              {selected.length === 1 && 'Select 1 more episode.'}
              {selected.length >= CROSS_EPISODE_MIN && (
                <>
                  {selected.length} selected{selected.length === CROSS_EPISODE_MAX ? ' (max)' : ''}
                  {targetEp && (
                    <>, target: <span className="font-medium text-foreground">{targetEp.title}</span></>
                  )}
                </>
              )}
            </p>
            <div className="flex w-full justify-end gap-2 max-sm:[&>*]:flex-auto">
              <button type="button" onClick={onClose} className={`${dialogFooterBtn} ${btnOutline}`}>
                Cancel
              </button>
              <button
                type="button"
                className={`${dialogFooterBtn} ${btnPrimary}`}
                disabled={selected.length < CROSS_EPISODE_MIN}
                onClick={() => setPhase('results')}
              >
                Scan
              </button>
            </div>
          </div>
        )}
      >
        <div className="p-4 space-y-3">
          <div className="border border-border rounded-lg overflow-hidden">
            {pickerQuery.isLoading && <div className="p-4"><LoadingSpinner size="sm" /></div>}
            {pickerQuery.error && (
              <div className="p-3">
                <QueryError title="Could not load episodes." onRetry={() => void pickerQuery.refetch()} retrying={pickerQuery.isFetching} />
              </div>
            )}
            {!pickerQuery.isLoading && !pickerQuery.error && pickerEpisodes.length === 0 && (
              <p className="p-4 text-sm text-muted-foreground">No episodes with retained original audio yet.</p>
            )}
            {pickerEpisodes.length > 0 && (
              <ul className="divide-y divide-border">
                {pickerEpisodes.map((ep) => {
                  const checked = selectedIds.includes(ep.id);
                  const atMax = !checked && selectedIds.length >= CROSS_EPISODE_MAX;
                  const rank = selectedIds.indexOf(ep.id);
                  return (
                    <li key={ep.id}>
                      <label
                        htmlFor={`cue-scan-ep-${ep.id}`}
                        className={`flex items-start gap-3 px-3 py-2.5 cursor-pointer select-none ${atMax ? 'opacity-50 cursor-not-allowed' : 'hover:bg-muted/50'}`}
                      >
                        <Checkbox
                          id={`cue-scan-ep-${ep.id}`}
                          checked={checked}
                          disabled={atMax}
                          onChange={() => toggleEpisode(ep)}
                          className="mt-0.5 shrink-0"
                          ariaLabel={`Select episode ${ep.title}`}
                        />
                        <div className="flex-1 min-w-0">
                          <div className="flex items-center gap-2 min-w-0">
                            <span className="text-sm font-medium truncate min-w-0">{ep.title}</span>
                            {rank === 0 && (
                              <span className={`${badgeBase} ${tint.primary} shrink-0`}>
                                Target
                              </span>
                            )}
                          </div>
                          <p className="text-xs text-muted-foreground">
                            {ep.published ? formatDate(ep.published) : '-'}
                            {typeof ep.duration === 'number' && ep.duration > 0
                              ? ` · ${Math.round(ep.duration / 60)} min` : ''}
                          </p>
                        </div>
                      </label>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>

          {pickerTotalPages > 1 && (
            <div className="flex items-center justify-between text-sm">
              <button
                type="button"
                className={ghostBtn}
                onClick={() => setPickerPage((p) => Math.max(0, p - 1))}
                disabled={pickerPage === 0}
              >
                Prev
              </button>
              <span className="text-muted-foreground">
                Page {pickerPage + 1} of {pickerTotalPages}
              </span>
              <button
                type="button"
                className={ghostBtn}
                onClick={() => setPickerPage((p) => Math.min(pickerTotalPages - 1, p + 1))}
                disabled={pickerPage + 1 >= pickerTotalPages}
              >
                Next
              </button>
            </div>
          )}
        </div>
      </Modal>
    );
  }

  // Results phase
  return (
    <>
      <Modal
        onClose={onClose}
        closeOnEscape={!seed}
        ariaLabelledBy={titleId}
        panelClassName="text-foreground w-full max-w-2xl"
        header={(
          <div className="min-w-0">
            <h2 id={titleId} className={cardTitle}>Cross-episode scan</h2>
            {targetEp && (
              <p className="mt-0.5 text-xs text-muted-foreground truncate" title={targetEp.title}>
                Results on: {targetEp.title}
              </p>
            )}
          </div>
        )}
        footer={(
          <div className="flex w-full justify-end gap-2 max-sm:[&>*]:flex-auto">
            <button
              type="button"
              className={`${dialogFooterBtn} ${btnOutline}`}
              onClick={() => {
                stopPlayback();
                setPhase('picker');
              }}
            >
              Change episodes
            </button>
            <button type="button" onClick={onClose} className={`${dialogFooterBtn} ${btnOutline}`}>
              Close
            </button>
          </div>
        )}
      >
        <div className="p-4 space-y-3">
          {!scanning && (
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                className={ghostBtn}
                onClick={() => {
                  stopPlayback();
                  setExpandedKey(null);
                  rescan();
                }}
              >
                Rescan
              </button>
            </div>
          )}

          {scanning && (
            <p role="status" className="text-sm text-muted-foreground flex items-center gap-2">
              <LoadingSpinner size="sm" inline /> Scanning audio, this can take a minute...
            </p>
          )}
          {!scanning && scanError && (
            <p role="alert" className="text-sm text-destructive">{scanError}</p>
          )}
          {!scanning && !scanError && scanData?.status === 'ready' && candidates.length === 0 && (
            <p className="text-sm text-muted-foreground">No recurring segments found.</p>
          )}
          {!scanning && !scanError && candidates.length > 0
            && candidates.some((c) => !c.episodes) && (
            <p className="text-xs text-muted-foreground">
              Some rows have no per-episode matches yet. Rescan to fill them in.
            </p>
          )}

          {candidates.length > 0 && (
            <ul className="divide-y divide-border border border-border rounded-lg overflow-hidden">
              {candidates.map((c) => {
                const rowKey = `${c.start}-${c.end}`;
                const rowPlayKey = targetEpId
                  ? playKey(targetEpId, c.start, c.end)
                  : undefined;
                const expanded = expandedKey === rowKey;
                const playLabel = playingKey === rowPlayKey ? 'Stop candidate' : 'Play candidate';
                return (
                  <li key={rowKey} className="px-3 py-2 text-sm">
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
                      <DemoDisabled when={!audioAvailable} title={DEMO_AUDIO_TOOLTIP}>
                        <button
                          type="button"
                          className={`shrink-0 pointer-coarse:min-h-11 pointer-coarse:min-w-11 inline-flex items-center justify-center ${ghostBtn}`}
                          onClick={() => targetEpId && playWindow(targetEpId, c.start, c.end)}
                          disabled={!targetEpId || !audioAvailable}
                          title={audioAvailable ? playLabel : undefined}
                          aria-label={playLabel}
                        >
                          {playingKey === rowPlayKey ? <Square size={14} aria-hidden="true" /> : <Play size={14} aria-hidden="true" />}
                        </button>
                      </DemoDisabled>
                      <div className="flex-1 min-w-28">
                        <span className="font-mono text-sm whitespace-nowrap">
                          {formatTimestamp(c.start)} - {formatTimestamp(c.end)}
                        </span>
                        <span className="ml-2 text-xs text-muted-foreground">
                          {(c.end - c.start).toFixed(2)}s
                        </span>
                        {c.episodeMatches != null && (
                          <span className={`${badgeBase} ml-2 ${tint.blue}`}>
                            {/* episodeMatches counts SIBLINGS; the target is always a match too, so +1. */}
                            In {c.episodeMatches + 1} of {episodeCount} episodes
                          </span>
                        )}
                      </div>
                      {c.episodes && (
                        <button
                          type="button"
                          className={`shrink-0 p-1 pointer-coarse:min-h-11 pointer-coarse:min-w-11 inline-flex items-center justify-center rounded text-muted-foreground hover:text-foreground ${focusRing}`}
                          onClick={() => setExpandedKey(expanded ? null : rowKey)}
                          aria-label={expanded ? 'Hide per-episode matches' : 'Show per-episode matches'}
                          aria-expanded={expanded}
                        >
                          {expanded ? <ChevronDown size={16} aria-hidden="true" /> : <ChevronRight size={16} aria-hidden="true" />}
                        </button>
                      )}
                      <button
                        type="button"
                        className={`shrink-0 ${primaryBtn}`}
                        onClick={() => setSeed(c)}
                      >
                        Make template
                      </button>
                    </div>
                    {expanded && c.episodes && (
                      <ul className="mt-2 sm:ml-9 space-y-2">
                        {c.episodes.map((epm) => (
                          <li key={epm.episodeId} className="text-xs">
                            <span className="font-medium">
                              {titleById.get(epm.episodeId) ?? epm.episodeId}
                            </span>
                            <span className="ml-2 text-muted-foreground">
                              {epm.matchCount === 0
                                ? 'Not found'
                                : `${epm.matchCount} match${epm.matchCount === 1 ? '' : 'es'}`}
                            </span>
                            {epm.matches.length > 0 && (
                              <div className="mt-1 flex flex-wrap gap-1">
                                {epm.matches.map((m) => {
                                  const mKey = playKey(epm.episodeId, m.start, m.end);
                                  return (
                                    <DemoDisabled key={mKey} when={!audioAvailable} title={DEMO_AUDIO_TOOLTIP}>
                                      <button
                                        type="button"
                                        className={`inline-flex items-center gap-1 px-1.5 py-0.5 pointer-coarse:min-h-11 pointer-coarse:px-2.5 rounded border border-border font-mono hover:bg-muted/50 ${focusRing}`}
                                        onClick={() => playWindow(epm.episodeId, m.start, m.end)}
                                        disabled={!audioAvailable}
                                        aria-label={playingKey === mKey
                                          ? `Stop match at ${formatTimestamp(m.start)}`
                                          : `Play match at ${formatTimestamp(m.start)}`}
                                      >
                                        {playingKey === mKey ? <Square size={10} aria-hidden="true" /> : <Play size={10} aria-hidden="true" />}
                                        {formatTimestamp(m.start)}
                                      </button>
                                    </DemoDisabled>
                                  );
                                })}
                              </div>
                            )}
                          </li>
                        ))}
                      </ul>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
          {audioElement}
        </div>
      </Modal>

      {seed && targetEp && (
        <CueMarkModal
          podcastSlug={slug}
          episodeId={targetEp.id}
          episodeTitle={targetEp.title}
          episodeDuration={targetEp.duration ?? 0}
          initialStart={seed.start}
          initialEnd={seed.end}
          captureMinSeconds={captureMinSeconds}
          captureMaxSeconds={captureMaxSeconds}
          captureMaxIntroSeconds={captureMaxIntroSeconds}
          captureMaxOutroSeconds={captureMaxOutroSeconds}
          onClose={() => setSeed(null)}
          onSaved={onSaved}
          onFinalSave={() => setSeed(null)}
        />
      )}
    </>
  );
}
