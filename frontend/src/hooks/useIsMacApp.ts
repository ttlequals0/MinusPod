import { useQuery } from '@tanstack/react-query';
import * as settingsApi from '../api/settings';

function getSystemStatusFn() {
  // Partial vi.mock('../../api/settings') factories omit getSystemStatus; check own keys to avoid Proxy throws.
  if (!Object.prototype.hasOwnProperty.call(settingsApi, 'getSystemStatus')) return undefined;
  return settingsApi.getSystemStatus;
}

/** True when MinusPod is running inside the Mac app wrapper. */
export function useIsMacApp(): boolean {
  const fetchStatus = getSystemStatusFn();
  const { data } = useQuery({
    queryKey: ['status'],
    queryFn: () => fetchStatus!(),
    staleTime: 60_000,
    enabled: typeof fetchStatus === 'function',
  });
  return data?.settings?.baseUrlSource === 'app';
}
