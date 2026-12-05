import { useMutation, useQueryClient } from '@tanstack/react-query';
import { DemoDisabled } from './DemoDisabled';
import { btnBase, btnDestructive, btnSecondary } from './buttonStyles';
import { getErrorMessage } from '../api/client';
import { voteOnPattern, type AdSieveVoteOffer } from '../api/patterns';
import { invalidatePatternLists } from '../api/patternQueries';

interface Props {
  offer: AdSieveVoteOffer;
  onDone: () => void;
}

// Shown after a false positive on an AdSieve match; nothing is sent unless Downvote is pressed.
function AdSieveDownvoteOffer({ offer, onDone }: Props) {
  const queryClient = useQueryClient();
  const vote = useMutation({
    mutationFn: () => voteOnPattern(offer.patternId, 'down', 'false_positive'),
    onSuccess: () => {
      invalidatePatternLists(queryClient);
      onDone();
    },
  });
  return (
    <div role="status" className="mb-3 flex flex-wrap items-center justify-between gap-x-4 gap-y-2 rounded-lg border border-border bg-card p-3 text-sm">
      <div className="min-w-0 space-y-1">
        <p className="text-foreground">
          This match came from an AdSieve pattern{offer.sponsor ? ` for ${offer.sponsor}` : ''}. Downvote it?
        </p>
        <p className="text-xs text-muted-foreground">A downvote also turns the pattern off on this instance.</p>
        {vote.isError && (
          <p role="alert" className="text-destructive">{getErrorMessage(vote.error, 'Could not send the vote.')}</p>
        )}
      </div>
      <div className="flex w-full shrink-0 items-center gap-2 max-sm:[&>*]:flex-1 sm:w-auto">
        <DemoDisabled>
          <button type="button" onClick={() => vote.mutate()} disabled={vote.isPending} className={`${btnBase} ${btnDestructive}`}>
            {vote.isPending ? 'Sending...' : 'Downvote'}
          </button>
        </DemoDisabled>
        <button type="button" onClick={onDone} disabled={vote.isPending} className={`${btnBase} ${btnSecondary}`}>
          Not now
        </button>
      </div>
    </div>
  );
}

export default AdSieveDownvoteOffer;
