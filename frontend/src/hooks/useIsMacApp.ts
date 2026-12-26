import { useQuery } from '@tanstack/react-query';
import { getSystemStatus } from '../api/settings';

/** True when MinusPod is running inside the Mac app wrapper. */
export function useIsMacApp(): boolean {
  const { data } = useQuery({
    queryKey: ['status'],
    queryFn: () => getSystemStatus(),
    staleTime: Infinity,
  });
  return data?.settings?.baseUrlSource === 'app';
}
