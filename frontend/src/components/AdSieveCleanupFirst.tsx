import { Fragment, useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  approveCleanupSuggestion, getPatternCleanupStatus, getPatternCleanupSuggestions, patternCleanupQueryKey,
  PATTERN_CLEANUP_SELECTION_LIMIT, rejectCleanupSuggestion, runPatternCleanup,
  type PatternCleanupSelection, type PatternCleanupSuggestion,
} from '../api/patternCleanup';
import { ADSIEVE_POLL_MS } from '../api/community';
import { ApiError, getErrorMessage } from '../api/client';
import { SuggestionCard } from './SuggestionCard';
import { DemoDisabled } from './DemoDisabled';
import { useLlmEnabled } from '../hooks/useLlmEnabled';
import { ActionRow, ACTION_FILL } from './ActionRow';
import { ResponsiveLabel } from './ResponsiveLabel';
import { btnBase, btnOutline, btnPrimary } from './buttonStyles';
import { plural } from '../utils/format';

const SUGGESTION_LIMIT = 200;
// A run that has not finished by then, or a status check that keeps failing, frees the review step.
const RUN_LIMIT_MS = 10 * 60 * 1000;
const POLL_FAILURE_LIMIT = 3;
const TIMEOUT_TEXT = 'Cleanup did not finish. You can send without it or try again.';
const POLL_FAILED_TEXT = 'Could not check the cleanup run. You can send without it or try again.';
const STOPPED_REASON: Record<NonNullable<PatternCleanupSelection['reason']>, string> = {
  run_failed: 'A batch failed.',
  lock_timeout: 'Another cleanup run was in the way.',
  llm_disabled: 'The LLM provider was set to None.',
  interrupted: 'The server restarted.',
  error: 'An unexpected error stopped it.',
};
const BUSY_TEXT = 'A cleanup run is still in progress. Wait for it to finish or send without it.';
const STATUS_KEY = [...patternCleanupQueryKey, 'selection-status'] as const;
const ATTACH_KEY = [...patternCleanupQueryKey, 'selection-attach'] as const;
const SUGGESTIONS_KEY = [...patternCleanupQueryKey, 'selection-suggestions'] as const;

interface Props {
  ids: number[];
  // Called once the operator is done with the suggestions, so the readiness check runs on the new text.
  // Resolving false means the check failed, so the button stays for another try.
  onDone: () => Promise<boolean> | void;
  onPendingChange: (pending: boolean) => void;
  disabled: boolean;
  // The primary action that goes with this step, shown in one row with the cleanup button.
  trailing?: ReactNode;
}

// Optional pass before submitting: the cleanup model reviews exactly these patterns and the operator decides each suggestion.
export function AdSieveCleanupFirst({ ids, onDone, onPendingChange, disabled, trailing }: Props) {
  const llmEnabled = useLlmEnabled();
  const queryClient = useQueryClient();
  // When the current run was started; null before one is.
  const [startedAt, setStartedAt] = useState<number | null>(null);
  const started = startedAt !== null;
  // The first run of this selection; the status route only reports the latest selection, which may be an older one.
  const [runId, setRunId] = useState<number | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);
  const failures = useRef(0);
  const pendingChange = useRef(onPendingChange);
  useEffect(() => { pendingChange.current = onPendingChange; });
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);

  // Back to the start button with a reason; the lock on the review step is released.
  const giveUp = useCallback((text: string) => {
    if (!mounted.current) return;
    setStartedAt(null);
    setNotice(text);
    pendingChange.current(false);
  }, []);

  useEffect(() => () => pendingChange.current(false), []);

  const start = useMutation({
    mutationFn: () => runPatternCleanup(false, ids),
    onMutate: () => onPendingChange(true),
    onSuccess: (res) => {
      setRunId(res.runId);
      // A status or suggestion list from an earlier run must not read as this run's result.
      queryClient.removeQueries({ queryKey: STATUS_KEY });
      queryClient.removeQueries({ queryKey: SUGGESTIONS_KEY });
      failures.current = 0;
      setStartedAt(Date.now());
      setNotice(null);
    },
    onError: (err) => {
      onPendingChange(false);
      // The status route cannot say which patterns the running pass covers, so do not attach to it.
      setNotice(err instanceof ApiError && err.status === 409 ? BUSY_TEXT : getErrorMessage(err, 'Could not start the cleanup review.'));
    },
  });

  // A reload during a selection of more than 50 picks its progress up again.
  const [probeHandled, setProbeHandled] = useState(false);
  const [attached, setAttached] = useState(false);
  const { data: probe } = useQuery({
    queryKey: ATTACH_KEY,
    queryFn: getPatternCleanupStatus,
    enabled: llmEnabled && !started && !probeHandled,
    retry: false,
    staleTime: Infinity,
    gcTime: 0,
  });
  if (probe && !probeHandled) {
    setProbeHandled(true);
    const running = probe.selection?.state === 'running' ? probe.selection : null;
    if (running) {
      setAttached(true);
      setRunId(running.runIds[0] ?? null);
      setStartedAt(Date.parse(running.startedAt) || 0);
    }
  }
  useEffect(() => { if (attached) pendingChange.current(true); }, [attached]);

  const { data: status, dataUpdatedAt } = useQuery({
    queryKey: STATUS_KEY,
    queryFn: async () => {
      try {
        const res = await getPatternCleanupStatus();
        failures.current = 0;
        return res;
      } catch (err) {
        failures.current += 1;
        if (failures.current >= POLL_FAILURE_LIMIT) giveUp(POLL_FAILED_TEXT);
        throw err;
      }
    },
    enabled: started,
    // The poll interval is the retry, so one failed poll counts once.
    retry: false,
    refetchInterval: (query) => {
      const data = query.state.data;
      return data?.inProgress === false || (data?.selection && data.selection.state !== 'running') ? false : ADSIEVE_POLL_MS;
    },
  });
  const sel = status?.selection && runId !== null && status.selection.runIds.includes(runId) ? status.selection : null;
  const finished = started && dataUpdatedAt >= startedAt && (status?.inProgress === false || (!!sel && sel.state !== 'running'));
  // A stopped selection keeps the suggestions of its completed batches; a single failed run has none to show.
  const failed = finished && !sel && status?.lastSummary?.status === 'failed';
  const stopped = finished && sel?.state === 'stopped' ? sel : null;
  const progress = sel?.state === 'running' && sel.currentBatch !== null ? sel : null;

  // The limit restarts whenever a batch finishes, so a long selection is not cut off while it makes progress.
  const patternsDone = sel?.patternsDone;
  useEffect(() => {
    if (!started || finished) return;
    const timer = setTimeout(() => giveUp(TIMEOUT_TEXT), RUN_LIMIT_MS);
    return () => clearTimeout(timer);
  }, [started, finished, giveUp, patternsDone]);

  const { data: mine = [], isFetching, error: suggestionsError } = useQuery({
    queryKey: [...SUGGESTIONS_KEY, ids.join(',')],
    queryFn: async () => {
      const selected = new Set(ids);
      const matches: PatternCleanupSuggestion[] = [];
      let beforeId: number | undefined;
      while (true) {
        const page = await getPatternCleanupSuggestions({ status: 'pending', limit: SUGGESTION_LIMIT, beforeId });
        matches.push(...page.filter((s) => selected.has(s.patternId)));
        if (page.length < SUGGESTION_LIMIT) return matches;
        beforeId = page[page.length - 1].id;
      }
    },
    enabled: finished && !failed,
  });

  const decide = useMutation({
    mutationFn: ({ id, action }: { id: number; action: 'approve' | 'reject' }) =>
      (action === 'approve' ? approveCleanupSuggestion : rejectCleanupSuggestion)(id),
    onSuccess: () => {
      setNotice(null);
      queryClient.invalidateQueries({ queryKey: patternCleanupQueryKey });
      queryClient.invalidateQueries({ queryKey: ['patterns'] });
    },
    onError: (err) => {
      setNotice(getErrorMessage(err, 'Could not apply the suggestion.'));
      queryClient.invalidateQueries({ queryKey: patternCleanupQueryKey });
    },
  });

  // Without a trailing action there is no row to share, so the children render bare.
  const Row = trailing ? ActionRow : Fragment;
  if (!llmEnabled) return trailing ? <ActionRow>{trailing}</ActionRow> : null;
  if (!started) {
    return (
      <div className="space-y-1">
        <Row>
          <DemoDisabled>
            <button type="button" className={`${btnBase} ${btnOutline} ${trailing ? ACTION_FILL : ''}`}
              aria-label={trailing && !start.isPending ? 'Review with cleanup first' : undefined}
              disabled={disabled || ids.length === 0 || ids.length > PATTERN_CLEANUP_SELECTION_LIMIT || start.isPending}
              onClick={() => start.mutate()}>
              {start.isPending ? 'Starting...' : trailing ? (
                <ResponsiveLabel full="Review with cleanup first" short="Cleanup first" at="review" />
              ) : 'Review with cleanup first'}
            </button>
          </DemoDisabled>
          {trailing}
        </Row>
        <p className="text-xs text-muted-foreground">
          Your cleanup model reads these patterns and suggests trims. You approve each one before anything is sent.
        </p>
        {ids.length > PATTERN_CLEANUP_SELECTION_LIMIT && (
          <p className="text-xs text-muted-foreground">Cleanup reviews up to {PATTERN_CLEANUP_SELECTION_LIMIT} patterns. Go back and select fewer.</p>
        )}
        {notice && <p className="text-xs text-destructive" role="alert">{notice}</p>}
      </div>
    );
  }
  return (
    <div className="space-y-2" aria-live="polite">
      {!finished && (
        <p className="text-sm text-muted-foreground" role="status">
          {progress
            ? `Batch ${progress.currentBatch} of ${progress.totalBatches}, ${progress.patternsDone} of ${progress.totalPatterns} patterns`
            : 'Reviewing with your cleanup model'}
        </p>
      )}
      {stopped && (
        <p className="text-sm text-warning" role="alert">
          Cleanup stopped. {stopped.reason === 'run_failed' && stopped.error ? stopped.error : STOPPED_REASON[stopped.reason ?? 'error']}
          {' '}What was cleaned before is kept.
        </p>
      )}
      {failed && <p className="text-sm text-destructive" role="alert">{status?.lastSummary?.error ?? 'The cleanup review failed.'}</p>}
      {finished && isFetching && <p className="text-sm text-muted-foreground" role="status">Loading suggestions...</p>}
      {suggestionsError && <p className="text-sm text-destructive" role="alert">Could not load cleanup suggestions.</p>}
      {finished && !failed && !stopped && !isFetching && !suggestionsError && mine.length === 0 && (
        <p className="text-sm text-muted-foreground" role="status">No changes suggested for these patterns.</p>
      )}
      {mine.length > 0 && (
        <>
          <p className="text-sm">{plural(mine.length, 'suggestion')} to decide.</p>
          <div role="list" className="space-y-2 max-h-64 overflow-y-auto">
            {mine.map((s) => (
              <SuggestionCard key={s.id} s={s} selected={false} busy={decide.isPending || checking}
                onAction={(action) => { if (action !== 'undo') decide.mutate({ id: s.id, action }); }} />
            ))}
          </div>
        </>
      )}
      {notice && <p className="text-xs text-destructive" role="alert">{notice}</p>}
      <Row>
        {finished && (
          <button type="button" className={`${btnBase} ${btnPrimary} ${trailing ? ACTION_FILL : ''}`}
            aria-label={trailing ? 'Check again with the new text' : undefined} disabled={decide.isPending || checking || isFetching}
            onClick={async () => {
              setChecking(true);
              try {
                if ((await onDone()) !== false) { setStartedAt(null); onPendingChange(false); }
              } finally { setChecking(false); }
            }}>
            {trailing ? (
              <ResponsiveLabel full="Check again with the new text" short="Check again" at="review" />
            ) : 'Check again with the new text'}
          </button>
        )}
        {trailing}
      </Row>
    </div>
  );
}
