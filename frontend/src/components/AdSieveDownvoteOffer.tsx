import { useMutation, useQueryClient } from '@tanstack/react-query';
import { DownvoteOfferBanner } from './DownvoteOfferBanner';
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
    <DownvoteOfferBanner
      title={`This match came from an AdSieve pattern${offer.sponsor ? ` for ${offer.sponsor}` : ''}. Downvote it?`}
      note="A downvote also turns the pattern off on this instance."
      error={vote.isError ? getErrorMessage(vote.error, 'Could not send the vote.') : null}
      pending={vote.isPending}
      onDownvote={() => vote.mutate()}
      onDone={onDone}
    />
  );
}

export default AdSieveDownvoteOffer;
