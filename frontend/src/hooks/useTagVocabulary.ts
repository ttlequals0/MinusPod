import { useQuery } from '@tanstack/react-query';
import { getTagVocabulary } from '../api/community';

// The vocabulary ships with the app image, so one fetch per page load is enough.
export function useTagVocabulary() {
  return useQuery({
    queryKey: ['tagVocabulary'],
    queryFn: getTagVocabulary,
    staleTime: Infinity,
    gcTime: Infinity,
  });
}
