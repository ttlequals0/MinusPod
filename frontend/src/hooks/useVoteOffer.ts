import { useCallback, useState } from 'react';
import type { CorrectionResult } from '../api/patterns';

// The downvote offer a correction returns, until it is answered or dismissed; `pick` must be a stable function.
export function useVoteOffer<T>(pick: (result: CorrectionResult) => T | null | undefined) {
  const [offer, setOffer] = useState<T | null>(null);
  const capture = useCallback((result: CorrectionResult | null | undefined) => {
    setOffer((result && pick(result)) ?? null);
  }, [pick]);
  const clear = useCallback(() => setOffer(null), []);
  return { offer, capture, clear };
}
