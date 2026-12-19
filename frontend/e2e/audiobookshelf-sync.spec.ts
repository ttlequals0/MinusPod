import { test, expect, type Locator, type Page, type Route } from '@playwright/test';
import { settingsFixture } from './fixtures/settings-page';
import { shoot } from './fixtures/shots';
import { capture, expectTargets, noOverflow, openSection as openSettingsSection } from './fixtures/settings-section';
import { sharedStub, processingTimeouts, audiobookshelfSettings, emailSettings, gpodderSettings, syncStatus, youtubeSettings } from './fixtures/stubs';
import { AUDIOBOOKSHELF_DEFAULTS } from '../src/api/audiobookshelfDefaults';

const defaults = AUDIOBOOKSHELF_DEFAULTS;
const idle = {
  state: 'idle', blockedReason: null, enabledAt: new Date(Date.now() - 86_400_000).toISOString(),
  lastSuccessAt: new Date(Date.now() - 120_000).toISOString(), lastError: null, nextAttemptAt: null, counts: { podcasts: 3, episodes: 12 },
};
const configured = {
  ...defaults, enabled: true, serverUrl: 'https://abs.example.com', libraryId: 'lib1', folderId: 'fold1',
  apiKeyConfigured: true, feedAuthEnabled: false, status: idle, defaults,
};
const libraries = { libraries: [
  { id: 'lib1', name: 'Podcasts', folders: [{ id: 'fold1', path: '/podcasts' }] },
  { id: 'lib2', name: 'Shows with a long library name for narrow screens', folders: [{ id: 'fa', path: '/audiobookshelf/shows/archive-one' }, { id: 'fb', path: '/audiobookshelf/shows/archive-two' }] },
] };
const feed = {
  slug: 'example-podcast', title: 'Example Podcast', sourceUrl: 'https://example.com/feed.xml', feedUrl: 'https://example.com/modified.xml',
  feedType: 'subscribed', episodeCount: 3, processingMode: 'standard', audiobookshelfSyncExcluded: false,
};

const idleProvider = { configured: false, source: 'none' };
const providers = {
  cryptoReady: true, anthropic: idleProvider, openai: idleProvider, openrouter: idleProvider, whisper: idleProvider,
  ollama: idleProvider, typesafe: idleProvider, 'systemone-compatible': idleProvider,
};
const systemStatus = {
  status: 'ok', version: '0.0.0-test', uptime: 1, feeds: { total: 1 }, episodes: { total: 0, byStatus: {} }, storage: { usedMb: 0, fileCount: 0 },
  settings: { retentionDays: 30, whisperModel: 'small', whisperDevice: 'cpu', baseUrl: 'https://example.com', baseUrlSource: 'saved' },
  stats: { totalTimeSaved: 0, totalInputTokens: 0, totalOutputTokens: 0, totalLlmCost: 0 },
};
const replacementAudio = { source: 'default', canRevert: false, exists: true, sizeBytes: 44, updatedAt: 1, durationSeconds: 0, channels: 1, sampleRateHz: 8000 };
// Header-only WAV (zero samples) for the replacement-audio player.
const emptyWav = Buffer.from('524946462400000057415645666d74201000000001000100401f0000401f0000010008006461746100000000', 'hex');
const dashboardStats = {
  totalEpisodesProcessed: 0, totalRuns: 0, episodesWithTimeSaved: 0, avgTimeSavedSeconds: 0, minTimeSavedSeconds: 0, maxTimeSavedSeconds: 0,
  totalTimeSavedSeconds: 0, avgAdsRemoved: 0, minAdsRemoved: 0, maxAdsRemoved: 0, totalAdsRemoved: 0, avgCostPerEpisode: 0,
  minCostPerEpisode: 0, maxCostPerEpisode: 0, avgProcessingTimeSeconds: 0, minProcessingTimeSeconds: 0, maxProcessingTimeSeconds: 0,
  avgEpisodeLengthSeconds: 0, minEpisodeLengthSeconds: 0, maxEpisodeLengthSeconds: 0, totalInputTokens: 0, totalOutputTokens: 0,
  totalLlmCost: 0, avgInputTokens: 0, avgOutputTokens: 0, avgAudioCuesDetected: 0, minAudioCuesDetected: 0, maxAudioCuesDetected: 0,
  totalAudioCuesDetected: 0,
};
const onePixelPng = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=', 'base64');
const stubs: Record<string, unknown> = {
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
  '/setup/state': {
    complete: true, baseUrl: { value: 'https://example.com', source: 'saved' },
    encryptionKey: { source: 'env', backupAcknowledged: true }, llmConfigured: false,
  },
  '/settings/providers': providers,
  '/settings/reviewer': { updatePatternsFromReviewerAdjustments: false, minTrimThreshold: 0, parallelAds: 1, parallelAdsDefault: 1 },
  '/settings/retention': { retentionDays: 30, originalRetentionDays: 30, enabled: true, unfetchedRetentionDays: 0, fetchedRetentionGraceDays: 7 },
  '/settings/audio': { keepOriginalAudio: false },
};

interface Opts { libraries?: 'ok' | 'fail' | 'empty'; patches?: Record<string, unknown>[]; }

let failedCalls: string[] = [];
test.beforeEach(() => { failedCalls = []; });
test.afterEach(() => { expect(failedCalls, 'every /api/v1 call the page makes needs a mock').toEqual([]); });

async function mockApi(page: Page, abs: object, opts: Opts = {}) {
  const state: Record<string, unknown> = { ...feed };
  page.on('response', (r) => { if (r.url().includes('/api/v1/') && r.status() >= 400 && !(opts.libraries === 'fail' && r.url().endsWith('/libraries'))) failedCalls.push(`${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`); });
  await page.route('**/api/v1/**', async (route: Route) => {
    const req = route.request();
    const p = new URL(req.url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/settings') body = { ...settingsFixture(), feedAddBackfillCount: { value: 0, isDefault: true } };
    else if (p === '/settings/audiobookshelf') body = abs;
    else if (p === '/settings/audiobookshelf/libraries') {
      if (opts.libraries === 'fail') return route.fulfill({ status: 502, contentType: 'application/json', body: '{"error":"Could not reach the server"}' });
      body = opts.libraries === 'empty' ? { libraries: [] } : libraries;
    } else if (p === '/settings/audiobookshelf/sync') body = { ran: true, ok: true, detail: 'ok', created: 2, pushed: 5, updated: 1, removed: 0 };
    else if (p === '/feeds/example-podcast' && req.method() === 'PATCH') {
      const patch = req.postDataJSON();
      opts.patches?.push(patch);
      Object.assign(state, patch);
      body = state;
    } else if (p === '/feeds/example-podcast') body = state;
    else if (p.endsWith('/subscriber-keys')) body = { keys: [] };
    else if (p === '/settings/whisper-models') body = { models: [] };
    else if (p === '/settings/processing-timeouts') body = processingTimeouts;
    else if (p === '/settings/webhooks') body = { webhooks: [] };
    else if (p === '/auth/tokens') body = { tokens: [] };
    else if (p === '/feeds') body = { feeds: [state], lastRefreshCompletedAt: null };
    else if (p in stubs) body = stubs[p];
    else if (p.endsWith('/problems')) body = { count: 0, threshold: 3, problems: [] };
    if (p === '/feeds/example-podcast/artwork') return route.fulfill({ status: 200, contentType: 'image/png', body: onePixelPng });
    if (p === '/settings/replacement-audio/file') return route.fulfill({ status: 200, contentType: 'audio/wav', body: emptyWav });
    body ??= sharedStub(p);
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

const openSection = (page: Page) => openSettingsSection(page, 'audiobookshelf-sync');

test('off by default', async ({ page }) => {
  await mockApi(page, audiobookshelfSettings);
  const section = await openSection(page);
  await expect(section.getByRole('switch', { name: 'Enable Audiobookshelf sync' })).toHaveAttribute('aria-checked', 'false');
  await expect(section.getByText('Save the server URL and API key first.')).toBeVisible();
  await expect(section.getByRole('button', { name: 'Sync now' })).toBeDisabled();
  expect(await noOverflow(page)).toBe(true);
  await expectTargets(page, section);
  await capture(page, section, 'a-off-top');
  await capture(page, section, 'a-off-bottom', 'Feeds to sync');
});

test('configured and idle with the library loaded', async ({ page }) => {
  await mockApi(page, configured);
  const section = await openSection(page);
  await expect(section.getByLabel('Podcast library')).toHaveValue('lib1');
  await expect(section.getByLabel('Folder', { exact: true })).toHaveCount(0);
  await expect(section.getByText('Last sync 2m ago: 3 podcasts, 12 episodes')).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
  await expectTargets(page, section);
  await capture(page, section, 'b-configured-top');
  await capture(page, section, 'b-configured-bottom', 'Feeds to sync');
});

test('a library with several folders shows the folder select', async ({ page }) => {
  await mockApi(page, configured);
  const section = await openSection(page);
  await section.getByLabel('Podcast library').selectOption('lib2');
  await expect(section.getByLabel('Folder', { exact: true })).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
  await expectTargets(page, section);
  await capture(page, section, 'c-library-folders', 'Library');
});

test('library failure and empty state offer Retry', async ({ page }) => {
  await mockApi(page, configured, { libraries: 'fail' });
  const section = await openSection(page);
  await expect(section.getByText('Could not reach the server')).toBeVisible();
  await expect(section.getByRole('button', { name: 'Retry' })).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
  await expectTargets(page, section);
  await capture(page, section, 'd-library-failed', 'Library');
});

test('blocked by an unset BASE_URL', async ({ page }) => {
  await mockApi(page, { ...configured, status: { ...idle, state: 'blocked', blockedReason: 'base_url_unset', lastSuccessAt: null } });
  const section = await openSection(page);
  await expect(section.getByText(/Set BASE_URL to the public address of this server\./)).toBeVisible();
  await expect(section.getByText('Never synced')).toBeVisible();
  await expect(section.getByRole('button', { name: 'Sync now' })).toBeDisabled();
  expect(await noOverflow(page)).toBe(true);
  await expectTargets(page, section);
  await capture(page, section, 'e-blocked-top');
});

test('last error and plain HTTP warning', async ({ page }) => {
  await mockApi(page, { ...configured, serverUrl: 'http://192.168.1.20:13378', feedAuthEnabled: true, status: { ...idle, state: 'error', lastError: 'token_refused' } });
  const section = await openSection(page);
  await expect(section.getByText('Feed URLs in Audiobookshelf include your feed key. Changing the key updates them.')).toBeVisible();
  await expect(section.getByText('This connection is not encrypted.')).toBeVisible();
  await expect(section.getByTestId('audiobookshelf-status')).toHaveText('Audiobookshelf refused the API key.');
  expect(await noOverflow(page)).toBe(true);
  await expectTargets(page, section);
  await capture(page, section, 'f-error-top');
  await capture(page, section, 'f-error-bottom', 'Feeds to sync');
});

test('Sync now shows a sentence', async ({ page }) => {
  await mockApi(page, configured);
  const section = await openSection(page);
  await section.getByRole('button', { name: 'Sync now' }).click();
  await expect(section.getByText('Synced: 2 podcasts added, 5 episodes sent, 1 podcast updated.')).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
  await expectTargets(page, section);
  await capture(page, section, 'g-synced', 'Synced: 2 podcasts added, 5 episodes sent, 1 podcast updated.');
});

test('changing the server asks for the API key again', async ({ page }) => {
  await mockApi(page, configured);
  const section = await openSection(page);
  await section.getByLabel('Server URL').fill('https://other.example.com');
  await expect(section.getByText('Enter the API key again when changing the server.')).toBeVisible();
  await expect(section.getByRole('button', { name: 'Save' })).toBeDisabled();
  expect(await noOverflow(page)).toBe(true);
  await expectTargets(page, section);
  await capture(page, section, 'h-key-required', 'Server URL');
  await section.getByLabel('API key').fill('k');
  await expect(section.getByRole('button', { name: 'Save' })).toBeEnabled();
});

test('the backfill field sits beside the auto-process window', async ({ page }) => {
  await mockApi(page, audiobookshelfSettings);
  await page.addInitScript(() => localStorage.setItem('settings-section-global-defaults', 'true'));
  await page.goto('settings');
  const field = page.getByLabel('Episodes to process when a feed is added');
  await expect(field).toBeVisible({ timeout: 15_000 });
  await expect(field).toHaveAttribute('min', '0');
  await expect(field).toHaveAttribute('max', '25');
  await expect(page.getByText(/processed regardless of age\. 0 turns it off\./)).toBeVisible();
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  if (coarse) expect((await field.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  expect(await noOverflow(page)).toBe(true);
  await field.evaluate((el) => window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 160, behavior: 'instant' }));
  await page.waitForTimeout(250);
  await shoot(page, `i-backfill-${page.viewportSize()!.width}`);
});

test('the per-feed exclusion switch shows only while the integration is on and saves', async ({ page }) => {
  const patches: Record<string, unknown>[] = [];
  await mockApi(page, configured, { patches });
  await page.goto('feeds/example-podcast?section=settings');
  const toggle = page.getByRole('switch', { name: 'Exclude from sync' });
  await toggle.scrollIntoViewIfNeeded();
  await expect(toggle).toHaveAttribute('aria-checked', 'false');
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  if (coarse) expect((await toggle.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  expect(await noOverflow(page)).toBe(true);
  await page.waitForTimeout(250);
  await shoot(page, `j-feed-switch-${page.viewportSize()!.width}`);
  await toggle.click();
  await expect.poll(() => patches.at(-1)).toMatchObject({ audiobookshelfSyncExcluded: true });
});

test('the per-feed exclusion switch is hidden while the integration is off', async ({ page }) => {
  await mockApi(page, audiobookshelfSettings);
  await page.goto('feeds/example-podcast?section=settings');
  await expect(page.getByText('Chapters from show notes').first()).toBeVisible({ timeout: 15_000 });
  await expect(page.getByRole('switch', { name: 'Exclude from sync' })).toHaveCount(0);
});
