import { useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  ADSIEVE_BATCH_LIMIT, ADSIEVE_POLL_MS, getCommunityOutbox, invalidateCommunitySync, submitCommunityPatterns,
  type OutboxItem, type SubmitItem, type SubmitOutcome,
} from '../api/community';
import {
  TIER_LABEL,
  type AdPattern, type BundlePreview, type PatternOverride, type PatternOverrides, type ShareTier, type SubmissionBody,
} from '../api/patterns';
import { invalidatePatternLists } from '../api/patternQueries';
import { getErrorMessage } from '../api/client';
import { dialogFooterBtn } from './Modal';
import Checkbox from './Checkbox';
import { Badge } from './Badge';
import { DemoDisabled } from './DemoDisabled';
import { PatternExportEditRow } from './PatternExportEditRow';
import { AdSieveCleanupFirst } from './AdSieveCleanupFirst';
import { btnBase, btnOutline, btnPrimary } from './buttonStyles';
import { useAdSieveWriteBlock } from './AdSieveWriteNotice';
import { useCommunitySyncStatus } from '../hooks/useCommunitySyncStatus';
import { focusRing, selectBase } from './fieldStyles';
import { plural } from '../utils/format';
import { usePlatformNames } from '../hooks/usePlatformNames';
import { SEGMENT_CATEGORY_LABELS, type SegmentCategory } from '../utils/segmentCategory';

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

interface ResultView { label: string; tone: 'success' | 'blue' | 'warning' | 'destructive' | 'secondary'; detail?: string[] }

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
    const reasons = (item.result?.reasons ?? []).map((r) => r.message);
    return { label: 'Rejected', tone: 'destructive', detail: reasons.length ? reasons : [item.lastError ?? 'AdSieve rejected it.'] };
  }
  if (item.result?.rechecked === 'duplicate' || item.result?.result === 'duplicate') {
    return { label: 'Counted as an upvote', tone: 'blue' };
  }
  return item.result?.result === 'variant'
    ? { label: 'Variant published', tone: 'success' }
    : { label: 'Published', tone: 'success' };
}


export function SendList({ body }: { body: SubmissionBody }) {
  const platformName = usePlatformNames();
  const category = body.category && (SEGMENT_CATEGORY_LABELS[body.category as SegmentCategory] ?? body.category);
  const rows: Array<[string, string]> = [
    ['Sponsor', body.sponsor ?? 'None, a show-level pattern'],
    ['Category', category || 'Not set'],
    ['Language', body.source_language],
    ['Tier', TIER_LABEL[body.tier]],
  ];
  if (body.show_guid) rows.push(['Show ID', body.show_guid]);
  if (body.network_id) rows.push(['Network', body.network_id]);
  if (body.ad_platform_id) rows.push(['Ad platform', platformName(body.ad_platform_id)]);
  if (body.sponsor_aliases?.length) rows.push(['Aliases', body.sponsor_aliases.join(', ')]);
  if (body.sponsor_tags?.length) rows.push(['Tags', body.sponsor_tags.join(', ')]);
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
  onRecheck: () => Promise<boolean> | void;
  // A failed check, shown above the list.
  error?: string | null;
  onBack: () => void;
  onClose: () => void;
  onOpenPattern?: (pattern: AdPattern) => void;
}

// The last step before anything leaves the instance: the exact body of each pattern, confirmed one by one.
export function AdSieveReviewStep({
  preview, patterns, overrides, refreshing, error, onOverride, onTier, onRecheck, onBack, onClose, onOpenPattern,
}: Props) {
  const queryClient = useQueryClient();
  const sync = useCommunitySyncStatus();
  const { blocked, notice } = useAdSieveWriteBlock(sync.data);
  const [confirmed, setConfirmed] = useState<Map<number, string>>(() => new Map());
  const [cleanupPending, setCleanupPending] = useState(false);
  const [editing, setEditing] = useState<number | null>(null);
  const [outcomes, setOutcomes] = useState<Map<number, SubmitOutcome> | null>(null);
  const [pollStop, setPollStop] = useState<'error' | 'limit' | null>(null);
  const polls = useRef(0);
  const failures = useRef(0);

  const bodies = useMemo(() => new Map(preview.submissions.map((s) => [
    s.id, { ...s, signature: JSON.stringify(s.body) },
  ])), [preview.submissions]);
  const bands = useMemo(() => new Map(preview.dedupe.map((d) => [d.id, d])), [preview.dedupe]);
  const tierInfo = useMemo(() => new Map(preview.tiers.map((t) => [t.id, t])), [preview.tiers]);
  const warned = useMemo(() => new Map(preview.warnings.map((w) => [w.id, w.warnings])), [preview.warnings]);
  const ids = preview.ready.filter((id) => bodies.has(id));
  // Confirmation applies only to the body the user reviewed.
  const live = ids.filter((id) => confirmed.get(id) === bodies.get(id)!.signature);

  const send = useMutation({
    mutationFn: () => submitCommunityPatterns(live.map((id): SubmitItem => ({
      id, tier: bodies.get(id)!.tier, ...(overrides[id] ? { overrides: overrides[id] } : {}),
    }))),
    onSuccess: (res) => {
      setOutcomes(new Map(res.items.map((o) => [o.id, o])));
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

  const toggle = (id: number, on: boolean) => setConfirmed((prev) => {
    const next = new Map(prev);
    if (on) next.set(id, bodies.get(id)!.signature); else next.delete(id);
    return next;
  });

  const done = outcomes !== null;
  return (
    <>
      <div className="px-6 py-3 border-b border-border text-sm space-y-1">
        <p>
          {done
            ? (pollStop === 'limit' ? POLL_LIMIT_TEXT
              : pollStop === 'error' ? 'Sent to AdSieve.' : 'Sent to AdSieve. Results appear here as they arrive.')
            : 'Review the pattern fields below. Votes and submissions also carry your instance ID. Confirm each pattern you want to submit.'}
        </p>
        {!done && ids.length > ADSIEVE_BATCH_LIMIT && (
          <p>Send up to {ADSIEVE_BATCH_LIMIT} patterns at a time.</p>
        )}
        {!done && notice}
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
        {ids.map((id) => {
          const entry = bodies.get(id)!;
          const body = entry.body;
          const info = tierInfo.get(id);
          const pattern = patterns.get(id);
          const variantOf = info?.variantOf;
          const band = bands.get(id)?.band ?? 'new';
          const result = outcomes ? submissionResultView(outcomes.get(id), byOutbox.get(outcomes.get(id)?.outboxId ?? -1)) : null;
          const allowed = info?.allowed ?? [body.tier];
          return (
            <section key={id} className="rounded-lg border border-border bg-card p-3 space-y-2" aria-label={`Pattern ${id}`}>
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                <span className="font-mono text-xs text-muted-foreground">#{id}</span>
                <span className="font-medium min-w-0 break-words">{body.sponsor ?? pattern?.sponsor ?? '(no sponsor)'}</span>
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
              <p className="text-xs whitespace-pre-wrap break-words max-h-32 overflow-y-auto rounded bg-muted/40 p-2" tabIndex={0}>
                {body.text_template}
              </p>
              <SendList body={body} />
              {result?.detail && (
                <ul className="text-xs text-muted-foreground list-disc pl-5">
                  {result.detail.map((d, i) => <li key={i}>{d}</li>)}
                </ul>
              )}
              {!done && (
                <>
                  {(warned.get(id) ?? []).length > 0 && (
                    <ul className="text-xs text-warning list-disc pl-5">
                      {warned.get(id)!.map((w) => <li key={w.code}>{w.message}</li>)}
                    </ul>
                  )}
                  <div className="flex flex-wrap items-center gap-3">
                    <label className="flex items-center gap-2 text-xs">
                      <span>Share at</span>
                      {variantOf || allowed.length < 2 ? (
                        <span className="font-medium">{TIER_LABEL[body.tier]}</span>
                      ) : (
                        <select
                          className={`${selectBase} max-w-[11rem]`}
                          value={body.tier}
                          onChange={(e) => onTier(id, e.target.value as ShareTier)}
                          aria-label={`Share pattern ${id} at`}
                          disabled={send.isPending || cleanupPending}
                        >
                          {allowed.map((t) => <option key={t} value={t}>{TIER_LABEL[t]}</option>)}
                        </select>
                      )}
                    </label>
                    {body.tier === 'show' && !variantOf && (
                      <span className="text-xs text-muted-foreground">Sharing at the show tier names the show to the server.</span>
                    )}
                    {!variantOf && (
                      <button type="button" className={`${btnBase} ${btnOutline}`}
                        disabled={send.isPending || cleanupPending}
                        onClick={() => setEditing((prev) => (prev === id ? null : id))}>
                        {editing === id ? 'Close edit' : 'Edit sponsor and tags'}
                      </button>
                    )}
                  </div>
                  {editing === id && !variantOf && (
                    <fieldset disabled={send.isPending || cleanupPending}>
                      <PatternExportEditRow
                        patternId={id}
                        baseSponsor={pattern?.sponsor ?? ''}
                        baseAliases={[]}
                        baseTags={[]}
                        override={overrides[id]}
                        onChange={(next) => onOverride(id, next)}
                      />
                    </fieldset>
                  )}
                  {confirmed.has(id) && !live.includes(id) && (
                    <p className="text-xs text-warning" role="status">This changed since you confirmed it. Check it again.</p>
                  )}
                  <Checkbox
                    checked={live.includes(id)}
                    onChange={(on) => toggle(id, on)}
                    label="Send this pattern to AdSieve"
                    disabled={refreshing || cleanupPending || send.isPending || !!error
                      || (!live.includes(id) && live.length >= ADSIEVE_BATCH_LIMIT)}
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
