// API bodies the AdSieve specs stub the same way.

export const patternStats = (total: number) => ({
  total, active: total, inactive: 0, by_scope: { global: total }, no_sponsor: 0, never_matched: 0, stale_count: 0,
  high_false_positive_count: 0, stale_patterns: [], no_sponsor_patterns: [], high_false_positive_patterns: [],
});

// Body for a route every pattern page spec answers alike; undefined when the path is not one of them.
export function sharedStub(p: string, patternTotal = 1): unknown {
  switch (p) {
    case '/auth/status': return { passwordSet: true, authenticated: true };
    case '/patterns/stats': return patternStats(patternTotal);
    case '/patterns/cleanup': return { enabled: true, pending: { total: 0, byKind: {} }, sponsorPending: { total: 0, byKind: {} } };
    case '/patterns/cleanup/suggestions':
    case '/patterns/cleanup/sponsor-suggestions': return { suggestions: [] };
    case '/platforms': return { platforms: [] };
    case '/networks': return { networks: [] };
    case '/sponsors': return { sponsors: [] };
    case '/status': return { currentJob: null, queueLength: 0, queuedEpisodes: [], feedRefreshes: [], lastUpdated: 1 };
    default: return undefined;
  }
}

export const syncStatus = (consent: string | null, over: Record<string, unknown> = {}) => ({
  consent, consentPromptMoved: false, enabled: consent === 'receive' || consent === 'contribute', serverUrl: 'https://patterns.example.com',
  frequency: 'daily', nextSyncAt: '2999-01-01T00:00:00Z', lastRun: '2026-11-30T03:00:00Z', lastSuccessAt: '2026-11-30T03:00:00Z', lastChanged: 4,
  lastError: null, lastSummary: null, cursor: 5, categories: ['sponsor'], categoryBreakdown: { sponsor: 3 }, instanceIdSet: true,
  publicSubmitterId: 'ab'.repeat(32), cryptoReady: true, serverContract: null, writesPaused: null, running: false,
  communityPatternsMatchingEnabled: true, communitySnapshotsKeep: 3, ...over,
});
