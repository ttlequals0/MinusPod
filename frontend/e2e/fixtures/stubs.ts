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
    case '/community-patterns/network-sponsors': return { status: 'sync_off', fetchedAt: null, sponsors: [] };
    case '/community-patterns/network-stats': return { status: 'sync_off', fetchedAt: null, stats: null };
    case '/status': return { currentJob: null, queueLength: 0, queuedEpisodes: [], feedRefreshes: [], lastUpdated: 1 };
    default: return undefined;
  }
}

export const processingTimeouts = { softTimeoutSeconds: 3600, hardTimeoutSeconds: 7200, defaults: { softTimeoutSeconds: 3600, hardTimeoutSeconds: 7200 }, limits: { softMin: 300, hardMax: 86400 } };

export const youtubeSettings = {
  enabled: false, apiKeyConfigured: false, sbSubmitEnabled: false, sbVoteEnabled: false, sbRecheckEnabled: true, processDelayMinutes: 0, sbProbeAttempts: 6, sbProbeIntervalMinutes: 30,
  sbWatchIntervalHours: 12, sbWatchMaxDays: 7, llmFallback: true, ceilingLlmFallback: true, captionsAsTranscript: false,
  hidePrivate: true, transcribeFallback: false, proxyUrl: '', ytdlpExtraArgs: '',
  ytdlp: { autoUpdate: true, version: '2026.10.15', lastUpdateAt: null, lastCheckAt: null, lastError: null, runtimePath: '', bakedVersion: '2026.09.01' },
  cookies: { set: false, lines: 0, updatedAt: null },
  bounds: { processDelayMinutes: [0, 1440], sbProbeAttempts: [1, 48], sbProbeIntervalMinutes: [5, 720], sbWatchIntervalHours: [1, 168], sbWatchMaxDays: [1, 90] },
};

export const gpodderSettings = {
  enabled: false, serverUrl: '', username: '', deviceId: 'minuspod', targetDevices: [], syncSubscribed: true, syncYoutube: true,
  syncLocal: false, syncRecents: false, replaceOriginals: false, settleSeconds: 30, fullCheckHours: 24, passwordConfigured: false,
  feedAuthEnabled: false, status: { state: 'off', blockedReason: null, lastSuccessAt: null, lastError: null, nextAttemptAt: null, pushed: {} },
  defaults: { enabled: false, serverUrl: '', username: '', deviceId: 'minuspod', targetDevices: [], syncSubscribed: true, syncYoutube: true, syncLocal: false, syncRecents: false, replaceOriginals: false, settleSeconds: 30, fullCheckHours: 24 },
};

export const audiobookshelfSettings = {
  enabled: false, serverUrl: '', libraryId: '', folderId: '', syncSubscribed: true, syncYoutube: true, syncLocal: false, maxEpisodesToKeep: 0, removeOnDelete: false, apiKeyConfigured: false, feedAuthEnabled: false,
  status: { state: 'off', blockedReason: null, enabledAt: null, lastSuccessAt: null, lastError: null, nextAttemptAt: null, counts: { podcasts: 0, episodes: 0 } },
  defaults: { enabled: false, serverUrl: '', libraryId: '', folderId: '', syncSubscribed: true, syncYoutube: true, syncLocal: false, maxEpisodesToKeep: 0, removeOnDelete: false },
};

export const emailSettings = {
  enabled: false, events: [], smtpHost: '', smtpPort: 587, smtpSecurity: 'starttls', smtpUsername: '',
  smtpPasswordConfigured: false, fromAddress: '', recipients: '',
};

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

// One /patterns row with placeholder text; `over` replaces any field.
export const patternRow = (id: number, over: Record<string, unknown> = {}) => ({
  id, scope: 'global', network_id: null, podcast_id: null, podcast_name: null, dai_platform: null,
  text_template: 'This episode is brought to you by Acme. Visit acme dot com slash show for twenty percent off.',
  intro_variants: '[]', outro_variants: '[]', sponsor: 'Acme', confirmation_count: 5, false_positive_count: 0,
  last_matched_at: '2026-10-01T00:00:00Z', created_at: '2026-09-01T00:00:00Z', created_from_episode_id: null,
  is_active: true, can_split: false, disabled_at: null, disabled_reason: null, created_by: 'auto', source: 'local',
  category: 'sponsor', trust: 'trusted', cleanup_queued: false,
  audio: { state: 'none', available: false, matchCount: 0, meanSimilarity: null }, ...over,
});

// Serves `patterns` on /patterns and the shared stubs on every other route.
export async function mockPatterns(page: Page, patterns: { length: number }) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    const body = p === '/patterns' ? { patterns } : p === '/patterns/stats' ? patternStats(patterns.length) : (sharedStub(p) ?? {});
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}
