import { useState } from 'react';
import { Link } from 'react-router';
import { useInfiniteQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import {
  approveCleanupSuggestion, bulkCleanupSuggestions, describeCleanupAudio, getPatternCleanupSuggestions,
  patternCleanupQueryKey, rejectCleanupSuggestion, undoCleanupSuggestion,
  type CleanupKind, type CleanupStatus, type SponsorCleanupKind,
} from '../../api/patternCleanup';
import { ApiError, getErrorMessage } from '../../api/client';
import { describePatternAudioOutcome } from '../../api/patterns';
import Checkbox from '../../components/Checkbox';
import { SkeletonRows } from '../../components/Skeleton';
import { SuggestionCard } from '../../components/SuggestionCard';
import { plural } from '../../utils/format';
import { PAGE_SIZE, isStaleSuggestion } from './cleanupShared';
import {
  isSponsorKind, SPONSOR_KIND_OPTIONS, SponsorSuggestionList, useSponsorSuggestions,
} from './SponsorSuggestions';
import { suggestionActionBtn as actionBtn } from '../../components/rowActionStyles';
import { btnBase, btnPrimary, btnOutline } from '../../components/buttonStyles';
import { focusRing, selectBase, filterLabel, filterControl } from '../../components/fieldStyles';
import { DemoDisabled } from '../../components/DemoDisabled';
import { useLlmEnabled } from '../../hooks/useLlmEnabled';
import { LLM_DISABLED_REASON } from '../settings/LlmGate';

type KindFilter = CleanupKind | SponsorCleanupKind | 'all';

const KIND_OPTIONS: Array<{ value: KindFilter; label: string }> = [
  { value: 'all', label: 'All' },
  { value: 'trim', label: 'Trim' },
  { value: 'split', label: 'Split' },
  { value: 'rename', label: 'Rename' },
  { value: 'retire', label: 'Retire' },
  { value: 'flag', label: 'Flag' },
  { value: 'category', label: 'Category' },
  { value: 'unnamed_sponsor', label: 'Unnamed sponsor' },
  ...SPONSOR_KIND_OPTIONS,
];

const STATUS_OPTIONS: Array<[CleanupStatus, string]> = [
  ['pending', 'Pending'],
  ['approved', 'Approved'],
  ['rejected', 'Rejected'],
  ['undone', 'Undone'],
];

function actionError(err: unknown, action?: 'approve' | 'reject' | 'undo'): string {
  if (err instanceof ApiError && err.status === 409) {
    if (isStaleSuggestion(err)) {
      return 'This suggestion is out of date because the pattern changed, so it was removed. Run cleanup again for a fresh one.';
    }
    return action === 'undo'
      ? 'Undo is unavailable because the pattern changed, a later approval remains, or the saved state is incomplete.'
      : 'This suggestion cannot be applied: the pattern changed or the suggestion was already handled.';
  }
  return getErrorMessage(err, 'Could not complete the action.');
}

const ACTIONS = {
  approve: approveCleanupSuggestion,
  reject: rejectCleanupSuggestion,
  undo: undoCleanupSuggestion,
};

export default function CleanupTab() {
  const llmEnabled = useLlmEnabled();
  const [kind, setKind] = useState<KindFilter>('all');
  const [status, setStatus] = useState<CleanupStatus>('pending');
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [message, setMessage] = useState<string | null>(null);
  const [audioNotice, setAudioNotice] = useState<string | null>(null);
  const queryClient = useQueryClient();

  // Keyset on suggestion id: a decision removing a row from an earlier page cannot shift
  // later pages' boundaries the way an offset would, so "Load older" never skips or repeats rows.
  const sponsorKind = isSponsorKind(kind);
  const { data, isLoading, error, fetchNextPage, hasNextPage, isFetchingNextPage } = useInfiniteQuery({
    queryKey: [...patternCleanupQueryKey, 'suggestions', status, kind],
    enabled: !sponsorKind,
    queryFn: ({ pageParam }) => getPatternCleanupSuggestions({
      status, kind: kind === 'all' || sponsorKind ? undefined : kind, limit: PAGE_SIZE,
      ...(pageParam != null ? { beforeId: pageParam } : {}),
    }),
    initialPageParam: null as number | null,
    getNextPageParam: (lastPage) =>
      lastPage.length === PAGE_SIZE ? lastPage[lastPage.length - 1].id : undefined,
  });

  const sponsors = useSponsorSuggestions({
    status, kind: sponsorKind ? kind : undefined, enabled: kind === 'all' || sponsorKind, onMessage: setMessage,
  });

  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: patternCleanupQueryKey });
    queryClient.invalidateQueries({ queryKey: ['patterns'] });
  };

  const single = useMutation({
    mutationFn: ({ id, action }: { id: number; action: keyof typeof ACTIONS }) => ACTIONS[action](id),
    onMutate: () => { setMessage(null); setAudioNotice(null); },
    onSuccess: (result) => {
      setAudioNotice(describeCleanupAudio(result));
      refresh();
    },
    onError: (err, { action }) => {
      setMessage(actionError(err, action));
      if (isStaleSuggestion(err)) refresh();
    },
  });

  const bulk = useMutation({
    mutationFn: ({ ids, action }: { ids: number[]; action: 'approve' | 'reject' }) =>
      bulkCleanupSuggestions(ids, action),
    onMutate: () => { setMessage(null); setAudioNotice(null); },
    onSuccess: (results, { ids, action }) => {
      const notices = results.map((r) => describePatternAudioOutcome('error' in r ? {} : r)).filter((n): n is string => n !== null);
      if (notices.length > 0) {
        setAudioNotice(notices.length > 1 ? `${notices[0]} (${plural(notices.length, 'suggestion')})` : notices[0]);
      }
      const failed = results.filter((r) => 'error' in r).length;
      if (failed > 0) {
        setMessage(`${failed} of ${plural(ids.length, 'suggestion')} could not be ${
          action === 'approve' ? 'applied' : 'rejected'}: the pattern changed or the suggestion was already handled.`);
      }
      setSelected(new Set());
      refresh();
    },
    onError: (err) => setMessage(actionError(err)),
  });

  const changeFilter = (next: { kind?: KindFilter; status?: CleanupStatus }) => {
    if (next.kind) setKind(next.kind);
    if (next.status) setStatus(next.status);
    setSelected(new Set());
    setMessage(null);
    setAudioNotice(null);
  };

  // Defensive: a refetch of stale page cursors could still overlap; de-duplicate by id.
  const items = Array.from(new Map((data?.pages.flat() ?? []).map((s) => [s.id, s])).values());
  const pendingIds = items.filter((s) => s.status === 'pending').map((s) => s.id);
  const chosen = pendingIds.filter((id) => selected.has(id));
  const allChosen = pendingIds.length > 0 && chosen.length === pendingIds.length;
  const busy = single.isPending || bulk.isPending || sponsors.busy;
  const loading = isLoading || sponsors.isLoading;
  const failed = error || sponsors.error;
  const none = items.length === 0 && sponsors.items.length === 0;

  const toggle = (id: number, checked: boolean) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (checked) next.add(id); else next.delete(id);
      return next;
    });
  };

  return (
    <div>
      <div className="bg-card rounded-lg border border-border p-4 mb-6 grid grid-cols-1 min-[375px]:grid-cols-2 lg:grid-cols-4 gap-4 items-end">
        <div className="min-w-0">
          <label htmlFor="cleanup-kind" className={filterLabel}>Kind</label>
          <select
            id="cleanup-kind"
            value={kind}
            onChange={(e) => changeFilter({ kind: e.target.value as KindFilter })}
            className={`${filterControl} ${selectBase}`}
          >
            {KIND_OPTIONS.map(({ value, label }) => <option key={value} value={value}>{label}</option>)}
          </select>
        </div>
        <div className="min-w-0">
          <label htmlFor="cleanup-status" className={filterLabel}>Status</label>
          <select
            id="cleanup-status"
            value={status}
            onChange={(e) => changeFilter({ status: e.target.value as CleanupStatus })}
            className={`${filterControl} ${selectBase}`}
          >
            {STATUS_OPTIONS.map(([value, label]) => (
              <option key={value} value={value}>{label}</option>
            ))}
          </select>
        </div>
      </div>

      {message && <div role="alert" className="text-destructive text-sm mb-3">{message}</div>}
      {audioNotice && (
        <div role="status" className="mb-3 rounded-md border border-warning/40 bg-warning/10 p-3 text-sm text-warning-on-tint">
          {audioNotice}
        </div>
      )}
      {loading && <SkeletonRows count={4} />}
      {failed && <div className="text-destructive text-sm">Could not load suggestions.</div>}
      {!loading && !failed && none && (
        <div className="bg-card rounded-lg border border-border p-8 text-center text-sm text-muted-foreground">
          {status === 'pending' && kind === 'all' && !llmEnabled ? (
            <>No suggestions yet. Pattern cleanup is unavailable. {LLM_DISABLED_REASON}</>
          ) : status === 'pending' && kind === 'all' ? (
            <>
              No suggestions yet. Run cleanup from{' '}
              <Link to="/settings#pattern-cleanup-section" className={`text-primary hover:underline ${focusRing}`}>
                {'Settings > Pattern cleanup'}
              </Link>
              .
            </>
          ) : 'No suggestions match these filters.'}
        </div>
      )}
      {sponsors.showSection && (
        <SponsorSuggestionList
          items={sponsors.items}
          busy={busy}
          onAction={(id, action) => sponsors.act.mutate({ id, action })}
        />
      )}
      {sponsors.hasNextPage && (
        <div className="mb-4 flex justify-center">
          <button
            type="button"
            disabled={sponsors.isFetchingNextPage}
            onClick={() => sponsors.fetchNextPage()}
            className={`${btnBase} ${btnOutline}`}
          >
            {sponsors.isFetchingNextPage ? 'Loading...' : 'Load older sponsor suggestions'}
          </button>
        </div>
      )}
      {sponsors.items.length > 0 && items.length > 0 && (
        <h2 className="mb-3 text-sm font-medium text-foreground">Pattern suggestions</h2>
      )}
      {pendingIds.length > 0 && (
        <div className="flex flex-wrap items-center gap-3 mb-3">
          <Checkbox
            checked={allChosen}
            onChange={(checked) => setSelected(checked ? new Set(pendingIds) : new Set())}
            label="Select all"
            labelClassName="text-sm text-muted-foreground"
            className="max-sm:min-h-11"
          />
          <div className="flex gap-2 w-full sm:w-auto sm:ml-auto">
            <DemoDisabled>
              <button
                type="button"
                disabled={busy || chosen.length === 0}
                onClick={() => bulk.mutate({ ids: chosen, action: 'approve' })}
                className={`${actionBtn} ${btnPrimary}`}
              >
                Approve selected ({chosen.length})
              </button>
            </DemoDisabled>
            <DemoDisabled>
              <button
                type="button"
                disabled={busy || chosen.length === 0}
                onClick={() => bulk.mutate({ ids: chosen, action: 'reject' })}
                className={`${actionBtn} ${btnOutline}`}
              >
                Reject selected ({chosen.length})
              </button>
            </DemoDisabled>
          </div>
        </div>
      )}

      {items.length > 0 && (
        <div role="list" aria-label="Cleanup suggestions" className="space-y-3">
          {items.map((s) => (
            <SuggestionCard
              key={s.id}
              s={s}
              selected={selected.has(s.id)}
              onSelect={(checked) => toggle(s.id, checked)}
              onAction={(action) => single.mutate({ id: s.id, action })}
              busy={busy}
            />
          ))}
        </div>
      )}
      {hasNextPage && (
        <div className="mt-4 flex justify-center">
          <button
            type="button"
            disabled={isFetchingNextPage}
            onClick={() => fetchNextPage()}
            className={`${btnBase} ${btnOutline}`}
          >
            {isFetchingNextPage ? 'Loading...' : 'Load older suggestions'}
          </button>
        </div>
      )}
    </div>
  );
}
