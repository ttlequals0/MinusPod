import type { QueryClient } from '@tanstack/react-query';
import { PROFILES_QUERY_KEY, devicesQueryKey } from '../../../api/clientAdmin';

// Reloads a profile's device list and the profile list that shows its device count.
export function refreshProfile(queryClient: QueryClient, profileId: number) {
  queryClient.invalidateQueries({ queryKey: devicesQueryKey(profileId) });
  queryClient.invalidateQueries({ queryKey: PROFILES_QUERY_KEY });
}
