import type { ReactNode } from 'react';
import { ArrowRight } from 'lucide-react';
import { AUDIO_OFF_TEXT } from '../api/patternCleanup';
import { isSponsorBlockPattern } from '../api/patterns';
import type {
  CategoryPayload, CleanupKind, CleanupStatus, FlagPayload, PatternCleanupSuggestion, RenamePayload, RetirePayload,
  SplitPayload, TrimPayload, UnnamedSponsorPayload,
} from '../api/patternCleanup';
import Checkbox from './Checkbox';
import { ActiveBadge } from './ActiveBadge';
import { ScopeBadge } from './ScopeBadge';
import { PatternSourceBadge } from './PatternSourceBadge';
import { TrimDiff } from './TrimDiff';
import { SponsorRename } from './SponsorRename';
import { btnPrimary, btnOutline } from './buttonStyles';
import { badgeBase, tint } from './badgeStyles';
import { suggestionActionBtn as actionBtn } from './rowActionStyles';
import { DemoDisabled } from './DemoDisabled';
import { formatDate, formatPercent, plural } from '../utils/format';
import { SEGMENT_CATEGORY_LABELS, patternSubjectName, type SegmentCategory } from '../utils/segmentCategory';

export const STATUS_BADGE: Record<Exclude<CleanupStatus, 'pending'>, [string, string]> = {
  approved: ['Approved', tint.success],
  rejected: ['Rejected', tint.secondary],
  undone: ['Undone', tint.neutral],
};

const KIND_BADGE: Record<CleanupKind, [string, string]> = {
  trim: ['Trim', tint.teal],
  split: ['Split', tint.purple],
  rename: ['Rename', tint.blue],
  retire: ['Retire', tint.neutral],
  flag: ['Flag', tint.warning],
  category: ['Category', tint.blue],
  unnamed_sponsor: ['Unnamed sponsor', tint.primary],
};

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
          <div key={i} data-testid="split-piece" className="rounded border border-border bg-muted/40 p-3 min-w-0">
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

// `onSelect` is left out where the card is shown for a single decision, such as before a submission.
export function SuggestionCard({ s, selected, onSelect, onAction, busy }: {
  s: PatternCleanupSuggestion;
  selected: boolean;
  onSelect?: (checked: boolean) => void;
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
        {s.status === 'pending' && onSelect && (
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
              {patternSubjectName(sponsor, s.before?.category, pattern?.source) ?? '(Unknown)'}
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
            {pattern && isSponsorBlockPattern(pattern) && <PatternSourceBadge pattern={{ source: pattern.source }} />}
            {pattern && !pattern.isActive && <ActiveBadge active={false} />}
            {s.status !== 'pending' && (
              <span className={`${badgeBase} ${STATUS_BADGE[s.status][1]}`}>
                {STATUS_BADGE[s.status][0]}
                {s.reviewedAt ? ` ${formatDate(s.reviewedAt)}` : ''}
              </span>
            )}
            {s.applied?.auto && (
              <span className={`${badgeBase} ${tint.neutral}`}>Applied automatically</span>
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
        <details className="rounded border border-border bg-muted/40 px-3 py-2">
          <summary className="flex max-sm:min-h-11 cursor-pointer items-center text-sm font-medium text-foreground">
            Original pattern text
          </summary>
          <p className="max-h-60 overflow-y-auto whitespace-pre-wrap break-words text-sm leading-relaxed text-muted-foreground">
            {s.before.textTemplate}
          </p>
        </details>
      )}
      {s.before?.sourceContext && (
        <details className="rounded border border-border bg-muted/40 px-3 py-2">
          <summary className="flex max-sm:min-h-11 cursor-pointer items-center text-sm font-medium text-foreground">
            Source context
          </summary>
          <p className="max-h-60 overflow-y-auto whitespace-pre-wrap break-words text-sm leading-relaxed text-muted-foreground">
            {s.before.sourceContext}
          </p>
        </details>
      )}

      {s.status === 'approved' && s.applied?.audioDisabled && (
        <p className="text-xs text-muted-foreground">{AUDIO_OFF_TEXT}</p>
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
