import { useVoteOffer } from './useVoteOffer';
import type { CorrectionResult } from '../api/patterns';

const pick = (r: CorrectionResult) => r.sponsorblockVoteOffer;

export const useSponsorBlockVoteOffer = () => useVoteOffer(pick);
