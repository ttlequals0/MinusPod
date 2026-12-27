import { useState, useEffect, useRef } from 'react';
import { Link } from 'react-router';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { storeLoginRedirect } from '../utils/loginRedirect';
import { getStageLabel } from '../utils/processingStage';
import { EPISODE_STATUS_COLORS } from '../utils/episodeStatus';
import ChevronCaret from './ChevronCaret';
import { apiRequest } from '../api/client';
import ProcessingJobProgress from './ProcessingJobProgress';
import StageBar from './StageBar';
import { failoverSourceLabel, failoverTargetLabel } from '../api/failover';
import type { ProcessingScheduleStatus, ProcessingStatus, StageDetail, WaitingEpisode } from '../api/status';
import { sponsorBlockLabel } from '../utils/sponsorBlock';
import { formatElapsed, formatTime } from '../utils/format';
import { focusRing } from './fieldStyles';
import { btnBase, btnSecondary } from './buttonStyles';
import { useUiPref, useUiPrefsHydrated } from '../utils/uiPrefs';
import { badgeBase, tint } from './badgeStyles';
import { RetryHoldButton } from './AdSieveWriteNotice';

interface ProcessingJob {
  slug: string;
  episodeId: string;
  title: string;
  podcastName: string;
  stage: string;
  progress: number;
  startedAt: number;
  elapsed: number;
  runId?: string | null;
  stageDetail?: StageDetail | null;
  lane?: 'main' | 'light' | 'stream';
}

interface QueuedEpisode {
  slug: string;
  episodeId: string;
  title: string;
  podcastName: string;
  queuedAt: number;
}

interface FeedRefresh {
  slug: string;
  podcastName: string;
  newEpisodes: number;
  startedAt: number;
}

interface OfflineService {
  service: string;
  held: number;
  // null until the maintenance tick has probed once.
  reachable: boolean | null;
  checkedAt: string | null;
  // sponsorblock entry only: up to three waiting episodes, soonest check first.
  waiting?: WaitingEpisode[];
}

interface QueueHold {
  queuePaused: boolean;
  holdUntil: string | null;
  holdSince: string | null;
  offlineHeld: number;
  offlineServices: OfflineService[];
}

interface StatusData {
  currentJob: ProcessingJob | null;
  jobs?: ProcessingJob[];
  queueLength: number;
  queuedEpisodes: QueuedEpisode[];
  feedRefreshes: FeedRefresh[];
  hold?: QueueHold;
  // AdSieve server rate limit; separate from the queue hold because it never pauses processing.
  patternServer?: { holdUntil: string | null; holdSince: string | null } | null;
  processingSchedule?: ProcessingScheduleStatus;
  failover?: ProcessingStatus['failover'];
  lastUpdated: number;
  revision?: number;
}

const SERVICE_LABELS: Record<string, string> = {
  llm: 'LLM provider',
  whisper: 'Whisper endpoint',
  sponsorblock: 'SponsorBlock',
};

function serviceLabel(service: string): string {
  return SERVICE_LABELS[service] ?? service;
}

function countLabel(n: number, noun: string): string {
  return `${n} ${noun}${n === 1 ? '' : 's'}`;
}

/** Clock time without seconds: the precision is noise on a wait of minutes. */
function formatClock(iso: string): string {
  return formatTime(iso);
}

/** Lines for a reachable SponsorBlock gate: one per listed episode, a tail for the rest. [] for any other service. */
function sponsorBlockLines(svc: OfflineService): string[] {
  if (svc.service !== 'sponsorblock' || svc.reachable === false || svc.held === 0) return [];
  const waiting = svc.waiting ?? [];
  const lines = waiting.map((ep) => {
    const label = sponsorBlockLabel({ ...ep, segmentCount: 0, note: null, lastError: null });
    return ep.title ? `"${ep.title}": ${label}.` : `${label}.`;
  });
  if (waiting.length === 0) lines.push(`${countLabel(svc.held, 'episode')} waiting on SponsorBlock.`);
  else if (svc.held > waiting.length) lines.push(`And ${svc.held - waiting.length} more waiting on SponsorBlock.`);
  lines[lines.length - 1] += ' Others keep processing.';
  return lines;
}

/** The service-centered line, used when the gate lists no episodes. */
function serviceLine(svc: OfflineService): string {
  if (svc.service === 'sponsorblock' && svc.reachable === false) {
    const tried = svc.checkedAt ? `, last tried ${formatClock(svc.checkedAt)}` : '';
    return `SponsorBlock unreachable${tried}. ${countLabel(svc.held, 'episode')} waiting. Others keep processing.`;
  }
  const state = svc.reachable === false ? 'unreachable'
    : svc.reachable === true ? 'reachable at last check'
    : 'not checked yet';
  const checked = svc.checkedAt ? `, last checked ${formatClock(svc.checkedAt)}` : '';
  return `${serviceLabel(svc.service)} ${state}. ${countLabel(svc.held, 'episode')} waiting${checked}. Others keep processing.`;
}

/** "in 12m" / "in 2h 5m", or null once the time has passed. */
function formatRelative(iso: string): string | null {
  const seconds = (new Date(iso).getTime() - Date.now()) / 1000;
  if (!Number.isFinite(seconds) || seconds <= 0) return null;
  if (seconds < 60) return 'in under a minute';
  const mins = Math.floor(seconds / 60);
  if (mins < 60) return `in ${mins}m`;
  return `in ${Math.floor(mins / 60)}h ${mins % 60}m`;
}

/** When the queue resumes, as one sentence. */
function resumesText(iso: string | null): string {
  if (!iso) return 'Resumes once the provider window resets.';
  const relative = formatRelative(iso);
  return `Resumes ${formatClock(iso)}${relative ? ` (${relative})` : ''}.`;
}

/** The rate-limit line: when the pause ends first, then when it began. */
function rateLimitText(hold: QueueHold): string {
  const started = hold.holdSince ? ` Paused since ${formatClock(hold.holdSince)}.` : '';
  return `Provider rate limit. ${resumesText(hold.holdUntil)}${started}`;
}

/** Services holding or blocking work. offlineHeld counts deferred episodes only, so waits such as SponsorBlock appear only here. */
function affectedServices(hold: QueueHold): OfflineService[] {
  return hold.offlineServices.filter((s) => s.held > 0 || s.reachable === false);
}

/** The schedule when its window is shut with work waiting; a shut window on an empty queue is normal. */
function heldBySchedule(status: StatusData | null): ProcessingScheduleStatus | undefined {
  const schedule = status?.processingSchedule;
  return schedule?.open === false && (status?.queueLength ?? 0) > 0 ? schedule : undefined;
}

/** The schedule line: the window is shut and, when known, when it opens. */
function scheduleText(schedule: ProcessingScheduleStatus): string {
  if (!schedule.nextChangeAt) return 'Outside the processing schedule.';
  const relative = formatRelative(schedule.nextChangeAt);
  return `Outside the processing schedule. Resumes ${formatClock(schedule.nextChangeAt)}${relative ? ` (${relative})` : ''}.`;
}

/** Collapsed-bar wording for a shut schedule window; compact is the phone wording. */
function scheduleHoldText(schedule: ProcessingScheduleStatus, compact = false): string {
  if (!schedule.nextChangeAt) return 'Outside schedule';
  const clock = formatClock(schedule.nextChangeAt);
  return compact ? `Resumes ${clock}` : `Outside schedule until ${clock}`;
}

/** Queue-hold wording for the collapsed bar, or null when nothing is held; compact is the phone wording. */
function queueHoldText(hold: QueueHold | undefined, compact = false): string | null {
  if (!hold) return null;
  if (hold.queuePaused) {
    if (!hold.holdUntil) return 'Queue paused';
    const clock = formatClock(hold.holdUntil);
    return compact ? `Resumes ${clock}` : `Paused until ${clock}`;
  }
  const affected = affectedServices(hold);
  if (hold.offlineHeld > 0 || affected.length > 0) {
    const down = affected.filter((s) => s.reachable === false);
    if (down.length === 1) return `${serviceLabel(down[0].service)} unreachable`;
    if (affected.length === 1 && affected[0].held > 0) {
      return `${countLabel(affected[0].held, 'episode')} waiting on ${serviceLabel(affected[0].service)}`;
    }
    return 'Waiting on a service';
  }
  return null;
}

function failoverText(failover: StatusData['failover'], compact: boolean): string | null {
  if (!failover?.active?.length) return null;
  const names = failover.active.map(failoverTargetLabel).join(', ');
  return compact ? `Failover: ${names}` : `Failover active: ${names}`;
}

/** Short summary for the collapsed bar: failover first, then the schedule hold, then any queue hold. */
function holdSummary(
  status: StatusData | null, schedule: ProcessingScheduleStatus | undefined, compact = false,
): string | null {
  const parts = [
    failoverText(status?.failover, compact),
    schedule ? scheduleHoldText(schedule, compact) : null,
    queueHoldText(status?.hold, compact),
  ]
    .filter((part): part is string => part !== null);
  return parts.length > 0 ? parts.join('; ') : null;
}

/** The running jobs in a frame, keyed slug:episodeId. Older frames carry only
 *  currentJob, so that is the fallback. */
function jobKeys(status: StatusData | null): Set<string> {
  const list = status?.jobs ?? (status?.currentJob ? [status.currentJob] : []);
  return new Set(list.map((job) => `${job.slug}:${job.episodeId}:${job.runId ?? ''}`));
}

/** Server elapsed plus seconds ticked locally since the frame carrying it arrived. */
function jobElapsed(job: ProcessingJob, now: number, receivedAt: number): number {
  return job.elapsed + (now - receivedAt) / 1000;
}

const STATUS_POLL_MS = 2000;
const STATUS_RETRY_MAX_MS = 30000;

function CountChip({ count, noun, className }: { count: number; noun: string; className: string }) {
  return (
    <span
      title={`${count} ${noun}`}
      className={`${badgeBase} shrink-0 ${className}`}
    >
      +{count}<span className="hidden sm:inline sm:ml-1"> {noun}</span>
    </span>
  );
}

function GlobalStatusBar() {
  const barRef = useRef<HTMLDivElement>(null);
  // Read from the cache the poll writes, so a retry that clears the hold there updates the bar at once.
  const { data: status = null } = useQuery<StatusData>({
    queryKey: ['processing-status'],
    queryFn: () => apiRequest<StatusData>('/status'),
    enabled: false,
  });
  const [isExpanded, setIsExpanded] = useState(false);
  const [isConnected, setIsConnected] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  // When the current status frame arrived: elapsed is the server's own
  // job.elapsed plus seconds ticked locally since this frame landed, so a
  // client clock skewed from the server's never shows a wrong duration.
  const [receivedAt, setReceivedAt] = useState(() => Date.now());
  const pollTimeoutRef = useRef<number | null>(null);
  const prevStatusRef = useRef<StatusData | null>(null);
  const queryClient = useQueryClient();

  // Dismissal is keyed by the hold's start, so a later hold shows again.
  const prefsHydrated = useUiPrefsHydrated();
  const [dismissedHold, setDismissedHold] = useUiPref('patternServerHoldDismissed');

  const jobs = status?.jobs ?? (status?.currentJob ? [status.currentJob] : []);

  // Tick the elapsed counter every second while any job is running.
  useEffect(() => {
    if (jobs.length === 0) return;
    const interval = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(interval);
  }, [jobs.length]);

  useEffect(() => {
    const controller = new AbortController();
    let stopped = false;
    let failures = 0;

    const applyStatus = (data: StatusData) => {
      queryClient.setQueryData(['processing-status'], data);
      setNow(Date.now());
      setReceivedAt(Date.now());
      const prev = prevStatusRef.current;
      const nextKeys = jobKeys(data);
      const prevKeys = jobKeys(prev);
      // A run starting matters as much as one finishing: the episode page
      // reads its jobState and active-run spend from these queries.
      if (prev && (prevKeys.size !== nextKeys.size
          || [...nextKeys].some((key) => !prevKeys.has(key)))) {
        queryClient.invalidateQueries({ queryKey: ['episode'] });
        queryClient.invalidateQueries({ queryKey: ['episodes'] });
        queryClient.invalidateQueries({ queryKey: ['feed'] });
        queryClient.invalidateQueries({ queryKey: ['feeds'] });
        queryClient.invalidateQueries({ queryKey: ['streaming-streams'] });
      }
      if (prev?.feedRefreshes?.length &&
          data.feedRefreshes.length < prev.feedRefreshes.length) {
        queryClient.invalidateQueries({ queryKey: ['feeds'] });
        queryClient.invalidateQueries({ queryKey: ['episodes'] });
      }
      prevStatusRef.current = data;
    };

    const poll = async () => {
      let delay = STATUS_POLL_MS;
      try {
        const data = await apiRequest<StatusData>(
          '/status', { signal: controller.signal, skipRetry: true },
        );
        applyStatus(data);
        failures = 0;
        setIsConnected(true);
      } catch (error) {
        if (controller.signal.aborted) return;
        failures += 1;
        delay = Math.min(STATUS_POLL_MS * (2 ** failures), STATUS_RETRY_MAX_MS);
        setIsConnected(false);
        if (error instanceof Error && error.message === 'Authentication required') {
          if (!window.location.pathname.includes('/login')) {
            storeLoginRedirect(window.location.pathname, window.location.search, window.location.hash);
          }
          return;
        }
      }
      if (!stopped) pollTimeoutRef.current = window.setTimeout(poll, delay);
    };

    void poll();

    return () => {
      stopped = true;
      controller.abort();
      if (pollTimeoutRef.current) clearTimeout(pollTimeoutRef.current);
    };
    // queryClient is stable across renders; polling is one-shot on mount.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // A hold counts as activity: an idle queue that is paused or waiting on a
  // service looks identical to an empty one, which is the case worth surfacing.
  const hold = status?.hold;
  const schedule = heldBySchedule(status);
  const holdText = [schedule ? scheduleHoldText(schedule) : null, queueHoldText(hold)]
    .filter((part): part is string => part !== null).join('; ') || null;
  const summary = holdSummary(status, schedule);
  const compactSummary = holdSummary(status, schedule, true);
  const failoverActive = status?.failover?.active ?? [];
  const queueActivity = !!status?.currentJob || (status?.queueLength ?? 0) > 0
    || (status?.feedRefreshes?.length ?? 0) > 0 || summary !== null;
  const patternHold = status?.patternServer;
  const patternHoldActive = prefsHydrated && !!patternHold?.holdUntil && Date.parse(patternHold.holdUntil) > now
    && dismissedHold !== (patternHold.holdSince ?? patternHold.holdUntil);
  const hasActivity = queueActivity || patternHoldActive;
  useEffect(() => {
    const update = () => document.documentElement.style.setProperty('--status-bar-height', `${barRef.current?.getBoundingClientRect().height ?? 0}px`);
    update();
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(update);
    if (barRef.current) observer?.observe(barRef.current);
    return () => { observer?.disconnect(); document.documentElement.style.removeProperty('--status-bar-height'); };
  }, [hasActivity]);
  if (!hasActivity) {
    return null;
  }

  const currentJob = status?.currentJob;
  const stageLabel = currentJob ? getStageLabel(currentJob.stage) : '';
  const extra = jobs.length - 1;
  const queued = status?.queueLength ?? 0;

  return (
    <div
      ref={barRef}
      // Only while it is on screen: translated away it costs a popover no room.
      data-viewport-inset={hasActivity ? 'top' : undefined}
      className={`fixed top-0 left-0 right-0 z-50 pt-[env(safe-area-inset-top)] pl-[env(safe-area-inset-left)] pr-[env(safe-area-inset-right)] bg-card border-b border-border shadow-xs transition-transform duration-300 ${
        hasActivity ? 'translate-y-0' : '-translate-y-full'
      }`}
    >
      {/* AdSieve rate limit: a notice only, processing is never held by it */}
      {patternHoldActive && patternHold?.holdUntil && (
        <div role="status" className="px-4 py-2 flex items-center justify-between gap-3">
          <p className="min-w-0 flex-1 text-xs font-medium text-warning">
            AdSieve rate limit. {resumesText(patternHold.holdUntil)}
          </p>
          <RetryHoldButton />
          <button
            type="button"
            onClick={() => setDismissedHold(patternHold.holdSince ?? patternHold.holdUntil ?? '')}
            className={`${btnBase} ${btnSecondary} shrink-0 text-xs`}
          >
            Dismiss
          </button>
        </div>
      )}

      {/* Collapsed View */}
      {/* Layout reserves the measured status bar height. */}
      {queueActivity && (
      <button
        onClick={() => setIsExpanded(!isExpanded)}
        className={`w-full px-4 py-2 flex items-center gap-2 sm:gap-3 overflow-hidden hover:bg-accent/50 transition-colors ${focusRing}`}
        aria-expanded={isExpanded}
        aria-label={isExpanded ? 'Collapse status bar' : 'Expand status bar'}
      >
        {/* Connection indicator */}
        <span
          className={`w-2 h-2 rounded-full shrink-0 ${
            isConnected ? 'bg-success' : 'bg-warning animate-pulse'
          }`}
          aria-label={isConnected ? 'Connected' : 'Reconnecting'}
        />

        {/* Current job info */}
        {currentJob ? (
          <>
            <div className="flex-1 min-w-0 flex items-center gap-2">
              <span className="text-xs font-medium text-primary truncate">
                {stageLabel}
              </span>
              <span className="hidden sm:inline text-xs text-muted-foreground truncate">
                {currentJob.title}
              </span>
            </div>

            {/* Overall bar with the stage line under it; the stage slot is always reserved so the strip never changes height */}
            <div className="w-12 sm:w-24 shrink-0 flex flex-col gap-0.5">
              <div className="h-1.5 bg-muted rounded-full overflow-hidden">
                <div
                  className="h-full bg-primary transition-[width] duration-300"
                  style={{ width: `${currentJob.progress}%` }}
                />
              </div>
              <div className="h-1">
                <StageBar stageLabel={stageLabel} detail={currentJob.stageDetail} hidden />
              </div>
            </div>

            {/* Elapsed time */}
            <span className="text-xs text-muted-foreground shrink-0 w-14 text-right tabular-nums">
              {formatElapsed(jobElapsed(currentJob, now, receivedAt))}
            </span>
          </>
        ) : (
          <span className="text-xs text-muted-foreground min-w-0 truncate">
            {summary ?? 'Processing queue active'}
          </span>
        )}

        {/* Hold badge: amber so a stalled queue reads differently from a busy one */}
        {summary && currentJob && (
          <span className={`${badgeBase} ${tint.warning} min-w-0 truncate`}>
            {compactSummary === summary ? summary : (
              <>
                <span className="sm:hidden">{compactSummary}</span>
                <span className="hidden sm:inline">{summary}</span>
              </>
            )}
          </span>
        )}

        {/* Other running jobs */}
        {extra > 0 && (
          <CountChip count={extra} noun="running" className={tint.primary} />
        )}

        {/* Queue badge */}
        {queued > 0 && (
          <CountChip
            count={queued}
            noun="queued"
            className={EPISODE_STATUS_COLORS.queued}
          />
        )}

        {/* Expand/collapse icon */}
        <ChevronCaret expanded={isExpanded} className="w-4 h-4 shrink-0" />
      </button>
      )}

      {/* Expanded View */}
      {queueActivity && isExpanded && (
        // 26rem fits four running jobs plus the hold, queued and refresh blocks; the 70vh cap keeps a phone screen uncovered.
        <div className="px-4 pb-3 border-t border-border/50 bg-accent/20 max-h-[min(70vh,26rem)] overflow-y-auto">
          {/* Running jobs, oldest first */}
          {jobs.map((j) => (
            <ProcessingJobProgress
              key={`${j.slug}-${j.episodeId}`}
              job={j}
              elapsed={jobElapsed(j, now, receivedAt)}
              testId="status-job"
              compact
              className="py-2 border-b border-border/30"
            />
          ))}

          {/* Targets running on their failover account */}
          {failoverActive.length > 0 && (
            <div className="py-2 border-b border-border/30">
              <p className="text-xs font-medium text-warning mb-1">Failover</p>
              <ul className="space-y-1">
                {failoverActive.map((name) => {
                  const target = status?.failover?.targets[name];
                  return (
                    <li key={name} className="text-xs text-foreground">
                      {failoverTargetLabel(name)} on its failover account
                      {target?.since ? ` since ${formatClock(target.since)}` : ''}
                      {target?.source ? `, via ${failoverSourceLabel(target.source)}` : ''}.
                    </li>
                  );
                })}
              </ul>
            </div>
          )}

          {/* Queue holds: why work is not moving, and when it resumes */}
          {holdText && (
            <div className="py-2 border-b border-border/30">
              <p className="text-xs font-medium text-warning mb-1">{holdText}</p>
              <ul className="space-y-1">
                {schedule && (
                  <li className="text-xs text-foreground">
                    {scheduleText(schedule)} Queued episodes wait in place.
                  </li>
                )}
                {hold?.queuePaused && (
                  <li className="text-xs text-foreground">
                    {rateLimitText(hold)} Queued episodes wait in place.
                  </li>
                )}
                {hold?.offlineServices.flatMap((svc) => {
                  const lines = sponsorBlockLines(svc);
                  return (lines.length > 0 ? lines : [serviceLine(svc)]).map((line, i) => (
                    <li key={`${svc.service}-${i}`} className="text-xs text-foreground break-words">
                      {line}
                    </li>
                  ));
                })}
              </ul>
            </div>
          )}

          {/* Queued episodes */}
          {(status?.queuedEpisodes?.length ?? 0) > 0 && (
            <div className="py-2">
              <p className="text-xs font-medium text-muted-foreground mb-1">
                Queued ({status?.queuedEpisodes.length})
              </p>
              <ul className="space-y-1">
                {status?.queuedEpisodes.slice(0, 3).map((ep) => (
                  <li
                    key={`${ep.slug}-${ep.episodeId}`}
                    className="text-xs text-foreground truncate"
                  >
                    <span className="text-muted-foreground">{ep.podcastName}:</span>{' '}
                    {ep.title}
                  </li>
                ))}
                {(status?.queuedEpisodes.length ?? 0) > 3 && (
                  <li className="text-xs text-muted-foreground">
                    +{(status?.queuedEpisodes.length ?? 0) - 3} more
                  </li>
                )}
              </ul>
            </div>
          )}

          {/* Feed refreshes */}
          {(status?.feedRefreshes?.length ?? 0) > 0 && (
            <div className="py-2 border-t border-border/30">
              <p className="text-xs font-medium text-muted-foreground mb-1">
                Feed refreshes
              </p>
              <ul className="space-y-1">
                {status?.feedRefreshes.map((refresh) => (
                  <li
                    key={refresh.slug}
                    className="text-xs text-foreground flex items-center gap-1"
                  >
                    <span className="w-2 h-2 rounded-full bg-c-blue animate-pulse" />
                    <span className="truncate">{refresh.podcastName}</span>
                    {refresh.newEpisodes > 0 && (
                      <span className="text-success font-medium">
                        +{refresh.newEpisodes} new
                      </span>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}

          <div className="pt-2 mt-1 border-t border-border/30">
            <Link to="/queue" className={`text-xs text-primary hover:underline ${focusRing}`}>
              View queue
            </Link>
          </div>
        </div>
      )}
    </div>
  );
}

export default GlobalStatusBar;
