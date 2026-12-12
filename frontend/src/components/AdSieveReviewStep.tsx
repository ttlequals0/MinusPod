import { useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  ADSIEVE_BATCH_LIMIT, ADSIEVE_POLL_MS, getCommunityOutbox, invalidateCommunitySync, submitCommunityPatterns,
  type DroppedVariant, type OutboxItem, type SubmitItem, type SubmitOutcome,
} from '../api/community';
import {
  getPattern, TIER_LABEL,
  type AdPattern, type BundlePreview, type BundlePreviewDedupe, type PatternOverride, type PatternOverrides, type ShareTier, type SubmissionBody,
} from '../api/patterns';
import { invalidatePatternLists } from '../api/patternQueries';
import { getErrorMessage } from '../api/client';
import { dialogFooterBtn } from './Modal';
import Checkbox from './Checkbox';
import { Badge } from './Badge';
import { DemoDisabled } from './DemoDisabled';
import { ReadinessWarnings, SponsorOverrideEditor, SponsorOverrideToggle, sponsorOverride } from './SponsorOverrideEditor';
import { AdSieveCleanupFirst } from './AdSieveCleanupFirst';
import { btnBase, btnOutline, btnPrimary } from './buttonStyles';
import { useAdSieveWriteBlock } from './AdSieveWriteNotice';
import { useCommunitySyncStatus } from '../hooks/useCommunitySyncStatus';
import { focusRing, selectBase } from './fieldStyles';
import { formatDateTime, formatPercent, plural, sentenceCase } from '../utils/format';
import { usePlatformNames } from '../hooks/usePlatformNames';
import { patternSubjectName, segmentCategoryLabel } from '../utils/segmentCategory';

const NO_WARNINGS = '@none';
// These messages name a pattern's own sponsor, so the filter option uses a generic one.
const WARNING_FILTER_LABEL: Record<string, string> = {
  sponsor_spelling: 'sponsor spelled differently on AdSieve',
  new_sponsor: 'new sponsor, check the spelling',
};
const POLL_LIMIT = 60;
const POLL_FAILURE_LIMIT = 3;
const POLL_ERROR_TEXT = 'Could not check the results. They are still sent in the background.';
const POLL_LIMIT_TEXT = 'Still waiting. The rest are sent in the background, and System health shows how many wait.';

function isWaiting(item: OutboxItem | undefined): boolean {
  return !item || item.status === 'pending' || item.status === 'sending';
}

export const BAND_LABEL = {
  new: 'New to AdSieve',
  variant: 'Variant of an AdSieve pattern',
  duplicate: 'Already in AdSieve, counts as an upvote',
} as const;

const DROPPED_REASON: Record<string, string> = {
  duplicate: 'It is an exact copy of another variant.',
  too_short: 'It is too short to match on.',
  no_words: 'It has no words.',
  too_few_words: 'It has too few words.',
  no_overlap: 'It shares no words with the pattern text.',
};

interface ResultView {
  label: string; tone: 'success' | 'blue' | 'warning' | 'destructive' | 'secondary'; detail?: string[]; dropped?: DroppedVariant[];
}

export function droppedVariantText(d: DroppedVariant): string {
  return `${d.side === 'intro' ? 'Intro' : 'Outro'} variant ${d.index + 1}: ${DROPPED_REASON[d.reason] ?? 'It was not kept.'}`;
}

// The AdSieve pattern a 75%+ match points at, named from the preview; older queued data has only the id.
function DedupeMatch({ dedupe, onOpenPattern }: { dedupe: BundlePreviewDedupe; onOpenPattern?: (pattern: AdPattern) => void }) {
  const { communityId, similarity, matchPatternId, matchSponsor, matchExcerpt } = dedupe;
  const named = matchPatternId !== undefined;
  const open = useMutation({ mutationFn: (id: number) => getPattern(id), onSuccess: (row) => onOpenPattern?.(row) });
  return (
    <div className="rounded-md border border-border bg-muted/40 p-2.5 space-y-1.5" data-testid="dedupe-match">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="min-w-0 text-xs break-words">
          <span className="text-muted-foreground">Matches </span>
          {named ? <span className="font-medium text-foreground">{matchSponsor ?? '(no sponsor)'}</span>
            : <code className="rounded bg-muted px-1 py-0.5 text-[0.85em] break-all">{communityId}</code>}
          {similarity != null && <span className="text-muted-foreground">, {formatPercent(similarity)} similar</span>}
        </p>
        {named && onOpenPattern && (
          <button
            type="button"
            className={`${btnBase} ${btnOutline} text-xs shrink-0`}
            disabled={open.isPending}
            onClick={() => open.mutate(matchPatternId)}
          >
            View pattern
          </button>
        )}
      </div>
      {matchExcerpt && <p className="text-xs text-muted-foreground break-words">&quot;{matchExcerpt}&quot;</p>}
    </div>
  );
}

// What the operator reads for one pattern once it was sent, or is waiting to be.
export function submissionResultView(outcome: SubmitOutcome | undefined, item: OutboxItem | undefined): ResultView {
  if (!outcome) return { label: 'Waiting', tone: 'secondary' };
  if (outcome.outcome === 'refused') return { label: 'Not sent', tone: 'destructive', detail: outcome.reasons };
  if (outcome.outcome === 'confirmed_existing') return { label: 'Counted as an upvote', tone: 'blue' };
  if (!item || item.status === 'pending' || item.status === 'sending') {
    const limited = item?.lastError === 'rate_limited';
    return {
      label: 'Queued',
      tone: 'secondary',
      detail: [limited ? 'AdSieve is rate limiting this instance. It is sent later.'
        : item?.lastError ? 'AdSieve could not be reached. It is sent later.' : 'It is sent in the background.'],
    };
  }
  if (item.status === 'failed') {
    if (!item.result) return { label: 'Not sent', tone: 'destructive', detail: [item.lastError ?? 'It could not be sent.'] };
    const reasons = (item.result?.reasons ?? []).map((r) => r.message);
    return { label: 'Rejected', tone: 'destructive', detail: reasons.length ? reasons : [item.lastError ?? 'AdSieve rejected it.'] };
  }
  const dropped = item.result?.dropped_variants?.length ? item.result.dropped_variants : undefined;
  if (item.result?.rechecked === 'duplicate' || item.result?.result === 'duplicate') {
    return { label: 'Counted as an upvote', tone: 'blue', dropped };
  }
  return item.result?.result === 'variant'
    ? { label: 'Variant published', tone: 'success', dropped }
    : { label: 'Published', tone: 'success', dropped };
}

export function SendList({ body }: { body: SubmissionBody }) {
  const platformName = usePlatformNames();
  const rows: Array<[string, string]> = [
    ['Sponsor', body.sponsor ?? 'None, a show-level pattern'],
    ['Category', segmentCategoryLabel(body.category) || 'Not set'],
    ['Language', body.source_language],
    ['Tier', TIER_LABEL[body.tier]],
  ];
  if (body.show_guid) rows.push(['Show ID', body.show_guid]);
  if (body.network_id) rows.push(['Network', body.network_id]);
  if (body.ad_platform_id) rows.push(['Ad platform', platformName(body.ad_platform_id)]);
  if (body.sponsor_aliases?.length) rows.push(['Aliases', body.sponsor_aliases.join(', ')]);
  if (body.intro_variants?.length) rows.push(['Intro variants', body.intro_variants.join('\n')]);
  if (body.outro_variants?.length) rows.push(['Outro variants', body.outro_variants.join('\n')]);
  if (body.avg_duration != null) rows.push(['Average duration', `${body.avg_duration} seconds`]);
  if (body.submitted_app_version) rows.push(['MinusPod version', body.submitted_app_version]);
  if (body.variant_of) rows.push(['Variant of', body.variant_of]);
  return (
    <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs">
      {rows.map(([label, value]) => (
        <div key={label} className="contents">
          <dt className="text-muted-foreground">{label}</dt>
          <dd className="min-w-0 whitespace-pre-wrap break-words">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

interface Props {
  preview: BundlePreview;
  patterns: Map<number, AdPattern>;
  overrides: PatternOverrides;
  refreshing: boolean;
  onOverride: (id: number, next: PatternOverride | undefined) => void;
  onTier: (id: number, tier: ShareTier) => void;
  onTiers: (ids: number[], tier: ShareTier) => void;
  onRecheck: () => Promise<boolean> | void;
  // A failed check, shown above the list.
  error?: string | null;
  onBack: () => void;
  onClose: () => void;
  onOpenPattern?: (pattern: AdPattern) => void;
}

// The last step before anything leaves the instance: the exact body of each pattern, confirmed one by one.
export function AdSieveReviewStep({
  preview, patterns, overrides, refreshing, error, onOverride, onTier, onTiers, onRecheck, onBack, onClose, onOpenPattern,
}: Props) {
  const queryClient = useQueryClient();
  const sync = useCommunitySyncStatus();
  const { blocked, rateLimited, notice } = useAdSieveWriteBlock(sync.data);
  const [confirmed, setConfirmed] = useState<Map<number, string>>(() => new Map());
  const [cleanupPending, setCleanupPending] = useState(false);
  const [editing, setEditing] = useState<number | null>(null);
  const [outcomes, setOutcomes] = useState<Map<number, SubmitOutcome> | null>(null);
  const [held, setHeld] = useState<{ count: number; until: string } | null>(null);
  const [scopeFilter, setScopeFilter] = useState<ShareTier | ''>('');
  const [warnFilter, setWarnFilter] = useState('');
  const [bulkTier, setBulkTier] = useState<ShareTier | ''>('');
  // A null preview ties the note to no check (the Apply note outlives its own re-check).
  const [bulkNote, setBulkNote] = useState<{ text: string; preview: BundlePreview | null } | null>(null);
  // Rows a bulk Apply retiered, re-confirmed once the re-checked body arrives.
  const [reselect, setReselect] = useState<Map<number, ShareTier>>(() => new Map());
  const [seenPreview, setSeenPreview] = useState(preview);
  const bulkTierRef = useRef<HTMLSelectElement>(null);
  const [pollStop, setPollStop] = useState<'error' | 'limit' | null>(null);
  const polls = useRef(0);
  const failures = useRef(0);

  const bodies = useMemo(() => new Map(preview.submissions.map((s) => [
    s.id, { ...s, signature: JSON.stringify(s.body) },
  ])), [preview.submissions]);
  const bands = useMemo(() => new Map(preview.dedupe.map((d) => [d.id, d])), [preview.dedupe]);
  const tierInfo = useMemo(() => new Map(preview.tiers.map((t) => [t.id, t])), [preview.tiers]);
  const warned = useMemo(() => new Map(preview.warnings.map((w) => [w.id, w.warnings])), [preview.warnings]);
  const ids = useMemo(() => preview.ready.filter((id) => bodies.has(id)), [preview.ready, bodies]);
  // Confirmation applies only to the body the user reviewed.
  const live = useMemo(() => ids.filter((id) => confirmed.get(id) === bodies.get(id)!.signature), [ids, confirmed, bodies]);
  const liveSet = useMemo(() => new Set(live), [live]);

  // Each filter's counts follow the other filter's selection, so a count always matches the rows it would show.
  const {
    warnMessages, tierCounts, warnCounts, warnOptions, warnTotal, warnScoped, activeFilter, activeWarning, filtered, shown,
  } = useMemo(() => {
    const messages = new Map<string, string>();
    for (const id of ids) for (const w of warned.get(id) ?? []) if (!messages.has(w.code)) messages.set(w.code, WARNING_FILTER_LABEL[w.code] ?? w.message);
    const keysOf = (id: number) => (warned.get(id)?.length ? warned.get(id)!.map((w) => w.code) : [NO_WARNINGS]);
    const tierPresent = new Set(ids.map((id) => bodies.get(id)!.tier));
    const anyWarned = ids.some((id) => warned.get(id)?.length);
    // A filter whose tier or warning no longer occurs falls back to all.
    const tier: ShareTier | '' = scopeFilter && tierPresent.has(scopeFilter) ? scopeFilter : '';
    const warning = warnFilter === NO_WARNINGS ? (anyWarned && ids.some((id) => !warned.get(id)?.length) ? warnFilter : '')
      : warnFilter && messages.has(warnFilter) ? warnFilter : '';
    const matchesWarning = (id: number) => !warning || keysOf(id).includes(warning);
    const matchesTier = (id: number) => !tier || bodies.get(id)!.tier === tier;
    const warnScoped = ids.filter(matchesWarning);
    const tierScoped = ids.filter(matchesTier);
    const tCounts = new Map<ShareTier, number>();
    for (const id of warnScoped) tCounts.set(bodies.get(id)!.tier, (tCounts.get(bodies.get(id)!.tier) ?? 0) + 1);
    const wCounts = new Map<string, number>();
    for (const id of tierScoped) for (const key of keysOf(id)) wCounts.set(key, (wCounts.get(key) ?? 0) + 1);
    return {
      warnMessages: messages,
      tierCounts: tCounts,
      warnCounts: wCounts,
      warnOptions: [...messages].filter(([code]) => wCounts.has(code) || code === warning),
      warnTotal: tierScoped.length,
      warnScoped,
      activeFilter: tier,
      activeWarning: warning,
      filtered: !!tier || !!warning,
      shown: warnScoped.filter(matchesTier),
    };
  }, [ids, bodies, warned, scopeFilter, warnFilter]);
  const canSetTier = (id: number, t: ShareTier) => {
    const info = tierInfo.get(id);
    return !!info && !info.variantOf && info.allowed.length >= 2 && info.allowed.includes(t);
  };
  const bulkTiers = (Object.keys(TIER_LABEL) as ShareTier[]).filter((t) => shown.some((id) => canSetTier(id, t)));
  const effectiveBulkTier = bulkTiers.includes(bulkTier as ShareTier) ? bulkTier : '';
  const addIds = shown.filter((id) => !liveSet.has(id));
  const room = ADSIEVE_BATCH_LIMIT - live.length;

  const send = useMutation({
    mutationFn: () => submitCommunityPatterns(live.map((id): SubmitItem => ({
      id, tier: bodies.get(id)!.tier, ...(overrides[id] ? { overrides: overrides[id] } : {}),
    }))),
    onSuccess: (res) => {
      setOutcomes(new Map(res.items.map((o) => [o.id, o])));
      setHeld(res.held ?? null);
      invalidatePatternLists(queryClient);
      invalidateCommunitySync(queryClient);
    },
  });

  const outboxIds = useMemo(
    () => (outcomes ? [...outcomes.values()].flatMap((o) => (o.outboxId ? [o.outboxId] : [])) : []),
    [outcomes],
  );
  const { data: outbox } = useQuery({
    queryKey: ['communityOutbox', outboxIds],
    queryFn: async () => {
      try {
        const res = await getCommunityOutbox(outboxIds);
        polls.current += 1;
        failures.current = 0;
        setPollStop(null);
        if (polls.current >= POLL_LIMIT && outboxIds.some((id) => isWaiting(res.items.find((i) => i.id === id)))) {
          setPollStop('limit');
        }
        return res;
      } catch (err) {
        failures.current += 1;
        if (failures.current >= POLL_FAILURE_LIMIT) setPollStop('error');
        throw err;
      }
    },
    enabled: outboxIds.length > 0,
    // Two minutes of polling, then the rows stay as queued and are sent later; a failing endpoint stops it sooner.
    refetchInterval: (query) => {
      const items = query.state.data?.items;
      const waiting = !items || outboxIds.some((id) => isWaiting(items.find((i) => i.id === id)));
      return waiting && polls.current < POLL_LIMIT && failures.current < POLL_FAILURE_LIMIT ? ADSIEVE_POLL_MS : false;
    },
  });
  const byOutbox = useMemo(() => new Map((outbox?.items ?? []).map((i) => [i.id, i])), [outbox]);
  const settled = outboxIds.length > 0 && !!outbox && outboxIds.every((id) => !isWaiting(byOutbox.get(id)));
  useEffect(() => {
    if (!settled) return;
    invalidatePatternLists(queryClient);
    invalidateCommunitySync(queryClient);
  }, [settled, queryClient]);

  // Select-all notes hide once the preview changes; the Apply note stays until the next filter, toggle, clear, action or error.
  const [seenError, setSeenError] = useState(error);
  if (seenError !== error) {
    setSeenError(error);
    if (error) setBulkNote(null);
  }
  if (seenPreview !== preview) {
    setSeenPreview(preview);
    if (reselect.size) {
      setReselect(new Map());
      setConfirmed((prev) => {
        const next = new Map(prev);
        for (const [id, tier] of reselect) {
          const b = bodies.get(id);
          if (b && b.tier === tier) next.set(id, b.signature);
        }
        return next;
      });
    }
  }
  const noteText = bulkNote && (bulkNote.preview === null || bulkNote.preview === preview) ? bulkNote.text : '';

  const dropReselect = (dropIds: number[]) => setReselect((prev) => {
    if (!dropIds.some((id) => prev.has(id))) return prev;
    const next = new Map(prev);
    for (const id of dropIds) next.delete(id);
    return next;
  });

  const toggle = (id: number, on: boolean) => {
    setBulkNote(null);
    dropReselect([id]);
    setConfirmed((prev) => {
      const next = new Map(prev);
      if (on) next.set(id, bodies.get(id)!.signature); else next.delete(id);
      return next;
    });
  };

  const selectShown = () => {
    setConfirmed((prev) => {
      const next = new Map(prev);
      for (const id of addIds.slice(0, Math.max(room, 0))) next.set(id, bodies.get(id)!.signature);
      return next;
    });
    const added = Math.max(room, 0);
    const lead = live.length === 0 ? `Selected the first ${ADSIEVE_BATCH_LIMIT}.`
      : `Selected ${added} more, which reaches the limit of ${ADSIEVE_BATCH_LIMIT}.`;
    setBulkNote(addIds.length > room ? { text: `${lead} Send them, then come back for the rest.`, preview } : null);
  };

  const clearSelection = () => {
    dropReselect(filtered ? shown : ids);
    setConfirmed((prev) => {
      if (!filtered) return new Map();
      const next = new Map(prev);
      for (const id of shown) next.delete(id);
      return next;
    });
    setBulkNote(null);
  };

  const applyBulkTier = () => {
    if (!effectiveBulkTier) return;
    const targets: number[] = [];
    let skipped = 0;
    for (const id of shown) {
      if (bodies.get(id)!.tier === effectiveBulkTier) continue;
      if (canSetTier(id, effectiveBulkTier)) targets.push(id); else skipped += 1;
    }
    const kept = targets.filter((id) => liveSet.has(id));
    if (kept.length) setReselect((prev) => new Map([...prev, ...kept.map((id): [number, ShareTier] => [id, effectiveBulkTier as ShareTier])]));
    if (targets.length) onTiers(targets, effectiveBulkTier);
    setBulkNote({
      text: [
        targets.length ? `Changed ${plural(targets.length, 'pattern')}.` : 'No pattern needed a change.',
        skipped ? `${skipped} cannot use that tier.` : '',
      ].filter(Boolean).join(' '),
      preview: null,
    });
    setBulkTier('');
    bulkTierRef.current?.focus();
  };
  const addable = addIds.length;
  const warnScope = activeWarning === NO_WARNINGS ? ' without warnings'
    : activeWarning ? ` with warning "${warnMessages.get(activeWarning)}"` : '';
  const scopeName = (activeFilter ? ` ${TIER_LABEL[activeFilter]}` : '') + warnScope;
  const capped = room > 0 && addable > room;
  // The filters already name the scope, so the visible labels stay short; the accessible names carry it.
  const selectLabel = capped ? `Select first ${room}` : `Select all${scopeName}`;
  const selectionLocked = refreshing || cleanupPending || send.isPending || !!error;
  const tierLocked = send.isPending || cleanupPending;
  const bulkBtn = `${btnBase} ${btnOutline} text-xs px-2.5 py-1`;
  // Same height as the bar's buttons, so the row reads as one strip.
  const bulkSelect = `${selectBase} w-auto min-w-0 min-h-7! h-7 py-0! px-2 text-xs pointer-coarse:min-h-11! pointer-coarse:h-11`;
  const bulkSelectFlex = 'max-sm:max-w-none max-sm:flex-1';

  const done = outcomes !== null;
  // Queued behind a hold that is still active.
  const queuedCount = done && rateLimited && held ? held.count : 0;
  return (
    <>
      <div className="px-4 py-2.5 sm:px-6 border-b border-border text-sm space-y-1">
        <p>
          {done
            ? (queuedCount > 0 ? `${plural(queuedCount, 'pattern')} waiting in the send queue. ${queuedCount === 1 ? 'It goes' : 'They go'} out after ${formatDateTime(held!.until)}.`
              : pollStop === 'limit' ? POLL_LIMIT_TEXT
              : pollStop === 'error' ? 'Sent to AdSieve.' : 'Sent to AdSieve. Results appear here as they arrive.')
            : 'Review the pattern fields below. Votes and submissions also carry your instance ID. Confirm each pattern you want to submit.'}
        </p>
        {!done && ids.length > ADSIEVE_BATCH_LIMIT && (
          <p>Send up to {ADSIEVE_BATCH_LIMIT} patterns at a time.</p>
        )}
        {(!done || queuedCount > 0) && notice}
        {pollStop === 'error' && <p className="text-sm text-destructive" role="alert">{POLL_ERROR_TEXT}</p>}
        {error && <p className="text-sm text-destructive" role="alert">{error}</p>}
        {refreshing && <p className="text-xs text-muted-foreground" role="status">Checking again</p>}
        {send.isError && <p className="text-sm text-destructive" role="alert">{getErrorMessage(send.error, 'Could not send')}</p>}
      </div>
      <div className="flex-1 overflow-y-auto p-3 space-y-3" data-testid="adsieve-review-list">
        {!done && <AdSieveCleanupFirst ids={ids} onDone={onRecheck} onPendingChange={setCleanupPending} disabled={send.isPending} />}
        {ids.length === 0 && (
          <p className="text-sm text-muted-foreground text-center py-8">No pattern is ready to send.</p>
        )}
        {!done && ids.length >= 2 && (
          <div className="sm:sticky sm:-top-3 z-10 rounded-lg border border-border bg-card px-3 py-2 space-y-1" role="group" aria-label="Bulk actions">
            <div className="flex flex-wrap items-center gap-1.5" data-chip-set>
              <select className={`${bulkSelect} max-w-[11rem] ${bulkSelectFlex} max-sm:min-w-[9.5rem]`} value={activeFilter} aria-label="Filter by tier"
                onChange={(e) => { setScopeFilter(e.target.value as ShareTier | ''); setBulkNote(null); }}>
                <option value="">All tiers ({warnScoped.length})</option>
                {(Object.keys(TIER_LABEL) as ShareTier[]).filter((t) => tierCounts.has(t) || t === activeFilter).map((t) => (
                  <option key={t} value={t}>{TIER_LABEL[t]} ({tierCounts.get(t) ?? 0})</option>
                ))}
              </select>
              {warnMessages.size > 0 && (
                <select className={`${bulkSelect} max-w-[21rem] pointer-coarse:max-w-[27rem] ${bulkSelectFlex} max-sm:min-w-[12rem]`} value={activeWarning} aria-label="Filter by warning"
                  onChange={(e) => { setWarnFilter(e.target.value); setBulkNote(null); }}>
                  <option value="">All warnings ({warnTotal})</option>
                  {warnOptions.map(([code, message]) => (
                    <option key={code} value={code}>{sentenceCase(message)} ({warnCounts.get(code) ?? 0})</option>
                  ))}
                  {(warnCounts.has(NO_WARNINGS) || activeWarning === NO_WARNINGS) && (
                    <option value={NO_WARNINGS}>No warnings ({warnCounts.get(NO_WARNINGS) ?? 0})</option>
                  )}
                </select>
              )}
              <span aria-hidden="true" className="hidden max-sm:block basis-full h-0 max-sm:order-2" />
              <button type="button" className={`${bulkBtn} max-sm:order-3 max-sm:flex-1`} onClick={selectShown}
                aria-label={selectLabel} disabled={selectionLocked || room <= 0 || addable === 0}>
                {capped ? selectLabel : 'Select all'}
              </button>
              <button type="button" className={`${bulkBtn} max-sm:order-3 max-sm:flex-1`} onClick={clearSelection}
                aria-label={`Clear${scopeName} selection`} disabled={selectionLocked || !shown.some((id) => confirmed.has(id))}>
                Clear selection
              </button>
              <span aria-hidden="true" className="hidden max-sm:block basis-full h-0 max-sm:order-4" />
              {bulkTiers.length > 0 && (
                <>
                  <select ref={bulkTierRef} className={`${bulkSelect} max-w-[11rem] ${bulkSelectFlex} max-sm:order-5`} value={effectiveBulkTier} disabled={tierLocked}
                    aria-label={`Share all${scopeName} at`} onChange={(e) => setBulkTier(e.target.value as ShareTier | '')}>
                    <option value="">Share all at...</option>
                    {bulkTiers.map((t) => <option key={t} value={t}>{TIER_LABEL[t]}</option>)}
                  </select>
                  <button type="button" className={`${bulkBtn} max-sm:order-5`} onClick={applyBulkTier} disabled={tierLocked || !effectiveBulkTier}>Apply</button>
                </>
              )}
              <span className="ml-auto max-sm:order-1 text-xs text-muted-foreground whitespace-nowrap"
                aria-label={`${live.length} of ${Math.min(ids.length, ADSIEVE_BATCH_LIMIT)} selected`}>
                {live.length} of {Math.min(ids.length, ADSIEVE_BATCH_LIMIT)}
              </span>
            </div>
            {effectiveBulkTier === 'show' && (
              <p className="text-xs text-muted-foreground">Sharing at the show tier names the show to the server.</p>
            )}
            {noteText && <p className="text-xs text-muted-foreground" role="status">{noteText}</p>}
          </div>
        )}
        {ids.length > 0 && shown.length === 0 && (
          <p className="text-sm text-muted-foreground text-center py-8">No pattern matches these filters.</p>
        )}
        {shown.map((id) => {
          const entry = bodies.get(id)!;
          const body = entry.body;
          const info = tierInfo.get(id);
          const pattern = patterns.get(id);
          const variantOf = info?.variantOf;
          const dedupe = bands.get(id);
          const band = dedupe?.band ?? 'new';
          const result = outcomes ? submissionResultView(outcomes.get(id), byOutbox.get(outcomes.get(id)?.outboxId ?? -1)) : null;
          const allowed = info?.allowed ?? [body.tier];
          return (
            <section key={id} className="rounded-lg border border-border bg-card p-3 space-y-2" aria-label={`Pattern ${id}`}>
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                <span className="font-mono text-xs text-muted-foreground">#{id}</span>
                <span className="font-medium min-w-0 break-words">{patternSubjectName(body.sponsor ?? pattern?.sponsor, body.category) ?? '(no sponsor)'}</span>
                <Badge tone="secondary">{TIER_LABEL[body.tier]}</Badge>
                {result && <Badge tone={result.tone} wrap>{result.label}</Badge>}
              </div>
              {variantOf && (
                <p className="text-xs">
                  Your edit of an AdSieve pattern, sent as a variant.{' '}
                  {pattern && onOpenPattern && (
                    <button type="button" className={`underline ${focusRing} pointer-coarse:min-h-11`} onClick={() => onOpenPattern(pattern)}>
                      View the original
                    </button>
                  )}
                </p>
              )}
              <p className="text-xs text-muted-foreground">{variantOf ? 'Variant of the original' : BAND_LABEL[band]}</p>
              {!variantOf && band !== 'new' && dedupe?.communityId && (
                <>
                  <DedupeMatch dedupe={dedupe} onOpenPattern={onOpenPattern} />
                  <p className="text-xs font-medium text-muted-foreground">Your pattern</p>
                </>
              )}
              <p className="text-xs whitespace-pre-wrap break-words max-h-32 overflow-y-auto rounded bg-muted/40 p-2" tabIndex={0}>
                {body.text_template}
              </p>
              <SendList body={body} />
              {result?.detail && (
                <ul className="text-xs text-muted-foreground list-disc pl-5">
                  {result.detail.map((d, i) => <li key={i}>{d}</li>)}
                </ul>
              )}
              {result?.dropped && (
                <div className="text-xs space-y-1" data-testid="dropped-variants">
                  <p className="font-medium">{plural(result.dropped.length, 'variant')} not kept by AdSieve</p>
                  <ul className="text-muted-foreground list-disc pl-5">
                    {result.dropped.map((d) => <li key={`${d.side}-${d.index}`}>{droppedVariantText(d)}</li>)}
                  </ul>
                </div>
              )}
              {!done && (
                <>
                  <ReadinessWarnings warnings={warned.get(id) ?? []}
                    disabled={send.isPending || cleanupPending}
                    onUseSuggestion={variantOf ? undefined : (name) => { setEditing(id); onOverride(id, sponsorOverride(overrides[id], bodies.get(id)!.base, name)); }} />
                  {!variantOf && (
                    <div className="flex flex-wrap items-center gap-3">
                      {allowed.length >= 2 && (
                        <label className="flex items-center gap-2 text-xs">
                          <span>Share at</span>
                          <select
                            className={`${selectBase} max-w-[11rem]`}
                            value={body.tier}
                            onChange={(e) => onTier(id, e.target.value as ShareTier)}
                            aria-label={`Share pattern ${id} at`}
                            disabled={send.isPending || cleanupPending}
                          >
                            {allowed.map((t) => <option key={t} value={t}>{TIER_LABEL[t]}</option>)}
                          </select>
                        </label>
                      )}
                      {body.tier === 'show' && (
                        <span className="text-xs text-muted-foreground">Sharing at the show tier names the show to the server.</span>
                      )}
                      <SponsorOverrideToggle open={editing === id} disabled={send.isPending || cleanupPending}
                        onToggle={() => setEditing((prev) => (prev === id ? null : id))} />
                    </div>
                  )}
                  {editing === id && !variantOf && (
                    <SponsorOverrideEditor patternId={id} base={bodies.get(id)!.base} override={overrides[id]}
                      disabled={send.isPending || cleanupPending} onChange={(next) => onOverride(id, next)} />
                  )}
                  {confirmed.has(id) && !liveSet.has(id) && (
                    <p className="text-xs text-warning" role="status">This changed since you confirmed it. Check it again.</p>
                  )}
                  <Checkbox
                    checked={liveSet.has(id)}
                    onChange={(on) => toggle(id, on)}
                    label="Send this pattern to AdSieve"
                    disabled={refreshing || cleanupPending || send.isPending || !!error
                      || (!liveSet.has(id) && live.length >= ADSIEVE_BATCH_LIMIT)}
                  />
                </>
              )}
            </section>
          );
        })}
      </div>
      <div className="p-4 pt-3 sm:p-6 sm:pt-3 border-t border-border space-y-3">
        <div className="flex justify-end gap-2 max-sm:[&>*]:flex-auto">
          {done ? (
            <button type="button" onClick={onClose} className={`${dialogFooterBtn} ${btnPrimary}`}>Close</button>
          ) : (
            <>
              <button type="button" onClick={onBack} className={`${dialogFooterBtn} ${btnOutline}`}>Back</button>
              <DemoDisabled>
                <button
                  type="button"
                  onClick={() => send.mutate()}
                  disabled={live.length === 0 || refreshing || cleanupPending || !!error || send.isPending || blocked}
                  className={`${dialogFooterBtn} ${btnPrimary}`}
                >
                  {send.isPending ? 'Sending...' : live.length === 0 ? 'Send' : `Send ${plural(live.length, 'pattern')}`}
                </button>
              </DemoDisabled>
            </>
          )}
        </div>
      </div>
    </>
  );
}
