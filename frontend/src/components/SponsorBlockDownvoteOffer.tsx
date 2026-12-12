import { useMutation, useQueryClient } from '@tanstack/react-query';
import { DownvoteOfferBanner } from './DownvoteOfferBanner';
import { getErrorMessage } from '../api/client';
import { voteOnSponsorBlockSegment } from '../api/feeds';
import type { SponsorBlockVoteOffer } from '../api/patterns';

interface Props {
  slug: string;
  episodeId: string;
  offer: SponsorBlockVoteOffer;
  onDone: () => void;
}

// Shown after a reject on a SponsorBlock segment; nothing is sent unless Downvote is pressed.
function SponsorBlockDownvoteOffer({ slug, episodeId, offer, onDone }: Props) {
  const queryClient = useQueryClient();
  const vote = useMutation({
    mutationFn: () => voteOnSponsorBlockSegment(slug, episodeId, offer.uuid, 'down'),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['episode', slug, episodeId] });
      onDone();
    },
  });
  return (
    <DownvoteOfferBanner
      title="This segment came from SponsorBlock. Downvote it there too?"
      note="The vote is sent with your SponsorBlock user ID."
      error={vote.isError ? getErrorMessage(vote.error, 'Could not send the vote.') : null}
      pending={vote.isPending}
      onDownvote={() => vote.mutate()}
      onDone={onDone}
    />
  );
}

export default SponsorBlockDownvoteOffer;
