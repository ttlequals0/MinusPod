import { useVoteOffer } from './useVoteOffer';
import type { CorrectionResult } from '../api/patterns';

const pick = (r: CorrectionResult) => r.adsieveVoteOffer;

export const useAdSieveVoteOffer = () => useVoteOffer(pick);
