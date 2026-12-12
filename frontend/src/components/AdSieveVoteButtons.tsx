import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { ConfirmModal } from './Modal';
import { VoteThumbs } from './VoteThumbs';
import { btnBase, touchTarget } from './buttonStyles';
import { selectBase, labelBase } from './fieldStyles';
import { tableActionBtn } from './rowActionStyles';
import { getErrorMessage } from '../api/client';
import { useCommunitySyncStatus } from '../hooks/useCommunitySyncStatus';
import {
  COMMUNITY_VOTE_REASONS, isAdSievePattern, voteOnPattern,
  type AdPattern, type CommunityVoteReason,
} from '../api/patterns';
import { invalidatePatternLists } from '../api/patternQueries';

export const VOTE_REASON_LABELS: Record<CommunityVoteReason, string> = {
  false_positive: 'It flags content that is not an ad',
  wrong_sponsor: 'Wrong sponsor',
  not_an_ad: 'Not an ad',
  contaminated_text: 'The text has other content mixed in',
  other: 'Something else',
};

export const VOTING_OFF_TITLE = 'Voting needs Receive and contribute in Settings.';
const CHECKING_TITLE = 'Checking AdSieve settings';
const CHECK_FAILED_TITLE = 'Could not check AdSieve settings.';

type VotePattern = Pick<AdPattern, 'id' | 'source' | 'community_id' | 'community_vote' | 'sponsor'>;

interface Props {
  pattern: VotePattern;
  // card: icon buttons beside Protect; table: compact row actions; dialog: labelled buttons.
  variant: 'card' | 'table' | 'dialog';
}

export function isVotable(pattern: Pick<AdPattern, 'source' | 'community_id'>): boolean {
  return isAdSievePattern(pattern) && !!pattern.community_id;
}

// The pattern's own vote is the pressed button; a downvote asks for a reason first because it switches the pattern off.
function AdSieveVoteButtons({ pattern, variant }: Props) {
  const queryClient = useQueryClient();
  const { canContribute: allowed, isPending: checking, isError: checkFailed } = useCommunitySyncStatus();
  const [asking, setAsking] = useState(false);
  const [reason, setReason] = useState<CommunityVoteReason>('false_positive');
  const [error, setError] = useState<string | null>(null);

  const vote = useMutation({
    mutationFn: (args: { vote: 'up' | 'down' | 'undo'; reason?: CommunityVoteReason }) =>
      voteOnPattern(pattern.id, args.vote, args.reason),
    onSuccess: () => {
      setAsking(false);
      setError(null);
      invalidatePatternLists(queryClient);
    },
    onError: (e: unknown) => setError(getErrorMessage(e, 'Could not send the vote.')),
  });

  if (!isVotable(pattern)) return null;
  const current = pattern.community_vote ?? null;
  const label = pattern.sponsor || `pattern ${pattern.id}`;
  const busy = vote.isPending;
  const size = variant === 'table' ? `${tableActionBtn} w-7` : variant === 'card' ? `${btnBase} ${touchTarget} px-2.5` : `${btnBase} ${touchTarget}`;
  const showText = variant === 'dialog';

  const press = (kind: 'up' | 'down') => {
    setError(null);
    if (current === kind) vote.mutate({ vote: 'undo' });
    else if (kind === 'up') vote.mutate({ vote: 'up' });
    else { setReason('false_positive'); setAsking(true); }
  };

  const offTitle = checking ? CHECKING_TITLE : checkFailed ? CHECK_FAILED_TITLE : VOTING_OFF_TITLE;
  const buttonTitle = (kind: 'up' | 'down') => {
    if (!allowed) return offTitle;
    if (current === kind) return kind === 'up' ? 'You upvoted this pattern. Press to undo.' : 'You downvoted this pattern. Press to undo.';
    return kind === 'up' ? 'Upvote this AdSieve pattern' : 'Downvote this AdSieve pattern';
  };

  return (
    <div className="flex shrink-0 flex-col items-end gap-1" onClick={(e) => e.stopPropagation()}>
      <VoteThumbs
        groupLabel={`Your vote on ${label}`}
        current={current}
        sizeClass={size}
        disabled={!allowed || busy}
        text={showText ? { up: 'Upvote', down: 'Downvote' } : undefined}
        ariaLabel={(kind) => `${kind === 'up' ? 'Upvote' : 'Downvote'} ${label}`}
        title={buttonTitle}
        onPress={press}
      />
      {error && !asking && <p role="alert" className="max-w-[16rem] text-right text-xs text-destructive">{error}</p>}
      {!allowed && showText && <p className="text-xs text-muted-foreground">{offTitle}</p>}
      {asking && (
        <ConfirmModal
          title="Downvote this pattern?"
          confirmLabel="Downvote"
          busyLabel="Sending..."
          pending={busy}
          onCancel={() => { setAsking(false); setError(null); }}
          onConfirm={() => vote.mutate({ vote: 'down', reason })}
        >
          <p>
            This tells AdSieve the pattern is wrong. It also turns the pattern off on this instance, and it stays off
            after later syncs. Undo the vote to turn it back on.
          </p>
          <div>
            <label htmlFor={`vote-reason-${pattern.id}`} className={labelBase}>Reason</label>
            <select
              id={`vote-reason-${pattern.id}`}
              className={`${selectBase} w-full`}
              value={reason}
              onChange={(e) => setReason(e.target.value as CommunityVoteReason)}
              disabled={busy}
            >
              {COMMUNITY_VOTE_REASONS.map((r) => <option key={r} value={r}>{VOTE_REASON_LABELS[r]}</option>)}
            </select>
          </div>
          {error && <p role="alert" className="text-destructive">{error}</p>}
        </ConfirmModal>
      )}
    </div>
  );
}

export default AdSieveVoteButtons;
