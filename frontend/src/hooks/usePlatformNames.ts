import { useQuery } from '@tanstack/react-query';
import { getPlatforms } from '../api/feeds';

// Display names for ad platform ids; an id not on the list shows as itself.
export function usePlatformNames(): (id: string) => string {
  const { data } = useQuery({ queryKey: ['platforms'], queryFn: getPlatforms, staleTime: 5 * 60_000 });
  return (id) => data?.find((p) => p.id === id)?.name ?? id;
}
