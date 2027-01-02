import type { Page, Route } from '@playwright/test';
import { AUDIOBOOKSHELF_OFF } from '../../src/api/audiobookshelfDefaults';
import { culvertOff, type SetupState } from './setup-api';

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
    case '/settings/culvert': return culvertOff;
    case '/settings/media-address': return { mediaAddress: { value: null, source: 'none' }, sendFeedKeys: false };
    case '/status': return { currentJob: null, queueLength: 0, queuedEpisodes: [], feedRefreshes: [], lastUpdated: 1 };
    default: return undefined;
  }
}

// A subscribed feed as GET /feeds and GET /feeds/{slug} return it; placeholder data only.
export const exampleFeed = (over: Record<string, unknown> = {}) => ({
  slug: 'example-podcast', title: 'Example Podcast', sourceUrl: 'https://example.com/rss',
  feedUrl: 'https://example.com/feeds/example-podcast', feedType: 'subscribed', processingMode: 'standard', directModeAllowed: true,
  episodeCount: 3, processedCount: 1, followerCount: 0, lastRefreshed: '2026-12-01T00:00:00Z', createdAt: '2026-11-01T00:00:00Z',
  ...over,
});

export const processingTimeouts = { softTimeoutSeconds: 3600, hardTimeoutSeconds: 7200, defaults: { softTimeoutSeconds: 3600, hardTimeoutSeconds: 7200 }, limits: { softMin: 300, hardMax: 86400 } };

export const youtubeSettings = {
  enabled: false, apiKeyConfigured: false, sbSubmitEnabled: false, sbVoteEnabled: false, sbRecheckEnabled: true, earlyPatternPass: true, processDelayMinutes: 0, sbProbeAttempts: 6, sbProbeIntervalMinutes: 30,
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

export const audiobookshelfSettings = AUDIOBOOKSHELF_OFF;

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

// Bodies for the Settings page specs that mock every call it makes.
const idleProvider = { configured: false, source: 'none' };
export const providers = {
  cryptoReady: true, anthropic: idleProvider, openai: idleProvider, openrouter: idleProvider, whisper: idleProvider,
  ollama: idleProvider, typesafe: idleProvider, 'systemone-compatible': idleProvider,
};
export const systemStatus = {
  status: 'ok', version: '0.0.0-test', uptime: 1, feeds: { total: 1 }, episodes: { total: 0, byStatus: {} }, storage: { usedMb: 0, fileCount: 0 },
  settings: { retentionDays: 30, whisperModel: 'small', whisperDevice: 'cpu', baseUrl: 'https://example.com', baseUrlSource: 'saved' },
  stats: { totalTimeSaved: 0, totalInputTokens: 0, totalOutputTokens: 0, totalLlmCost: 0 },
};
export const replacementAudio = { source: 'default', canRevert: false, exists: true, sizeBytes: 44, updatedAt: 1, durationSeconds: 0, channels: 1, sampleRateHz: 8000 };
// Header-only WAV (zero samples) for the replacement-audio player.
export const emptyWav = Buffer.from('524946462400000057415645666d74201000000001000100401f0000401f0000010008006461746100000000', 'hex');
export const dashboardStats = {
  totalEpisodesProcessed: 0, totalRuns: 0, episodesWithTimeSaved: 0, avgTimeSavedSeconds: 0, minTimeSavedSeconds: 0, maxTimeSavedSeconds: 0,
  totalTimeSavedSeconds: 0, avgAdsRemoved: 0, minAdsRemoved: 0, maxAdsRemoved: 0, totalAdsRemoved: 0, avgCostPerEpisode: 0,
  minCostPerEpisode: 0, maxCostPerEpisode: 0, avgProcessingTimeSeconds: 0, minProcessingTimeSeconds: 0, maxProcessingTimeSeconds: 0,
  avgEpisodeLengthSeconds: 0, minEpisodeLengthSeconds: 0, maxEpisodeLengthSeconds: 0, totalInputTokens: 0, totalOutputTokens: 0,
  totalLlmCost: 0, avgInputTokens: 0, avgOutputTokens: 0, avgAudioCuesDetected: 0, minAudioCuesDetected: 0, maxAudioCuesDetected: 0,
  totalAudioCuesDetected: 0,
};
export const onePixelPng = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=', 'base64');
const setupState: SetupState = {
  complete: true, baseUrl: { value: 'https://example.com', source: 'saved' },
  encryptionKey: { source: 'env', backupAcknowledged: true }, llmConfigured: false,
};

export const settingsPageStubs: Record<string, unknown> = {
  '/settings/preferences': { preferences: {} },
  '/stats/dashboard': dashboardStats,
  '/episodes/pending-recuts': { count: 0, episodes: [] },
  '/feeds/example-podcast/episodes': { episodes: [], total: 0 },
  '/feeds/example-podcast/cue-templates': [],
  '/settings/update-check': { enabled: true, channel: 'stable' },
  '/settings/community-sync': syncStatus('contribute'),
  '/community-patterns/sync-status': syncStatus('contribute'),
  '/changelog': { current: '0.0.0-test', sections: [] },
  '/community-patterns/snapshots': { snapshots: [] },
  '/health': { status: 'ok', version: '0.0.0-test' },
  '/system/updates': { current: { version: '0.0.0-test' }, stable: null, edge: null, channel: 'stable', updateAvailable: false },
  '/system/status': systemStatus,
  '/settings/youtube': youtubeSettings,
  '/settings/gpodder': gpodderSettings,
  '/settings/notifications/email': emailSettings,
  '/settings/notifications/timezone': { timezone: 'UTC' },
  '/settings/replacement-audio': replacementAudio,
  '/settings/db-backup': {
    enabled: false, cron: '0 3 * * *', dest: '', effectiveDest: '/app/data/backups', destWritable: true, destError: null,
    keepCount: 7, lastRun: null, lastError: null, lastSummary: null,
  },
  '/setup/state': setupState,
  '/settings/providers': providers,
  '/settings/reviewer': { updatePatternsFromReviewerAdjustments: false, minTrimThreshold: 0, parallelAds: 1, parallelAdsDefault: 1 },
  '/settings/retention': { retentionDays: 30, originalRetentionDays: 30, enabled: true, unfetchedRetentionDays: 0, fetchedRetentionGraceDays: 7 },
  '/settings/audio': { keepOriginalAudio: false },
};
