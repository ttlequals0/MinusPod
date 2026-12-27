import { useId, useState } from 'react';
import { Link } from 'react-router';
import { DEMO_AUDIO_TOOLTIP } from '../demo/copy';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { episodeOriginalUrl, getSponsorBlockCandidates, submitSponsorBlock } from '../api/feeds';
import { getErrorMessage } from '../api/client';
import type { SbCandidate, SbCandidatesReason, SbSubmission } from '../api/types';
import { useAuditionPlayer } from '../hooks/useAuditionPlayer';
import { formatTimestamp } from '../utils/format';
import { AuditionPlayButton } from './AuditionPlayButton';
import { Badge } from './Badge';
import { btnBase, btnPrimary, btnSecondary } from './buttonStyles';
import Checkbox from './Checkbox';
import { focusRing } from './fieldStyles';
import LoadingSpinner from './LoadingSpinner';
import { Modal, dialogFooterBtn } from './Modal';
import QueryError from './QueryError';
import { SegmentCategoryBadge } from './SegmentCategoryBadge';
import { cardTitle } from './pageStyles';
import { DemoDisabled } from './DemoDisabled';

const REASON_TEXT: Record<SbCandidatesReason, string> = {
  not_youtube: 'Only episodes from YouTube feeds can be submitted.',
  disabled: 'SponsorBlock submissions are turned off. Enable them in Settings under YouTube.',
  no_user_id: 'Save a SponsorBlock private user ID in Settings under YouTube first.',
  community_marks: 'This video already has community SponsorBlock marks, so there is nothing new to submit.',
  no_video_id: 'This episode has no YouTube video ID to submit against.',
  marks_unverified: 'SponsorBlock has not confirmed yet that this video has no community marks.',
  not_completed: 'Submission opens once processing has completed.',
  service_down: 'SponsorBlock is unreachable right now. Try again later.',
};

const STATUS_TEXT: Record<string, string> = {
  submitted: 'Submitted',
  duplicate: 'Already on SponsorBlock',
  rejected: 'Rejected',
  rate_limited: 'Rate limited',
  error: 'Error',
};

function statusTone(status: string): 'success' | 'blue' | 'warning' | 'destructive' | 'neutral' {
  switch (status) {
    case 'submitted': return 'success';
    case 'duplicate': return 'blue';
    case 'rate_limited': return 'warning';
    case 'rejected':
    case 'error': return 'destructive';
    default: return 'neutral';
  }
}

function YouTubeSettingsLink({ reason }: { reason: SbCandidatesReason | null | undefined }) {
  if (reason !== 'disabled' && reason !== 'no_user_id') return null;
  return (
    <>
      {' '}
      <Link to="/settings#youtube" className={`text-primary underline underline-offset-2 ${focusRing}`}>
        Open YouTube settings
      </Link>
      .
    </>
  );
}

// Matches the backend's 0.05 s span match so close candidates keep their own outcome.
const SEGMENT_MATCH_TOLERANCE_S = 0.05;
const sameSpan = (a: { start: number; end: number }, b: { start: number; end: number }) =>
  Math.abs(a.start - b.start) < SEGMENT_MATCH_TOLERANCE_S && Math.abs(a.end - b.end) < SEGMENT_MATCH_TOLERANCE_S;

const keyOf = (c: SbCandidate) => `${c.start}-${c.end}`;

function SubmitDialog({ slug, episodeId, hasOriginalAudio, onClose }: {
  slug: string; episodeId: string; hasOriginalAudio: boolean; onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const titleId = useId();
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [lastResults, setLastResults] = useState<SbSubmission[] | null>(null);
  // Candidate times are original-audio times; the hook pauses on unmount.
  const audition = useAuditionPlayer();
  const originalUrl = episodeOriginalUrl(slug, episodeId);

  const { data, isLoading, error: loadError, refetch, isFetching } = useQuery({
    queryKey: ['sb-candidates', slug, episodeId],
    queryFn: () => getSponsorBlockCandidates(slug, episodeId),
    gcTime: 0,
  });

  const submit = useMutation({
    mutationFn: () => submitSponsorBlock(
      slug, episodeId,
      (data?.segments ?? []).filter((c) => picked.has(keyOf(c))).map(({ start, end }) => ({ start, end })),
    ),
    onSuccess: async (res) => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['episode', slug, episodeId] }),
        queryClient.invalidateQueries({ queryKey: ['sb-candidates', slug, episodeId] }),
      ]);
      const results = res?.results ?? [];
      if (results.every((r) => r.status === 'submitted')) {
        onClose();
        return;
      }
      setLastResults(results);
      setPicked((prev) => {
        const next = new Set(prev);
        for (const r of results) {
          if (r.status === 'submitted' || r.status === 'duplicate') {
            for (const c of data?.segments ?? []) {
              if (sameSpan(r, c)) {
                next.delete(keyOf(c));
              }
            }
          }
        }
        return next;
      });
    },
    onError: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['episode', slug, episodeId] }),
        queryClient.invalidateQueries({ queryKey: ['sb-candidates', slug, episodeId] }),
      ]);
    },
  });

  const toggle = (c: SbCandidate, on: boolean) => setPicked((prev) => {
    const next = new Set(prev);
    if (on) next.add(keyOf(c)); else next.delete(keyOf(c));
    return next;
  });

  const rowInfo = (data?.segments ?? []).map((c) => {
    const key = keyOf(c);
    const latest = lastResults?.find((r) => sameSpan(r, c));
    const submission = latest ?? c.submission;
    const done = submission?.status === 'submitted' || submission?.status === 'duplicate';
    return { c, key, submission, done };
  });
  const eligible = rowInfo.filter((r) => !r.done);
  const allEligiblePicked = eligible.length > 0 && eligible.every((r) => picked.has(r.key));
  const toggleAllEligible = (on: boolean) => {
    setPicked((prev) => {
      const next = new Set(prev);
      for (const r of eligible) {
        if (on) next.add(r.key);
        else next.delete(r.key);
      }
      return next;
    });
  };

  return (
    <Modal
      onClose={onClose}
      closeOnEscape={!submit.isPending}
      closeDisabled={submit.isPending}
      ariaLabelledBy={titleId}
      panelClassName="w-full max-w-2xl"
      header={(
        <div className="min-w-0">
          <h2 id={titleId} className={cardTitle}>Submit to SponsorBlock</h2>
          <p className="text-sm text-muted-foreground">
            Review each segment against the video. Only checked segments are sent.
          </p>
        </div>
      )}
      footer={(
        <div className="flex w-full justify-end gap-2 max-sm:[&>*]:flex-auto">
          <button type="button" className={`${dialogFooterBtn} ${btnSecondary}`} disabled={submit.isPending} onClick={onClose}>
            {data?.allowed && data.segments.length > 0 ? 'Cancel' : 'Close'}
          </button>
          {data?.allowed && data.segments.length > 0 && (
            <DemoDisabled>
              <button
                type="button"
                className={`${dialogFooterBtn} ${btnPrimary} max-sm:w-full`}
                disabled={picked.size === 0 || submit.isPending}
                onClick={() => submit.mutate()}
              >
                {submit.isPending ? 'Submitting...' : `Submit ${picked.size} ${picked.size === 1 ? 'segment' : 'segments'}`}
              </button>
            </DemoDisabled>
          )}
        </div>
      )}
    >
      <div className="p-4 space-y-3">
        {isLoading && <LoadingSpinner />}
        {loadError && (
          <QueryError
            title={getErrorMessage(loadError, 'Could not load the segments.')}
            onRetry={() => void refetch()}
            retrying={isFetching}
          />
        )}
        {data && !data.allowed && (
          <p className="text-sm text-foreground">
            {data.reason ? REASON_TEXT[data.reason] : 'Submissions are not available for this episode.'}
            <YouTubeSettingsLink reason={data.reason} />
          </p>
        )}
        {data?.allowed && data.segments.length === 0 && (
          <p className="text-sm text-muted-foreground">No cut segments qualify for submission.</p>
        )}
        {data?.allowed && data.segments.length > 0 && (
          <>
            {eligible.length >= 2 && (
              <div className="flex items-center justify-between gap-2 pb-1 text-sm">
                <Checkbox
                  checked={allEligiblePicked}
                  onChange={toggleAllEligible}
                  label={allEligiblePicked ? 'Deselect all' : 'Select all'}
                  disabled={submit.isPending}
                />
                <span className="text-xs text-muted-foreground tabular-nums">
                  {picked.size} of {eligible.length} selected
                </span>
              </div>
            )}
            <ul className="space-y-2">
              {rowInfo.map(({ c, key, submission, done }) => {
                const id = `sb-seg-${key}`;
                const from = formatTimestamp(c.start);
                const to = formatTimestamp(c.end);
                return (
                  <li key={key} className={`flex items-start gap-3 rounded-lg border border-border p-3 ${done ? 'bg-muted/30' : ''}`}>
                    {/* Outside the label so a tap on play never toggles the checkbox. */}
                    <AuditionPlayButton
                      playing={audition.playingKey === key}
                      onClick={() => audition.toggle(key, originalUrl, c.start, c.end)}
                      size="full"
                      label={`segment ${from} to ${to}`}
                      disabled={!hasOriginalAudio || !originalUrl}
                      title={!originalUrl ? DEMO_AUDIO_TOOLTIP : hasOriginalAudio ? undefined : 'The original audio is no longer kept'}
                    />
                    <label htmlFor={id} className={`flex flex-1 min-w-0 items-start gap-3 min-h-11 ${done ? '' : 'cursor-pointer'}`}>
                      <Checkbox
                        id={id}
                        checked={picked.has(key)}
                        disabled={done || submit.isPending}
                        onChange={(on) => toggle(c, on)}
                        className="mt-0.5 shrink-0"
                      />
                      <span className="min-w-0 flex-1 space-y-1">
                        <span className="flex flex-wrap items-center gap-2">
                          <span className="font-mono text-sm">{from} - {to}</span>
                          <SegmentCategoryBadge category={c.category} />
                          {submission && (
                            <Badge tone={statusTone(submission.status)} wrap>
                              {STATUS_TEXT[submission.status] ?? submission.status}
                              {submission.detail ? `: ${submission.detail}` : ''}
                            </Badge>
                          )}
                        </span>
                        {c.evidence.length > 0 && (
                          <span className="block text-sm text-muted-foreground break-words">{c.evidence.join(', ')}</span>
                        )}
                      </span>
                    </label>
                  </li>
                );
              })}
            </ul>
          </>
        )}
        {audition.audioElement}
        {submit.error && <p role="alert" className="text-sm text-destructive">{getErrorMessage(submit.error, 'Could not submit to SponsorBlock.')}</p>}
      </div>
    </Modal>
  );
}

function SponsorBlockSubmit({
  slug,
  episodeId,
  hasOriginalAudio = true,
  submitAllowed = true,
  blockReason = null,
}: {
  slug: string;
  episodeId: string;
  hasOriginalAudio?: boolean;
  submitAllowed?: boolean;
  blockReason?: SbCandidatesReason | null;
}) {
  const [open, setOpen] = useState(false);
  const blocked = submitAllowed === false;
  const disabledReason = blocked
    ? (blockReason ? REASON_TEXT[blockReason] : 'Submissions are not available for this episode.')
    : undefined;
  return (
    <>
      <button
        type="button"
        className={`${btnBase} ${btnSecondary}`}
        disabled={blocked}
        title={disabledReason}
        onClick={() => setOpen(true)}
      >
        Submit to SponsorBlock
      </button>
      {disabledReason && (
        <p className="mt-1.5 text-xs text-muted-foreground">
          {disabledReason}
          <YouTubeSettingsLink reason={blockReason} />
        </p>
      )}
      {open && <SubmitDialog slug={slug} episodeId={episodeId} hasOriginalAudio={hasOriginalAudio} onClose={() => setOpen(false)} />}
    </>
  );
}

export default SponsorBlockSubmit;
