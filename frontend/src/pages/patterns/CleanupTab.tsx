import { useState, type ReactNode } from 'react';
import { Link } from 'react-router';
import { useInfiniteQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { ArrowRight } from 'lucide-react';
import {
  approveCleanupSuggestion, bulkCleanupSuggestions, getPatternCleanupSuggestions,
  patternCleanupQueryKey, rejectCleanupSuggestion, undoCleanupSuggestion,
  type CleanupKind, type CleanupStatus, type SponsorCleanupKind, type FlagPayload, type PatternCleanupSuggestion,
  type RenamePayload, type RetirePayload, type SplitPayload, type TrimPayload,
  type CategoryPayload,
  type UnnamedSponsorPayload,
} from '../../api/patternCleanup';
import { ApiError, getErrorMessage } from '../../api/client';
import { describePatternAudioOutcome } from '../../api/patterns';
import Checkbox from '../../components/Checkbox';
import { ActiveBadge } from '../../components/ActiveBadge';
import { ScopeBadge } from '../../components/ScopeBadge';
import { SkeletonRows } from '../../components/Skeleton';
import { formatDate, formatPercent } from '../../utils/format';
import { SEGMENT_CATEGORY_LABELS, type SegmentCategory } from '../../utils/segmentCategory';
import { TrimDiff } from './TrimDiff';
import { SponsorRename } from './SponsorRename';
import {
  actionBtn, isSponsorKind, SPONSOR_KIND_OPTIONS, SponsorSuggestionList, useSponsorSuggestions,
} from './SponsorSuggestions';
import { btnBase, btnPrimary, btnOutline } from '../../components/buttonStyles';
import { focusRing, selectBase, filterLabel, filterControl } from '../../components/fieldStyles';
import { badgeBase, tint } from '../../components/badgeStyles';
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

const KIND_BADGE: Record<CleanupKind, [string, string]> = {
  trim: ['Trim', tint.teal],
  split: ['Split', tint.purple],
  rename: ['Rename', tint.blue],
  retire: ['Retire', tint.neutral],
  flag: ['Flag', tint.warning],
  category: ['Category', tint.blue],
  unnamed_sponsor: ['Unnamed sponsor', tint.primary],
};

const STATUS_OPTIONS: Array<[CleanupStatus, string]> = [
  ['pending', 'Pending'],
  ['approved', 'Approved'],
  ['rejected', 'Rejected'],
  ['undone', 'Undone'],
];

const STATUS_BADGE: Record<Exclude<CleanupStatus, 'pending'>, [string, string]> = {
  approved: ['Approved', tint.success],
  rejected: ['Rejected', tint.secondary],
  undone: ['Undone', tint.neutral],
};

const PAGE_SIZE = 200;

function isStaleSuggestion(err: unknown): boolean {
  return err instanceof ApiError && err.status === 409 && err.message === 'stale_suggestion';
}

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

function plural(n: number, word: string) {
  return `${n} ${word}${n === 1 ? '' : 's'}`;
}

function CategoryChange({ from, to }: { from?: SegmentCategory | null; to: SegmentCategory }) {
  return (
    <p className="text-sm">
      <span className="text-muted-foreground">Category: </span>
      <span className="text-muted-foreground">{from ? SEGMENT_CATEGORY_LABELS[from] : 'Uncategorized'}</span>
      <ArrowRight className="mx-1 inline h-4 w-4 text-muted-foreground" aria-hidden="true" />
      <span className="font-medium text-foreground">{SEGMENT_CATEGORY_LABELS[to]}</span>
    </p>
  );
}

// One renderer per kind, keyed like KIND_BADGE.
const PROPOSED_CHANGE: Record<CleanupKind, (s: PatternCleanupSuggestion, original: string) => ReactNode> = {
  trim: (s, original) => {
    const payload = s.payload as TrimPayload;
    return (
      <div className="space-y-2">
        {payload.sponsor && (
          <SponsorRename
            from={s.before?.sponsor ?? s.pattern?.sponsor ?? '(Unknown)'}
            to={payload.sponsor}
            combined
          />
        )}
        {payload.category && <CategoryChange from={s.before?.category} to={payload.category} />}
        <TrimDiff original={original} kept={payload.text} />
      </div>
    );
  },
  split: (s, original) => {
    const { pieces } = s.payload as SplitPayload;
    return (
      <div className="grid gap-2 sm:grid-cols-2">
        {pieces.map((piece, i) => (
          <div key={i} data-testid="split-piece" className="rounded bg-muted/40 p-3 min-w-0">
            <span className={`${badgeBase} ${tint.secondary}`}>{piece.sponsor}</span>
            {piece.category && (
              <CategoryChange from={s.before?.category} to={piece.category} />
            )}
            <p className="mt-2 text-sm leading-relaxed whitespace-pre-wrap break-words">{piece.text}</p>
            <details className="mt-2 border-t border-border pt-2">
              <summary className="flex max-sm:min-h-11 cursor-pointer items-center text-sm text-muted-foreground">
                Locate piece in original text
              </summary>
              <TrimDiff original={original} kept={piece.text} />
            </details>
          </div>
        ))}
      </div>
    );
  },
  rename: (s) => {
    const from = s.before?.sponsor ?? s.pattern?.sponsor ?? '(Unknown)';
    const payload = s.payload as RenamePayload;
    return (
      <div className="space-y-2">
        <SponsorRename from={from} to={payload.sponsor} />
        {payload.category && <CategoryChange from={s.before?.category} to={payload.category} />}
      </div>
    );
  },
  retire: (s) => {
    const p = s.payload as RetirePayload;
    return (
      <p className="text-sm text-foreground">
        No matches in {p.unusedDays} days.{' '}
        <span className="text-muted-foreground">
          Last matched {formatDate(p.lastMatchedAt ?? null)}, created{' '}
          {formatDate(s.pattern?.createdAt ?? null)}, {plural(p.confirmationCount, 'confirmation')}.
        </span>
      </p>
    );
  },
  flag: (s, original) => {
    const p = s.payload as FlagPayload;
    return (
      <div className="space-y-2 text-sm">
        <p className="text-foreground">
          {plural(p.falsePositiveCount, 'false positive')} against {plural(p.confirmationCount, 'confirmation')}.
        </p>
        {p.contaminated && p.contaminationReason && (
          <p className="text-warning">{p.contaminationReason}</p>
        )}
        <p className="text-foreground">
          <span className="text-muted-foreground">Recommended: </span>
          {p.recommended === 'trim' ? 'Trim to the ad copy.' : 'Disable the pattern.'}
        </p>
        {p.recommended === 'trim' && p.trimText && (
          <div className="space-y-2">
            {p.sponsor && (
              <SponsorRename
                from={s.before?.sponsor ?? s.pattern?.sponsor ?? '(Unknown)'}
                to={p.sponsor}
                combined
              />
            )}
            {p.category && <CategoryChange from={s.before?.category} to={p.category} />}
            <TrimDiff original={original} kept={p.trimText} />
          </div>
        )}
      </div>
    );
  },
  category: (s) => {
    const payload = s.payload as CategoryPayload;
    return <CategoryChange from={s.before?.category} to={payload.category} />;
  },
  unnamed_sponsor: (s) => {
    const payload = s.payload as UnnamedSponsorPayload;
    return (
      <div className="space-y-1 text-sm">
        <p className="text-foreground">The sponsor "{payload.sponsor}" does not appear in this pattern's text.</p>
        <p className="text-muted-foreground">Approving removes the sponsor and keeps the pattern active.</p>
      </div>
    );
  },
};

function SuggestionCard({ s, selected, onSelect, onAction, busy }: {
  s: PatternCleanupSuggestion;
  selected: boolean;
  onSelect: (checked: boolean) => void;
  onAction: (action: 'approve' | 'reject' | 'undo') => void;
  busy: boolean;
}) {
  const [kindLabel, kindCls] = KIND_BADGE[s.kind];
  const pattern = s.pattern;
  const sponsor = pattern?.sponsor ?? s.before?.sponsor ?? null;
  return (
    <div
      data-testid={`cleanup-suggestion-${s.id}`}
      role="listitem"
      className="bg-card rounded-lg border border-border p-4 space-y-3"
    >
      <div className="flex items-start gap-3">
        {s.status === 'pending' && (
          <Checkbox
            checked={selected}
            onChange={onSelect}
            ariaLabel={`Select suggestion ${s.id}`}
            className="mt-0.5 max-sm:min-h-11 max-sm:min-w-11 justify-center"
          />
        )}
        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className={`${badgeBase} ${kindCls}`}>{kindLabel}</span>
            <span className="text-sm font-medium text-foreground min-w-0 break-words">
              {sponsor || '(Unknown)'}
            </span>
            {pattern && (
              <ScopeBadge
                pattern={{
                  scope: pattern.scope,
                  network_id: pattern.networkId,
                  podcast_name: pattern.podcastTitle,
                }}
                truncate
              />
            )}
            {pattern && !pattern.isActive && <ActiveBadge active={false} />}
            {s.status !== 'pending' && (
              <span className={`${badgeBase} ${STATUS_BADGE[s.status][1]}`}>
                {STATUS_BADGE[s.status][0]}
                {s.reviewedAt ? ` ${formatDate(s.reviewedAt)}` : ''}
              </span>
            )}
          </div>
          <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground">
            <span className="font-mono">#{s.patternId}</span>
            {s.confidence != null && (
              <span className="tabular-nums">{formatPercent(s.confidence)} confidence</span>
            )}
            <span>Suggested {formatDate(s.createdAt)}</span>
          </div>
        </div>
      </div>

      {PROPOSED_CHANGE[s.kind](s, s.before?.textTemplate ?? '')}

      {s.before?.textTemplate && (
        <details className="rounded bg-muted/40 px-3 py-2">
          <summary className="flex max-sm:min-h-11 cursor-pointer items-center text-sm font-medium text-foreground">
            Original pattern text
          </summary>
          <p className="max-h-60 overflow-y-auto whitespace-pre-wrap break-words text-sm leading-relaxed text-muted-foreground">
            {s.before.textTemplate}
          </p>
        </details>
      )}
      {s.before?.sourceContext && (
        <details className="rounded bg-muted/40 px-3 py-2">
          <summary className="flex max-sm:min-h-11 cursor-pointer items-center text-sm font-medium text-foreground">
            Source context
          </summary>
          <p className="max-h-60 overflow-y-auto whitespace-pre-wrap break-words text-sm leading-relaxed text-muted-foreground">
            {s.before.sourceContext}
          </p>
        </details>
      )}

      {s.reasons.length > 0 && (
        <ul className="list-disc pl-5 text-xs text-muted-foreground space-y-0.5">
          {s.reasons.map((r, i) => <li key={i}>{r}</li>)}
        </ul>
      )}

      <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
        {pattern && (
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
            <span className="text-success">Confirmed: {pattern.confirmationCount}</span>
            <span className={pattern.falsePositiveCount > 0 ? 'text-destructive' : ''}>
              False positives: {pattern.falsePositiveCount}
            </span>
            <span>Last matched {formatDate(pattern.lastMatchedAt)}</span>
          </div>
        )}
        <div className="flex gap-2 sm:ml-auto">
          {s.status === 'pending' && (
            <>
              <DemoDisabled>
                <button type="button" disabled={busy} onClick={() => onAction('approve')}
                  className={`${actionBtn} ${btnPrimary}`}>
                  Approve
                </button>
              </DemoDisabled>
              <DemoDisabled>
                <button type="button" disabled={busy} onClick={() => onAction('reject')}
                  className={`${actionBtn} ${btnOutline}`}>
                  Reject
                </button>
              </DemoDisabled>
            </>
          )}
          {s.status === 'approved' && (
            <DemoDisabled>
              <button type="button" disabled={busy} onClick={() => onAction('undo')}
                className={`${actionBtn} ${btnOutline}`}>
                Undo
              </button>
            </DemoDisabled>
          )}
        </div>
      </div>
    </div>
  );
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
      status, kind: kind === 'all' || isSponsorKind(kind) ? undefined : kind, limit: PAGE_SIZE,
      ...(pageParam != null ? { beforeId: pageParam } : {}),
    }),
    initialPageParam: null as number | null,
    getNextPageParam: (lastPage) =>
      lastPage.length === PAGE_SIZE ? lastPage[lastPage.length - 1].id : undefined,
  });

  const sponsors = useSponsorSuggestions({
    status, kind: isSponsorKind(kind) ? kind : undefined, enabled: kind === 'all' || sponsorKind, onMessage: setMessage,
  });

  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: patternCleanupQueryKey });
    queryClient.invalidateQueries({ queryKey: ['patterns'] });
  };

  const single = useMutation({
    mutationFn: ({ id, action }: { id: number; action: keyof typeof ACTIONS }) => ACTIONS[action](id),
    onMutate: () => { setMessage(null); setAudioNotice(null); },
    onSuccess: (result) => {
      setAudioNotice(describePatternAudioOutcome(result));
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
        <div role="status" className="mb-3 rounded-md border border-warning/40 bg-warning/10 p-3 text-sm text-warning">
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
                {'Settings > Experiments'}
              </Link>
              .
            </>
          ) : 'No suggestions match these filters.'}
        </div>
      )}
      {sponsors.items.length > 0 && (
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
