import { useQuery } from '@tanstack/react-query';
import { CULVERT_QUERY_KEY, culvertRefetchInterval, getCulvertSettings } from '../api/culvert';

// retry is off so a server without the route (or a failed call) reads as "no Culvert" at once.
export function useCulvertSettings() {
  return useQuery({
    queryKey: CULVERT_QUERY_KEY,
    queryFn: getCulvertSettings,
    retry: false,
    refetchInterval: (query) => culvertRefetchInterval(query.state.data),
  });
}

export function useCulvertActive(): boolean {
  return useCulvertSettings().data?.active === true;
}
