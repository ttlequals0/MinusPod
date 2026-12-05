import { useQuery } from '@tanstack/react-query';
import { COMMUNITY_SYNC_STATUS_KEY, getCommunitySyncStatus, type CommunitySyncStatus } from '../api/community';

interface Options {
  // The settings card polls faster while a sync runs.
  refetchInterval?: number | false | ((data: CommunitySyncStatus | undefined) => number | false);
}

export function useCommunitySyncStatus({ refetchInterval }: Options = {}) {
  const query = useQuery({
    queryKey: COMMUNITY_SYNC_STATUS_KEY,
    queryFn: getCommunitySyncStatus,
    staleTime: 60_000,
    refetchInterval: typeof refetchInterval === 'function'
      ? (q) => refetchInterval(q.state.data)
      : refetchInterval,
  });
  const consent = query.data?.consent ?? null;
  return {
    ...query,
    consent,
    canContribute: consent === 'contribute',
    matchingOff: query.data?.communityPatternsMatchingEnabled === false,
  };
}
