import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { ConfirmModal } from './Modal';
import { VoteThumbs } from './VoteThumbs';
import { btnBase, touchTarget } from './buttonStyles';
import { getErrorMessage } from '../api/client';
import { voteOnSponsorBlockSegment } from '../api/feeds';
import type { SbVote, SbVoteBlockReason } from '../api/types';
import { SB_VOTE_REASON_TEXT } from '../utils/sponsorBlock';

interface Props {
  slug: string;
  episodeId: string;
  uuid: string;
  vote: SbVote | null | undefined;
  blockReason: SbVoteBlockReason | null | undefined;
}

// A sent vote is the pressed button; SponsorBlock has no undo here, so the pressed one stays inert.
function SponsorBlockVoteButtons({ slug, episodeId, uuid, vote, blockReason }: Props) {
  const queryClient = useQueryClient();
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const send = useMutation({
    mutationFn: (kind: 'up' | 'down') => voteOnSponsorBlockSegment(slug, episodeId, uuid, kind),
    onSuccess: () => {
      setAsking(false);
      setError(null);
      void queryClient.invalidateQueries({ queryKey: ['episode', slug, episodeId] });
    },
    onError: (e: unknown) => {
      setError(getErrorMessage(e, 'Could not send the vote.'));
      void queryClient.invalidateQueries({ queryKey: ['episode', slug, episodeId] });
    },
  });

  const current = vote?.status === 'sent' ? vote.vote : null;
  const allowed = !blockReason;
  const busy = send.isPending;

  const title = (kind: 'up' | 'down') => {
    if (blockReason) return SB_VOTE_REASON_TEXT[blockReason];
    if (current === kind) return kind === 'up' ? 'You upvoted this segment.' : 'You downvoted this segment.';
    return kind === 'up' ? 'Upvote this SponsorBlock segment' : 'Downvote this SponsorBlock segment';
  };

  return (
    <div className="flex w-full sm:w-auto shrink-0 flex-col items-stretch sm:items-end gap-1">
      <div className="flex flex-wrap items-center justify-between sm:justify-end gap-2 w-full sm:w-auto">
        <span className="text-xs text-muted-foreground">SponsorBlock vote</span>
        <VoteThumbs
          groupLabel="Your vote on this SponsorBlock segment"
          current={current}
          sizeClass={`${btnBase} ${touchTarget} px-2.5`}
          disabled={!allowed || busy}
          lockPressed
          ariaLabel={(kind) => (kind === 'up' ? 'Upvote this segment' : 'Downvote this segment')}
          title={title}
          onPress={(kind) => {
            setError(null);
            if (kind === 'up') send.mutate('up');
            else setAsking(true);
          }}
        />
      </div>
      {vote?.status === 'failed' && !error && (
        <p className="sm:max-w-[16rem] text-left sm:text-right text-xs text-muted-foreground">The last vote was not sent. Press to retry.</p>
      )}
      {error && !asking && <p role="alert" className="sm:max-w-[16rem] text-left sm:text-right text-xs text-destructive">{error}</p>}
      {asking && (
        <ConfirmModal
          title="Downvote this segment?"
          confirmLabel="Downvote"
          busyLabel="Sending..."
          pending={busy}
          onCancel={() => { setAsking(false); setError(null); }}
          onConfirm={() => send.mutate('down')}
        >
          <p>
            This tells SponsorBlock the segment is wrong. The vote is sent with your SponsorBlock user ID.
            It does not change the audio here.
          </p>
          {error && <p role="alert" className="text-destructive">{error}</p>}
        </ConfirmModal>
      )}
    </div>
  );
}

export default SponsorBlockVoteButtons;
