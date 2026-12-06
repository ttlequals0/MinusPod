import type { Page, Route } from '@playwright/test';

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

// One /sponsors row; a segment category chip shows only when the sponsor has a category.
export const sponsorRow = (id: number, name: string, aliases: string[], category: string | null, active = true) => ({
  id, name, aliases, category, segment_category: category ? 'sponsor' : null, common_ctas: [], is_active: active,
  pattern_count: 3, last_matched_at: '2026-10-01T00:00:00Z', created_at: '2026-09-01T00:00:00Z',
});

// Serves `sponsors` on /sponsors and the shared stubs on every other route.
export async function mockSponsors(page: Page, sponsors: unknown[]) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    const body = p === '/sponsors' ? { sponsors } : (sharedStub(p) ?? {});
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}
