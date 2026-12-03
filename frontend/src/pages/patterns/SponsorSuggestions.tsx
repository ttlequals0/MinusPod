import { useEffect, useRef, useState, type ReactNode } from 'react';
import { useInfiniteQuery, useMutation, useQueryClient, type QueryClient } from '@tanstack/react-query';
import {
  approveSponsorCleanupSuggestion, getSponsorCleanupSuggestions, patternCleanupQueryKey,
  rejectSponsorCleanupSuggestion, undoSponsorCleanupSuggestion,
  type CleanupStatus, type SponsorCleanupKind, type SponsorCleanupSuggestion,
} from '../../api/patternCleanup';
import { ApiError, getErrorMessage } from '../../api/client';
import { cardActionBtnMobileOnly as scopedCardActionBtn } from '../../components/rowActionStyles';
import { btnPrimary, btnOutline } from '../../components/buttonStyles';
import { focusRing } from '../../components/fieldStyles';
import { badgeBase, tint } from '../../components/badgeStyles';
import { DemoDisabled } from '../../components/DemoDisabled';
import { formatDate, formatPercent, plural } from '../../utils/format';
import { PAGE_SIZE, STATUS_BADGE, isStaleSuggestion } from './cleanupShared';
import { SponsorRename } from './SponsorRename';

export const SPONSOR_KIND_OPTIONS: Array<{ value: SponsorCleanupKind; label: string }> = [
  { value: 'sponsor_rename', label: 'Rename sponsor' },
  { value: 'sponsor_merge', label: 'Merge sponsors' },
  { value: 'sponsor_not_sponsor', label: 'Not a sponsor' },
];

export function isSponsorKind(kind: string): kind is SponsorCleanupKind {
  return SPONSOR_KIND_OPTIONS.some((o) => o.value === kind);
}

const KIND_BADGE: Record<SponsorCleanupKind, [string, string]> = {
  sponsor_rename: ['Rename sponsor', tint.blue],
  sponsor_merge: ['Merge sponsors', tint.purple],
  sponsor_not_sponsor: ['Not a sponsor', tint.warning],
};

export const actionBtn = `${scopedCardActionBtn} grow basis-0 sm:grow-0 sm:basis-auto disabled:opacity-50 transition-colors ${focusRing}`;

type Action = 'approve' | 'reject' | 'undo';
const SPONSOR_SUGGESTIONS_KEY = [...patternCleanupQueryKey, 'sponsor-suggestions'] as const;
const ACTIONS = {
  approve: approveSponsorCleanupSuggestion,
  reject: rejectSponsorCleanupSuggestion,
  undo: undoSponsorCleanupSuggestion,
};

export const SPONSOR_STALE_MESSAGE =
  'This suggestion is out of date and was removed. Run cleanup again.';

function sponsorActionError(err: unknown, action: Action): string {
  if (isStaleSuggestion(err)) return SPONSOR_STALE_MESSAGE;
  if (err instanceof ApiError && err.status === 409) {
    const reason = (err.body as { details?: unknown } | null)?.details;
    if (action === 'undo' && typeof reason === 'string' && reason) return `Undo is unavailable: ${reason}.`;
    return action === 'undo'
      ? 'Cannot undo: the sponsor or its patterns changed after the approval.'
      : 'This suggestion was already handled.';
  }
  return getErrorMessage(err, 'Could not complete the action.');
}

// The sponsor lists and the status counts; the pattern suggestion pages are untouched by a sponsor action.
function refreshSponsorSuggestions(queryClient: QueryClient) {
  queryClient.invalidateQueries({ queryKey: SPONSOR_SUGGESTIONS_KEY });
  queryClient.invalidateQueries({ queryKey: patternCleanupQueryKey, exact: true });
}

export function useSponsorSuggestions(
  { status, kind, enabled, onMessage }: {
    status: CleanupStatus;
    kind: SponsorCleanupKind | undefined;
    enabled: boolean;
    onMessage: (message: string | null) => void;
  },
) {
  const queryClient = useQueryClient();
  const query = useInfiniteQuery({
    queryKey: [...SPONSOR_SUGGESTIONS_KEY, status, kind ?? 'all'],
    queryFn: ({ pageParam }) => getSponsorCleanupSuggestions({
      status, kind, limit: PAGE_SIZE, ...(pageParam != null ? { beforeId: pageParam } : {}),
    }),
    initialPageParam: null as number | null,
    getNextPageParam: (lastPage) =>
      lastPage.length === PAGE_SIZE ? lastPage[lastPage.length - 1].id : undefined,
    enabled,
  });

  const queryScope = `${status}/${kind ?? 'all'}`;
  const [clearedScope, setClearedScope] = useState<string | null>(null);

  const act = useMutation({
    mutationFn: ({ id, action }: { id: number; action: Action }) => ACTIONS[action](id),
    onMutate: () => onMessage(null),
    onSuccess: () => {
      setClearedScope(queryScope);
      refreshSponsorSuggestions(queryClient);
      queryClient.invalidateQueries({ queryKey: ['patterns'] });
      queryClient.invalidateQueries({ queryKey: ['sponsors'] });
    },
    onError: (err, { action }) => {
      onMessage(sponsorActionError(err, action));
      if (isStaleSuggestion(err)) refreshSponsorSuggestions(queryClient);
    },
  });

  const items = Array.from(new Map((query.data?.pages.flat() ?? []).map((s) => [s.id, s])).values());
  // The section stays after an action empties it so focus has a place to land.
  const showSection = items.length > 0 || clearedScope === queryScope;
  return { ...query, items, act, busy: act.isPending, showSection };
}

function Consequence({ children }: { children: ReactNode }) {
  return <p className="text-sm text-muted-foreground">{children}</p>;
}

function movedCount(s: SponsorCleanupSuggestion): number | null {
  const moved = s.applied?.movedPatternIds;
  if (Array.isArray(moved)) return moved.length;
  return s.sponsor?.patternCount ?? null;
}

function tagList(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((t): t is string => typeof t === 'string') : [];
}

function Change({ s }: { s: SponsorCleanupSuggestion }) {
  if (s.status === 'rejected') {
    return <Consequence>Suggestion rejected. No changes were applied.</Consequence>;
  }
  if (s.status === 'undone') {
    return <Consequence>Changes from this suggestion were undone.</Consequence>;
  }
  const from = s.before?.sponsor.name ?? s.sponsor?.name ?? '(Unknown)';
  const pending = s.status === 'pending';
  const count = movedCount(s);
  if (s.kind === 'sponsor_rename') {
    return (
      <div className="space-y-1">
        <SponsorRename from={from} to={s.payload.name ?? ''} />
        {pending && <Consequence>Approving renames the sponsor. The old name stays as an alias.</Consequence>}
      </div>
    );
  }
  if (s.kind === 'sponsor_merge') {
    const into = s.payload.into ?? s.before?.target?.name ?? '(Unknown)';
    const moves = count == null ? 'its patterns' : plural(count, 'pattern');
    const gained = tagList(pending ? s.payload.gainedTags : s.applied?.addedTags);
    return (
      <div className="space-y-2">
        <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-sm">
          <dt className="text-muted-foreground">Keep</dt>
          <dd className="min-w-0 break-words font-medium text-foreground">{into}</dd>
          <dt className="text-muted-foreground">Retire</dt>
          <dd className="min-w-0 break-words text-foreground line-through">{from}</dd>
        </dl>
        <Consequence>
          {pending
            ? `Merges ${from} into ${into}. ${from} stays as an alias. Moves ${moves} to ${into}.`
            : `Moved ${moves} to ${into}. ${from} is retired and kept there as an alias.`}
        </Consequence>
        {gained.length > 0 && (
          <Consequence>{`${into} also gains the ${gained.length === 1 ? 'tag' : 'tags'}: ${gained.join(', ')}.`}</Consequence>
        )}
      </div>
    );
  }
  const stays = count == null ? 'Its patterns stay as they are.'
    : count === 1 ? 'Its 1 pattern stays as it is.' : `Its ${count} patterns stay as they are.`;
  return (
    <Consequence>
      {pending
        ? `Approving stops using "${from}" as a sponsor name. ${stays}`
        : `"${from}" is no longer used as a sponsor name. ${stays}`}
    </Consequence>
  );
}

function SponsorSuggestionCard({ s, onAction, busy }: {
  s: SponsorCleanupSuggestion;
  onAction: (action: Action) => void;
  busy: boolean;
}) {
  const [kindLabel, kindCls] = KIND_BADGE[s.kind];
  const name = s.before?.sponsor.name ?? s.sponsor?.name ?? '(Unknown)';
  return (
    <div
      data-testid={`sponsor-suggestion-${s.id}`}
      role="listitem"
      className="bg-card rounded-lg border border-border p-4 space-y-3"
    >
      <div className="min-w-0 space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className={`${badgeBase} ${kindCls}`}>{kindLabel}</span>
          <h3 id={`sponsor-suggestion-${s.id}-heading`} tabIndex={-1}
            className={`text-sm font-medium text-foreground min-w-0 break-words ${focusRing}`}>{name}</h3>
          {s.status !== 'pending' && (
            <span className={`${badgeBase} ${STATUS_BADGE[s.status][1]}`}>
              {STATUS_BADGE[s.status][0]}
              {s.reviewedAt ? ` ${formatDate(s.reviewedAt)}` : ''}
            </span>
          )}
        </div>
        <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground">
          {s.confidence != null && <span className="tabular-nums">{formatPercent(s.confidence)} confidence</span>}
          <span>Suggested {formatDate(s.createdAt)}</span>
        </div>
      </div>

      <Change s={s} />

      {s.reasons.length > 0 && (
        <ul className="list-disc pl-5 text-xs text-muted-foreground space-y-0.5">
          {s.reasons.map((r, i) => <li key={i}>{r}</li>)}
        </ul>
      )}

      {(s.status === 'pending' || s.status === 'approved') && (
        <div className="flex gap-2 sm:justify-end">
          {s.status === 'pending' ? (
            <>
              <DemoDisabled>
                <button type="button" disabled={busy} onClick={() => onAction('approve')}
                  aria-label={`Approve ${name}`}
                  className={`${actionBtn} ${btnPrimary}`}>
                  Approve
                </button>
              </DemoDisabled>
              <DemoDisabled>
                <button type="button" disabled={busy} onClick={() => onAction('reject')}
                  aria-label={`Reject ${name}`}
                  className={`${actionBtn} ${btnOutline}`}>
                  Reject
                </button>
              </DemoDisabled>
            </>
          ) : (
            <DemoDisabled>
              <button type="button" disabled={busy} onClick={() => onAction('undo')}
                  aria-label={`Undo ${name}`}
                className={`${actionBtn} ${btnOutline}`}>
                Undo
              </button>
            </DemoDisabled>
          )}
        </div>
      )}
    </div>
  );
}

export function SponsorSuggestionList({ items, busy, onAction }: {
  items: SponsorCleanupSuggestion[];
  busy: boolean;
  onAction: (id: number, action: Action) => void;
}) {
  const sectionRef = useRef<HTMLElement>(null);
  const handoff = useRef<{ id: number; next: number | null } | null>(null);

  useEffect(() => {
    const pending = handoff.current;
    if (!pending || items.some((s) => s.id === pending.id)) return;
    handoff.current = null;
    const active = document.activeElement;
    if (active && active !== document.body && !sectionRef.current?.contains(active)) return;
    const target = pending.next != null
      ? document.getElementById(`sponsor-suggestion-${pending.next}-heading`)
      : document.getElementById('sponsor-suggestions-heading');
    target?.focus();
  }, [items]);

  const act = (id: number, action: Action) => {
    const at = items.findIndex((s) => s.id === id);
    handoff.current = { id, next: (items[at + 1] ?? items[at - 1])?.id ?? null };
    onAction(id, action);
  };

  return (
    <section ref={sectionRef} aria-labelledby="sponsor-suggestions-heading" className="mb-4 space-y-3">
      <h2 id="sponsor-suggestions-heading" tabIndex={-1}
        className={`text-sm font-medium text-foreground ${focusRing}`}>Sponsor names</h2>
      <div role="list" aria-label="Sponsor name suggestions" className="space-y-3">
        {items.map((s) => (
          <SponsorSuggestionCard key={s.id} s={s} busy={busy} onAction={(action) => act(s.id, action)} />
        ))}
      </div>
    </section>
  );
}
