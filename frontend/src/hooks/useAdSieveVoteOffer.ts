import { useCallback, useState } from 'react';
import type { AdSieveVoteOffer, CorrectionResult } from '../api/patterns';

// The downvote offer a correction on an AdSieve match returns, until it is answered or dismissed.
export function useAdSieveVoteOffer() {
  const [offer, setOffer] = useState<AdSieveVoteOffer | null>(null);
  const capture = useCallback((result: CorrectionResult | null | undefined) => {
    setOffer(result?.adsieveVoteOffer ?? null);
  }, []);
  const clear = useCallback(() => setOffer(null), []);
  return { offer, capture, clear };
}
