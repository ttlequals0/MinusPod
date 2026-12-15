import { test, expect, type Page, type Route } from '@playwright/test';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { sharedStub, patternStats, sponsorRow, youtubeSettings, gpodderSettings, emailSettings, processingTimeouts } from './fixtures/stubs';
import { mockEpisodeAudio } from './fixtures/audio';

test.skip(!process.env.MINUSPOD_DOC_SHOTS, 'doc screenshots run on demand');

const OUT = path.resolve('..', 'docs', 'screenshots');
const SLUG = 'example-podcast';
const EPISODE_ID = 'a1b2c3d4e5f6';
const DURATION_S = 3600;
const now = Date.now();
const iso = (offsetMs: number) => new Date(now + offsetMs).toISOString();

// Fills every required Settings key from its declared type so the real page renders.
function settingsFixture(): Record<string, unknown> {
  const src = readFileSync(path.resolve('src/api/types.ts'), 'utf8');
  const body = src.slice(src.indexOf('export interface Settings {')).split('\n}\n')[0];
  const fill: Record<string, unknown> = {
    SettingValue: { value: '', isDefault: true },
    SettingValueNumber: { value: 1, isDefault: true },
    SettingValueBoolean: { value: false, isDefault: true },
    SettingValueNumberOrNull: { value: null, isDefault: true },
    boolean: false, string: '', number: 1, 'string | null': null,
    WhisperBackend: 'local', LlmProvider: 'anthropic',
  };
  const out: Record<string, unknown> = {};
  for (const m of body.matchAll(/^ {2}(\w+): (.+?);/gm)) if (m[2] in fill) out[m[1]] = fill[m[2]];
  Object.assign(out, {
    segmentCategoryActions: { value: {}, isDefault: true },
    jitBlockedUserAgents: { value: [], isDefault: true },
    modelPricingOverrides: { value: {}, isDefault: true },
    defaults: {},
  });
  return out;
}
const settings = settingsFixture();

const feed = {
  slug: SLUG, title: 'Example Podcast', sourceUrl: 'https://example.com/rss', feedUrl: `https://example.com/feeds/${SLUG}`,
  feedType: 'subscribed', episodeCount: 1, processedCount: 1, lastRefreshed: iso(-3_600_000), createdAt: iso(-86_400_000 * 9),
};
const description = '<p>In this example episode the hosts walk through the main topic and explain why it matters. They answer a few listener questions near the end. Links to everything mentioned are collected in the show notes below, along with a short reading list for anyone who wants to go deeper on the subject. The hosts also recap the main points from the previous episode, thank the listeners who sent in feedback, and preview what is coming next week, including a guest interview and a deeper look at a few of the questions that did not fit into this one. Chapter markers are included so you can jump straight to the part you care about, and a full transcript is available for anyone who prefers to read along while they listen. Thanks for listening, and see you next time.</p>';
const episode = {
  id: EPISODE_ID, title: 'An example episode', published: iso(-86_400_000), status: 'completed',
  ad_count: 0, processedAt: iso(-80_000_000), description,
  duration: DURATION_S, originalDuration: DURATION_S, newDuration: DURATION_S, timeSaved: 0,
  adMarkers: [], rejectedAdMarkers: [], pendingReviewMarkers: [], keptMarkers: [], corrections: [],
  processedUrl: `/episodes/${SLUG}/${EPISODE_ID}.mp3`,
  chaptersAvailable: true, chaptersUrl: `/episodes/${SLUG}/${EPISODE_ID}/chapters.json`,
  transcriptAvailable: false,
};
const chapters = {
  version: '1.2.0',
  chapters: [
    { startTime: 0, title: 'Introduction' },
    { startTime: 420, title: 'Main topic' },
    { startTime: 2400, title: 'Listener questions' },
  ],
};

async function mockApi(page: Page) {
  await mockEpisodeAudio(page, `**/episodes/${SLUG}/${EPISODE_ID}.mp3`, DURATION_S);
  await page.route('**/chapters.json', (route) => route.fulfill({ contentType: 'application/json', body: JSON.stringify(chapters) }));
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/auth/status') body = { passwordSet: true, authenticated: true };
    else if (p === '/settings') body = settings;
    else if (p === '/feeds') body = { feeds: [feed], lastRefreshCompletedAt: null };
    else if (p === `/feeds/${SLUG}`) body = feed;
    else if (p === `/feeds/${SLUG}/episodes`) body = { episodes: [episode], total: 1, limit: 50, offset: 0 };
    else if (p === `/feeds/${SLUG}/episodes/${EPISODE_ID}`) body = episode;
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

const SHOTS = [
  { name: 'desktop', width: 1280, height: 900, mobile: false },
  { name: 'mobile', width: 390, height: 844, mobile: true },
];

for (const s of SHOTS) {
  test.describe(`doc screenshot ${s.name}`, () => {
    test.use({ viewport: { width: s.width, height: s.height }, hasTouch: s.mobile, isMobile: s.mobile, colorScheme: 'dark' });

    test('episode detail', async ({ page }) => {
      await page.addInitScript(() => localStorage.setItem('theme', 'dark'));
      await mockApi(page);
      await page.goto(`feeds/${SLUG}/episodes/${EPISODE_ID}`);
      const player = page.getByRole('group', { name: 'Episode player' });
      await expect(player).toBeVisible({ timeout: 15_000 });
      await expect(player.getByText('Introduction')).toBeVisible();
      await expect(page.getByRole('button', { name: 'Show more' })).toBeVisible();
      await player.getByRole('button', { name: 'Play', exact: true }).click();
      await expect(player.getByRole('button', { name: 'Pause' })).toBeVisible();
      await player.getByRole('button', { name: 'Next chapter' }).click();
      await expect(player.getByText('Main topic')).toBeVisible();
      await expect(player.getByText(/^7:0\d$/)).toBeVisible();
      await page.mouse.move(0, 0);
      await page.waitForTimeout(400);
      await page.screenshot({ path: path.join(OUT, `episode-detail-${s.name}.png`), fullPage: false });
    });
  });
}

// Neutral placeholder catalog for the Patterns and Sponsors shots.
const SPONSOR_NAMES: Array<[string, string[], string | null]> = [
  ['Acme', ['Acme Co', 'Acme Corp'], 'Software'], ['Example Co', [], null], ['Globex', ['Globex Corporation'], 'Finance'],
  ['Initech', [], 'Software'], ['Umbrella Foods', ['Umbrella'], 'Food'], ['Widgetco', ['Widget Co'], 'Consumer goods'],
  ['Hooli', [], null], ['Stark Supply', [], 'Consumer goods'], ['Wayne Telecom', ['Wayne'], 'Telecom'],
];
const PATTERN_SPONSORS = ['Acme', 'Globex', 'Initech', 'Widgetco', 'Umbrella Foods', 'Hooli', 'Example Co', 'Stark Supply'];
const SHOW_NAMES = ['The Daily Tech Show', 'Example Podcast', 'The Daily Tech Show', 'Example Podcast'];
const pattern = (i: number) => ({
  id: 2340 - i, scope: i % 4 === 3 ? 'global' : 'podcast', network_id: null, podcast_id: i % 4 === 3 ? null : `p${i % 2}`,
  podcast_name: i % 4 === 3 ? null : SHOW_NAMES[i % 4], dai_platform: null,
  text_template: `This episode is brought to you by ${PATTERN_SPONSORS[i]}. Visit example.com slash show for twenty percent off.`,
  intro_variants: '[]', outro_variants: '[]', sponsor: PATTERN_SPONSORS[i], confirmation_count: i % 3, false_positive_count: 0,
  last_matched_at: i % 3 === 0 ? null : iso(-86_400_000 * (i + 1)), created_at: iso(-86_400_000 * (i + 2)), created_from_episode_id: null,
  is_active: true, can_split: false, disabled_at: null, disabled_reason: null, created_by: 'auto', source: i === 1 ? 'sponsorblock' : 'local', category: 'sponsor',
  trust: 'trusted', cleanup_queued: false,
  audio: i % 3 === 0 ? { state: 'none', available: false, matchCount: 0, meanSimilarity: null } : { state: 'active', available: true, matchCount: i, meanSimilarity: 0.95 },
});

async function mockCatalog(page: Page) {
  await mockApi(page);
  const patterns = PATTERN_SPONSORS.map((_, i) => pattern(i));
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/sponsors') body = { sponsors: SPONSOR_NAMES.map(([n, a, c], i) => sponsorRow(i + 1, n, a, c)) };
    else if (p === '/patterns') body = { patterns };
    else if (p === '/patterns/stats') body = { ...patternStats(patterns.length), by_scope: { global: 2, podcast: 6 } };
    else if (p === '/patterns/corrections/unresolved') body = { corrections: [], total: 0 };
    else if (p === '/community-patterns/sync-status' || p === '/settings/community-sync') {
      body = {
        consent: 'contribute', consentPromptMoved: false, enabled: true, serverUrl: 'https://patterns.example.com', frequency: 'daily',
        nextSyncAt: iso(86_400_000), lastRun: iso(-3_600_000), lastSuccessAt: iso(-3_600_000), lastChanged: 4, lastError: null,
        lastSummary: null, cursor: 5, categories: ['sponsor'], categoryBreakdown: { sponsor: 3 }, instanceIdSet: true,
        publicSubmitterId: 'ab'.repeat(32), cryptoReady: true, serverContract: null, writesPaused: null, running: false,
        communityPatternsMatchingEnabled: true, communitySnapshotsKeep: 3,
      };
    } else body = sharedStub(p);
    if (body === undefined) return route.fallback();
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

for (const s of SHOTS) {
  test.describe(`doc screenshot patterns and sponsors ${s.name}`, () => {
    test.use({ viewport: { width: s.width, height: s.height }, hasTouch: s.mobile, isMobile: s.mobile, colorScheme: 'dark' });

    test('patterns', async ({ page }) => {
      await page.addInitScript(() => { localStorage.setItem('theme', 'dark'); localStorage.setItem('themeId', 'ayu'); });
      await mockCatalog(page);
      await page.goto('patterns');
      await expect(page.getByText('Total', { exact: true }).locator('visible=true').first()).toBeVisible({ timeout: 15_000 });
      if (!s.mobile) await expect(page.getByText('The Daily Tech Show').locator('visible=true').first()).toBeVisible();
      await page.mouse.move(0, 0);
      await page.waitForTimeout(400);
      await page.screenshot({ path: path.join(OUT, `patterns-${s.name}.png`), fullPage: false });
    });

    test('sponsors', async ({ page }) => {
      await page.addInitScript(() => { localStorage.setItem('theme', 'dark'); localStorage.setItem('themeId', 'ayu'); });
      await mockCatalog(page);
      await page.goto('patterns?tab=sponsors');
      await expect(page.getByText('Widgetco', { exact: true }).locator('visible=true').first()).toBeVisible({ timeout: 15_000 });
      await page.mouse.move(0, 0);
      await page.waitForTimeout(400);
      await page.screenshot({ path: path.join(OUT, `sponsors-${s.name}.png`), fullPage: false });
    });
  });
}

// Settings and Stats: placeholder data only; routes the page does not need answer an empty body.
async function mockPages(page: Page) {
  await mockApi(page);
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown = sharedStub(p);
    if (p === '/settings') body = { ...settings, llmEnabled: true };
    else if (p === '/settings/youtube') body = { ...youtubeSettings, enabled: true, sbVoteEnabled: true, sbRecheckEnabled: true };
    else if (p === '/system/status') {
      body = {
        status: 'ok', version: '2.0.0', uptime: 86_400, feeds: { total: 1 }, episodes: { total: 1, byStatus: { processed: 1 } },
        storage: { usedMb: 512, fileCount: 12 },
        settings: { retentionDays: 30, whisperModel: 'small', whisperDevice: 'cpu', baseUrl: 'https://example.com' },
        stats: { totalTimeSaved: 3600, totalInputTokens: 120000, totalOutputTokens: 8000, totalLlmCost: 0.42 },
      };
    } else if (p === '/settings/gpodder') body = gpodderSettings;
    else if (p === '/settings/email') body = emailSettings;
    else if (p === '/settings/processing-timeouts') body = processingTimeouts;
    else if (p === '/stats/adsieve') {
      body = {
        consent: 'contribute', enabled: true, contributing: true, adsCut: 84, secondsSaved: 5280, patternMatchedAds: 210,
        topSponsors: [{ sponsor: 'Acme', ads: 31 }, { sponsor: 'Globex', ads: 22 }, { sponsor: 'Initech', ads: 15 }, { sponsor: 'Widgetco', ads: 9 }],
        patternsHeld: 1420, patternsByCategory: [{ category: 'sponsor', patterns: 1080 }, { category: 'intro', patterns: 210 }, { category: 'outro', patterns: 90 }, { category: 'cross_promo', patterns: 40 }],
        patternsMatched: 164, patternsNeverMatched: 1256, upvotesSent: 19, downvotesSent: 3,
        downvoteReasons: [{ reason: 'not_an_ad', votes: 2 }, { reason: 'wrong_sponsor', votes: 1 }],
        contributed: { created: 6, variant: 3, duplicate: 4, rejected: 1 }, protectedPatterns: 8, editedPatterns: 3, removedAfterKeeping: 1,
        since: iso(-86_400_000 * 30),
      };
    } else if (p === '/community-patterns/network-stats') {
      body = {
        status: 'ok', fetchedAt: iso(-1_800_000),
        stats: {
          patterns: 12450, byTier: { all: 8900, network: 3100, ad_platform: 450 },
          byCategory: { sponsor: 10200, intro: 1400, outro: 550, cross_promo: 300 },
          sponsors: 812, shows: 640, activeUsers: 120,
          addedPerDay: Array.from({ length: 7 }, (_, i) => ({
            date: new Date(now - (6 - i) * 86_400_000).toISOString().slice(0, 10),
            patterns: [14, 9, 22, 11, 18, 15, 24][i],
          })),
          latestChange: { seq: 142, at: iso(-3_600_000) }, serverVersion: '0.7.0', contractVersion: '0.19.0',
        },
      };
    } else if (p === '/stats/downloads') {
      body = {
        enabled: true, retentionDays: 90,
        totals: { downloads: 128, requests: 164, uniqueClients: 9, uniqueEpisodes: 14 },
        bySubscriber: [
          { subscriberKeyId: 'k1', label: 'Living room', feedSlug: SLUG, feedTitle: 'Example Podcast', revoked: false, downloads: 61, requests: 80, distinctIps: 2, lastSeenAt: iso(-3_600_000) },
          { subscriberKeyId: null, label: null, feedSlug: null, feedTitle: null, revoked: false, downloads: 67, requests: 84, distinctIps: 7, lastSeenAt: iso(-7_200_000) },
        ],
        byPodcast: [{ slug: SLUG, title: 'Example Podcast', downloads: 128, requests: 164, uniqueClients: 9 }],
        byClient: [{ client: 'AntennaPod', downloads: 70, requests: 90 }, { client: 'Overcast', downloads: 58, requests: 74 }],
        byBlockedClient: [],
        byDay: [-4, -3, -2, -1, 0].map((d, i) => ({ date: new Date(now + d * 86_400_000).toISOString().slice(0, 10), downloads: 12 + i * 6 })),
      };
    } else if (p === '/stats/sponsorblock') {
      body = {
        votingEnabled: true, voteBlockReason: null, hasData: true, episodesWithMarks: 12, segmentsUsed: 31, secondsRemoved: 2460,
        segmentsByCategory: [{ category: 'sponsor', segments: 22, seconds: 1800 }, { category: 'self_promo', segments: 9, seconds: 660 }],
        episodesWaiting: 1, episodesWatching: 2, episodesExhausted: 0,
        submissions: { submitted: 3, duplicate: 1, failed: 0 }, votes: { up: 14, down: 2, failed: 0 },
      };
    }
    if (body === undefined) return route.fallback();
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

for (const s of SHOTS) {
  test.describe(`doc screenshot settings and stats ${s.name}`, () => {
    test.use({ viewport: { width: s.width, height: s.height }, hasTouch: s.mobile, isMobile: s.mobile, colorScheme: 'dark' });

    test('settings', async ({ page }) => {
      await page.addInitScript(() => { localStorage.setItem('theme', 'dark'); localStorage.setItem('themeId', 'ayu'); });
      await mockPages(page);
      await page.goto('settings');
      await expect(page.getByRole('heading', { name: /settings/i }).first()).toBeVisible({ timeout: 15_000 });
      await page.mouse.move(0, 0);
      await page.waitForTimeout(600);
      await page.screenshot({ path: path.join(OUT, `settings-${s.name}.png`), fullPage: false });
    });

    test('stats', async ({ page }) => {
      await page.addInitScript(() => { localStorage.setItem('theme', 'dark'); localStorage.setItem('themeId', 'ayu'); });
      await mockPages(page);
      await page.goto('stats');
      await expect(page.getByRole('heading', { name: 'SponsorBlock', exact: true })).toBeVisible({ timeout: 15_000 });
      await page.getByRole('heading', { name: 'SponsorBlock', exact: true }).scrollIntoViewIfNeeded();
      await page.mouse.move(0, 0);
      await page.waitForTimeout(600);
      await page.screenshot({ path: path.join(OUT, `stats-${s.name}.png`), fullPage: false });
    });
  });
}
