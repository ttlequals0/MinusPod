import type { QueryClient } from '@tanstack/react-query';

export const PATTERNS_KEY = ['patterns'] as const;
export const PATTERN_STATS_KEY = ['patternStats'] as const;

// The pattern list, every open pattern's detail and the counts above it.
export function invalidatePatternLists(queryClient: QueryClient): void {
  queryClient.invalidateQueries({ queryKey: PATTERNS_KEY });
  queryClient.invalidateQueries({ queryKey: PATTERN_STATS_KEY });
}
