import { useEffect, useMemo, useRef, useState } from 'react';
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  ADSIEVE_POLL_MS, getCommunityOutbox, invalidateCommunitySync, submitCommunityPatterns, type OutboxItem,
} from '../api/community';
import { TIER_LABEL, isSponsorBlockPattern, previewExportBundle, type AdPattern, type PatternOverride, type ShareTier } from '../api/patterns';
import { invalidatePatternLists } from '../api/patternQueries';
import { getErrorMessage } from '../api/client';
import { useCommunitySyncStatus } from '../hooks/useCommunitySyncStatus';
import { useDebouncedValue } from '../hooks/useDebouncedValue';
import { Badge } from './Badge';
import { AdSieveStateBadges, adSieveStateItems } from './AdSieveStateBadges';
import { ACTION_FILL } from './ActionRow';
import { SHARE_LABEL } from './AdSieveShareInfoModal';
import { ShareButtonContent } from './AdSieveIcon';
import { AdSieveCleanupFirst } from './AdSieveCleanupFirst';
import { ReadinessWarnings, SponsorOverrideEditor, SponsorOverrideToggle, sponsorOverride } from './SponsorOverrideEditor';
import { BAND_LABEL, SendList, submissionResultView } from './AdSieveReviewStep';
import { useAdSieveWriteBlock } from './AdSieveWriteNotice';
import { DemoDisabled } from './DemoDisabled';
import { Skeleton } from './Skeleton';
import { btnBase, btnPrimary, btnSecondary } from './buttonStyles';
import { selectBase } from './fieldStyles';
import { subHeading } from './pageStyles';
import { formatDateTime } from '../utils/format';

const OMITTED_TEXT = {
  disabled: 'This pattern is turned off, so it cannot be shared.',
  unused: 'This pattern has not matched lately, so it cannot be shared.',
  submitted: 'This pattern was already submitted.',
  queued: 'This pattern is waiting for its automatic review, so it cannot be shared.',
} as const;
const POLL_LIMIT = 60;
const OVERRIDE_RECHECK_MS = 400;

function isWaiting(item: OutboxItem | undefined): boolean {
  return !item || item.status === 'pending' || item.status === 'sending';
}

// The Share tab only makes sense for a pattern this instance may send: its own, or an AdSieve pattern it edited.
export function canSharePattern(p: Pick<AdPattern, 'source' | 'adsieveEditState'>): boolean {
  if (isSponsorBlockPattern(p)) return false;
  return p.source !== 'community' || p.adsieveEditState === 'edited';
}

interface Props {
  pattern: AdPattern;
  // The tab is on screen; the readiness check runs on first view, not when the dialog opens.
  active: boolean;
  // The Details tab has edits that are not saved yet.
  unsaved: boolean;
}

// One pattern's readiness, what would be sent, the tier choice and Send, on the bulk flow's routes.
export function AdSieveSharePanel({ pattern, active, unsaved }: Props) {
  const queryClient = useQueryClient();
  const sync = useCommunitySyncStatus();
  const { blocked, rateLimited, notice } = useAdSieveWriteBlock(sync.data);
  const [seen, setSeen] = useState(false);
  const [tier, setTier] = useState<ShareTier | null>(null);
  const [cleanupPending, setCleanupPending] = useState(false);
  const [editing, setEditing] = useState(false);
  const [override, setOverride] = useState<PatternOverride | undefined>();
  // The check follows the edit after a pause, so typing does not send one request per key.
  const applied = useDebouncedValue(override, OVERRIDE_RECHECK_MS);
  const polls = useRef(0);
  // Set during render, so a tab that was shown once stays checked; no effect is needed.
  if (active && !seen) setSeen(true);
  const opened = active || seen;

  const sentState = adSieveStateItems(pattern);
  const alreadySent = sentState.some((i) => i.key === 'submitted');
  const checkKey = ['adsieve-share', pattern.id, pattern.text_template, pattern.sponsor, pattern.category, pattern.is_active, tier, applied] as const;
  const check = useQuery({
    queryKey: checkKey,
    queryFn: () => previewExportBundle([pattern.id], applied ? { [pattern.id]: applied } : undefined, tier ? { [pattern.id]: tier } : undefined),
    enabled: opened && !alreadySent,
    staleTime: 0,
    gcTime: 0,
    // The editor stays on screen while an edit is checked again.
    placeholderData: keepPreviousData,
  });
  const preview = check.data;
  const submission = preview?.submissions.find((s) => s.id === pattern.id);
  const info = preview?.tiers.find((t) => t.id === pattern.id);
  const band = preview?.dedupe.find((d) => d.id === pattern.id)?.band ?? 'new';
  const rejected = preview?.rejected.find((r) => r.id === pattern.id);
  const warnings = preview?.warnings.find((w) => w.id === pattern.id)?.warnings ?? [];
  const ready = !!preview && preview.ready.includes(pattern.id) && !!submission;
  const omitted = preview ? (Object.keys(OMITTED_TEXT) as (keyof typeof OMITTED_TEXT)[])
    .find((k) => (preview.omitted_reasons[k] ?? 0) > 0) : undefined;

  const send = useMutation({
    mutationFn: () => submitCommunityPatterns([{ id: pattern.id, tier: submission!.tier, ...(applied ? { overrides: applied } : {}) }]),
    onSuccess: () => {
      polls.current = 0;
      invalidatePatternLists(queryClient);
      invalidateCommunitySync(queryClient);
    },
  });
  const outcome = send.data?.items[0];
  const outboxId = outcome?.outboxId ?? null;
  const outbox = useQuery({
    queryKey: ['communityOutbox', [outboxId]],
    queryFn: async () => { polls.current += 1; return getCommunityOutbox([outboxId!]); },
    enabled: outboxId !== null,
    refetchInterval: (q) => (isWaiting(q.state.data?.items[0]) && polls.current < POLL_LIMIT ? ADSIEVE_POLL_MS : false),
  });
  const result = useMemo(() => (outcome ? submissionResultView(outcome, outbox.data?.items[0]) : null), [outcome, outbox.data]);
  const settled = !!outcome && (outboxId === null || (!!outbox.data && !isWaiting(outbox.data.items[0])));
  useEffect(() => {
    if (!settled) return;
    invalidatePatternLists(queryClient);
    invalidateCommunitySync(queryClient);
  }, [settled, queryClient]);

  // A rejected send changed nothing on the server, so the pattern can be shared again; every other outcome is final here.
  const rejectedSend = outbox.data?.items[0]?.status === 'failed';
  const finished = !!outcome && !rejectedSend;

  if (!opened) return null;
  const allowed = info?.allowed ?? [];
  const variantOf = info?.variantOf;
  const canSend = ready && !check.isPlaceholderData && override === applied && !unsaved && !blocked && !cleanupPending && !send.isPending && !finished;

  // A show-level pattern ships no sponsor, so there is nothing to edit.
  const editable = !variantOf && submission?.body.sponsor != null;
  const editBusy = send.isPending || cleanupPending || unsaved;
  const editor = (
    <div className="space-y-2">
      <SponsorOverrideToggle open={editing} disabled={editBusy} className="max-sm:w-full" onToggle={() => setEditing((o) => !o)} />
      {editing && <SponsorOverrideEditor patternId={pattern.id} base={submission?.base ?? { sponsor: pattern.sponsor ?? '', aliases: [] }} override={override}
        disabled={editBusy} onChange={setOverride} />}
    </div>
  );

  const sendButton = (
    <DemoDisabled>
      <button type="button" onClick={() => send.mutate()} disabled={!canSend}
        aria-label={send.isPending ? undefined : SHARE_LABEL} title={SHARE_LABEL}
        className={`${btnBase} ${btnPrimary} ${ACTION_FILL}`}>
        <ShareButtonContent label={send.isPending ? 'Sharing...' : 'Share'} />
      </button>
    </DemoDisabled>
  );

  return (
    <div className="space-y-4" data-testid="adsieve-share-panel">
      {unsaved && <p role="status" className="text-sm text-warning">Save your changes before sharing.</p>}
      {notice}

      {(sentState.length > 0 || result) && (
        <section aria-label="Sharing state" className="space-y-2">
          <h3 className={subHeading}>Sharing state</h3>
          <div className="flex flex-wrap items-center gap-2">
            {result ? <Badge tone={result.tone} wrap>{result.label}</Badge> : <AdSieveStateBadges pattern={pattern} />}
          </div>
          {result?.detail && (
            <ul className="text-xs text-muted-foreground list-disc pl-5">{result.detail.map((d, i) => <li key={i}>{d}</li>)}</ul>
          )}
          {rateLimited && send.data?.held && send.data.held.count > 0 && (
            <p className="text-xs text-muted-foreground">Waiting in the send queue. It goes out after {formatDateTime(send.data.held.until)}.</p>
          )}
          {alreadySent && pattern.community_submitted_at && !result && (
            <p className="text-xs text-muted-foreground">Sent {formatDateTime(pattern.community_submitted_at)}.</p>
          )}
        </section>
      )}

      {pattern.community_submit_result === 'rejected' && (!result || rejectedSend) && (
        <p className="text-sm text-muted-foreground">
          {pattern.community_submitted_at ? `AdSieve rejected this pattern on ${formatDateTime(pattern.community_submitted_at)}. ` : ''}
          Edit it and share it again.
        </p>
      )}

      {!alreadySent && (
        <>
          {!finished && <section aria-label="Readiness" className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className={subHeading}>Readiness</h3>
              {ready && (
                <Badge tone={warnings.length > 0 ? 'warning' : 'success'}>{warnings.length > 0 ? 'Ready with warnings' : 'Ready'}</Badge>
              )}
              {preview && !ready && <Badge tone="destructive">Not ready</Badge>}
            </div>
            {check.isPending && (
              <div role="status" aria-label="Checking this pattern" aria-busy="true"><Skeleton className="h-10" /></div>
            )}
            {check.isError && (
              <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-destructive/10 p-3 text-sm text-destructive-on-tint">
                <span>{getErrorMessage(check.error, 'Could not check this pattern.')}</span>
                <button type="button" onClick={() => { void check.refetch(); }} className={`${btnBase} ${btnSecondary}`}>Check again</button>
              </div>
            )}
            {ready && (
              <ReadinessWarnings warnings={warnings} disabled={editBusy}
                onUseSuggestion={editable ? (name) => { setEditing(true); setOverride(sponsorOverride(override, submission!.base, name)); } : undefined} />
            )}
            {preview && !ready && (
              <>
                <ul className="text-sm text-muted-foreground list-disc pl-5">
                  {rejected
                    ? rejected.reasons.map((r) => <li key={r}>{r}</li>)
                    : <li>{omitted ? OMITTED_TEXT[omitted] : 'This pattern cannot be shared right now.'}</li>}
                </ul>
                {(override || (rejected?.code === 'invalid' && rejected.sponsor != null)) && editor}
              </>
            )}
          </section>}

          {ready && submission && (
            <>
              <section aria-label={finished ? 'What was sent' : 'What will be sent'} className="space-y-2">
                <h3 className={subHeading}>{finished ? 'What was sent' : 'What will be sent'}</h3>
                <p className="text-xs text-muted-foreground">{variantOf ? 'Variant of the original' : BAND_LABEL[band]}</p>
                <p className="text-xs whitespace-pre-wrap break-words max-h-32 overflow-y-auto rounded border border-border bg-muted/40 p-2" tabIndex={0}>
                  {submission.body.text_template}
                </p>
                <SendList body={submission.body} />
                {!finished && submission.tier === 'show' && !variantOf && allowed.length < 2 && (
                  <p className="text-xs text-muted-foreground">Sharing at the show tier names the show to the server.</p>
                )}
                {!finished && <p className="text-xs text-muted-foreground">Sending also carries your instance ID.</p>}
                {!finished && editable && editor}
              </section>

              {!finished && !variantOf && allowed.length >= 2 && (
                <section aria-label="Sharing tier" className="space-y-2">
                  <h3 className={subHeading}>Share at</h3>
                  <select
                    className={`${selectBase} w-full sm:max-w-[11rem]`}
                    aria-label="Share at"
                    value={submission.tier}
                    onChange={(e) => setTier(e.target.value as ShareTier)}
                    disabled={send.isPending || finished}
                  >
                    {allowed.map((t) => <option key={t} value={t}>{TIER_LABEL[t]}{t === info?.narrowest ? ' (narrowest)' : ''}</option>)}
                  </select>
                  {submission.tier === 'show' && (
                    <p className="text-xs text-muted-foreground">Sharing at the show tier names the show to the server.</p>
                  )}
                </section>
              )}

              {send.isError && <p role="alert" className="text-sm text-destructive">{getErrorMessage(send.error, 'Could not send.')}</p>}
              {!finished && (
                <AdSieveCleanupFirst ids={[pattern.id]} onDone={() => check.refetch().then((r) => !r.isError)}
                  onPendingChange={setCleanupPending} disabled={send.isPending || unsaved} trailing={sendButton} />
              )}
            </>
          )}
        </>
      )}
    </div>
  );
}

