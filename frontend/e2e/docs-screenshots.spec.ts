import { test, expect, type Page, type Route } from '@playwright/test';
import { readFileSync, existsSync } from 'node:fs';
import path from 'node:path';
import { sharedStub, patternStats, sponsorRow, syncStatus, youtubeSettings, gpodderSettings, audiobookshelfSettings, emailSettings, processingTimeouts } from './fixtures/stubs';
import { mockEpisodeAudio } from './fixtures/audio';

// MINUSPOD_DOC_SHOTS=1 runs this spec; optional MINUSPOD_DOC_ARTWORK=<dir with shows.json and images> gives the dashboard shots real titles and covers.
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
  // Registered last so it wins over the catch-all above.
  await page.route('**/api/v1/feeds/*/episodes/*/chapters', (route) => route.fulfill({ contentType: 'application/json', body: JSON.stringify(chapters) }));
}

const SHOTS = [
  { name: 'desktop', width: 1280, height: 900, mobile: false },
  { name: 'mobile', width: 390, height: 844, mobile: true },
];

for (const s of SHOTS) {
  test.describe(`doc screenshot ${s.name}`, () => {
    test.use({ viewport: { width: s.width, height: s.height }, hasTouch: s.mobile, isMobile: s.mobile, colorScheme: 'dark' });

    test('episode detail', async ({ page }) => {
      await page.addInitScript(() => { localStorage.setItem('theme', 'dark'); localStorage.setItem('themeId', 'ayu'); });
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
    else if (p === '/settings/youtube') body = { ...youtubeSettings, enabled: true, sbVoteEnabled: true, sbRecheckEnabled: true, earlyPatternPass: true };
    else if (p === '/system/status') {
      body = {
        status: 'ok', version: '2.0.0', uptime: 86_400, feeds: { total: 1 }, episodes: { total: 1, byStatus: { processed: 1 } },
        storage: { usedMb: 512, fileCount: 12 },
        settings: { retentionDays: 30, whisperModel: 'small', whisperDevice: 'cpu', baseUrl: 'https://example.com' },
        stats: { totalTimeSaved: 3600, totalInputTokens: 120000, totalOutputTokens: 8000, totalLlmCost: 0.42 },
      };
    } else if (p === '/settings/gpodder') body = gpodderSettings;
    else if (p === '/settings/audiobookshelf') body = audiobookshelfSettings;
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

// Placeholder library for the dashboard, feed, queue, history and detections shots.
const SHOWS: Array<[string, string, string]> = [
  ['example-podcast', 'Example Podcast', '#e0a030'], ['weekend-gardening', 'Weekend Gardening', '#3f9b5a'],
  ['retro-game-hour', 'Retro Game Hour', '#c2453d'], ['night-sky-notes', 'Night Sky Notes', '#4a6fc4'],
  ['money-basics', 'Money Basics', '#8a5cc2'], ['history-in-ten', 'History in Ten', '#c27a3d'],
  ['trail-talk', 'Trail Talk', '#2f8f9b'], ['code-cafe', 'Code Cafe', '#b24a8a'], ['kitchen-notes', 'Kitchen Notes', '#7a8f2f'],
];
const showFeed = ([slug, title]: [string, string, string], i: number) => ({
  slug, title, sourceUrl: `https://example.com/${slug}/rss`, feedUrl: `https://your-server:8000/feeds/${slug}`, feedType: 'subscribed',
  description: `${title} is a placeholder show used to illustrate the interface. New episodes arrive every week.`,
  artworkUrl: `/api/v1/feeds/${slug}/artwork`, hasArtwork: true, episodeCount: 240 - i * 23, processedCount: 40 - i * 3,
  statusCounts: { discovered: 190 - i * 20, pending: i % 3, processing: 0, completed: 40 - i * 3, failed: 0, permanently_failed: 0, deferred: 0 },
  lastRefreshed: iso(-3_600_000 * (i + 1)), nextRefreshAt: iso(3_600_000), refreshIntervalSeconds: 3600, refreshIntervalReason: 'default',
  lastPodpingAt: null, podpingCoverage: null, createdAt: iso(-86_400_000 * 60), lastEpisodeDate: iso(-86_400_000 * (i + 1)),
});
const SHOW_FEEDS = SHOWS.map(showFeed);
// Optional local folder of show titles and covers for the dashboard shots; never checked in.
function loadRealShows(): Array<{ title: string; file: string; type: string }> | null {
  const dir = process.env.MINUSPOD_DOC_ARTWORK;
  if (!dir || !existsSync(path.join(dir, 'shows.json'))) return null;
  const list = JSON.parse(readFileSync(path.join(dir, 'shows.json'), 'utf8')) as Array<{ title: string; image: string }>;
  return list.map((x) => ({ title: x.title, file: path.join(dir, x.image), type: x.image.endsWith('.png') ? 'image/png' : 'image/jpeg' }));
}
const REAL_SHOWS = loadRealShows();
const REAL_FEEDS = REAL_SHOWS?.map((r, i) => showFeed([`example-podcast-${i + 1}`, r.title, ''], i));
const artSvg = (title: string, color: string) =>
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256"><rect width="256" height="256" fill="${color}"/><circle cx="128" cy="104" r="52" fill="#ffffff" fill-opacity="0.25"/><text x="128" y="216" font-family="sans-serif" font-size="30" font-weight="700" text-anchor="middle" fill="#fff">${title.split(' ').map((w) => w[0]).join('')}</text></svg>`;

const HIST_TITLES = ['Choosing the right soil', 'Why the Moon looks bigger', 'A beginner guide to index funds', 'The first transatlantic cable',
  'Packing light for a long trail', 'Refactoring without fear', 'Slow cooker basics', 'Hidden gems of the 16-bit era'];
const historyRow = (i: number) => {
  const [slug, title] = SHOWS[i % SHOWS.length];
  return {
    id: 900 - i, podcastId: i % SHOWS.length + 1, podcastSlug: slug, podcastTitle: title, episodeId: `e${i}c3d4e5f6a1`.slice(0, 12),
    episodeTitle: HIST_TITLES[i % HIST_TITLES.length], processedAt: iso(-3_600_000 * (3 + i * 5)), processingDurationSeconds: 95 + i * 31,
    status: 'completed', mode: 'standard', adsDetected: [4, 3, 2, 0, 4, 1, 2, 3][i % 8], reprocessNumber: i % 4 === 1 ? 2 : 0,
    inputTokens: 90_000 + i * 4000, outputTokens: 9000, llmCost: 0.05 + (i % 5) * 0.03, downloadedDuration: 1500 + i * 420, appVersion: '2.104.24',
  };
};

const detection = (i: number) => {
  const [slug, title] = SHOWS[i % 3];
  const category = ['sponsor', 'sponsor', 'cross_promo', 'sponsor', 'intro'][i % 5];
  return {
    feedSlug: slug, feedTitle: title, episodeId: `d${i}c3d4e5f6a1`.slice(0, 12), episodeTitle: HIST_TITLES[i % HIST_TITLES.length],
    publishDate: iso(-86_400_000 * (i + 1)), hasOriginalAudio: true, processedUrl: `/episodes/${slug}/d${i}.mp3`,
    start: 1200 + i * 130, end: 1200 + i * 130 + 62 + i * 3, confidence: 0.97 - (i % 4) * 0.02, sponsor: ['Acme', 'Globex', 'Initech', 'Widgetco'][i % 4],
    reason: 'Sponsor read with a promo code', patternId: null, detectionStage: i % 2 ? 'llm' : 'fingerprint', category, actionApplied: 'cut',
    reviewerVerdict: null, reviewerOriginalStart: null, reviewerOriginalEnd: null, reviewerMoved: false, holdReason: null,
    episodeDuration: 3600, status: 'accepted', resolution: 'unresolved',
  };
};

// Deterministic speech-like waveform: a slow envelope under pseudo-random bursts.
const peak = (i: number) => {
  const r = Math.abs(Math.sin(i * 12.9898) * 43758.5453) % 1;
  return Math.round((0.18 + 0.5 * Math.abs(Math.sin(i / 37)) * (0.55 + 0.45 * r)) * 1000) / 1000;
};
const cueTemplate = (id: number, label: string, cueType: string, extra: Record<string, unknown> = {}) => ({
  id, podcastId: 1, label, cueType, sourceEpisodeId: EPISODE_ID, sourceOffsetS: 1000 + id * 400, durationS: 1.4 + id * 3, sampleRate: 16000, nCoeffs: 13,
  scope: 'podcast', networkId: null, enabled: true, removeWithAd: cueType === 'ad_break_boundary', cutMatches: null, createdAt: iso(-86_400_000 * 20),
  createdBy: 'user', owned: true, hasAudio: true, scoreThreshold: null, lastMatchAt: iso(-86_400_000 * id), matchedEpisodes: 9 - id, quiet: false, ...extra,
});
const CUE_TEMPLATES = [
  cueTemplate(1, 'show outro', 'show_outro', { quiet: true, lastMatchAt: iso(-86_400_000 * 30) }),
  cueTemplate(2, 'show intro', 'show_intro'),
  cueTemplate(3, 'ad-break boundary', 'ad_break_boundary', { scope: 'network', networkId: 'example-network' }),
];
const CUE_ADVISORY = { total: 118, snapped: 52, paired: 0, unused: 66, confirmed: 31, rejected: 2, pending: 85, avgScore: 0.93, minScore: 0.75, maxScore: 1, confirmRate: 0.94 };
const cueDet = (id: number, startS: number, endS: number, cueType: string, over: Record<string, unknown> = {}) => ({
  id, template_id: 3, label: null, cue_type: cueType, role: null, source: 'template', start_s: startS, end_s: endS, match_score: 1, confidence: 1,
  outcome: 'snap', verdict: 'pending', edge_distance_s: 0.2, unused_reason: null, ...over,
});
const phase = (phaseKey: string, model: string, inputTokens: number, outputTokens: number, costUsd: string) => ({
  phaseKey, invokingPass: 1, provider: 'Anthropic', configuredModel: model, returnedModel: model, inputTokens, outputTokens,
  cacheReadTokens: 0, cacheWriteTokens: 0, reasoningTokens: 0, costUsd, costSource: 'provider_reported' as const,
});
const run = (runNumber: number, daysAgo: number) => ({
  runNumber, processedAt: iso(-86_400_000 * daysAgo), appVersion: '2.104.24', status: 'completed', adsDetected: 4, processingDurationSeconds: 150 + runNumber * 12,
  errorMessage: null, inputTokens: 252_400, outputTokens: 34_500, llmCost: 0.1606, hasLog: true,
  stats: {
    mode: 'standard', downloadedDuration: 2700, transcriptSegments: 640, windows: { total: 7, failed: 0 }, verificationWindows: { total: 3, failed: 0 },
    stageHits: { fingerprint: 6, textPattern: 6, differential: 0, transcriptDifferential: 0, llm: 4 }, detected: 4, markers: { cut: 4, held: 1, notCut: 1 },
    verificationAdsCut: 0, secondsRemoved: 458, sourceSecondsRemoved: 462, replacementSecondsAdded: 4,
    timings: { downloadSeconds: 12, transcriptionSeconds: 61, detectionSeconds: 44, refineValidateSeconds: 3, cutSeconds: 9, verificationSeconds: 21, chaptersSeconds: 6, finalizeSeconds: 2, ffmpegSeconds: 14 },
  },
  phases: [phase('detection', 'example-model-small', 141_600, 18_800, '0.0059'), phase('review', 'example-model-large', 30_200, 358, '0.1279'),
    phase('verification', 'example-model-small', 68_800, 15_300, '0.0029'), phase('chapters', 'example-model-medium', 11_800, 32, '0.0239')],
  breakdownAvailable: true,
});
const fullEpisode = {
  ...episode, title: 'Choosing the right soil', status: 'completed', ad_count: 2, hasOriginalAudio: true, transcriptAvailable: true, chaptersAvailable: false,
  adMarkers: [
    { start: 1210, end: 1272, confidence: 0.97, sponsor: 'Acme', reason: 'Sponsor read with a promo code', detection_stage: 'fingerprint' },
    { start: 2410, end: 2478, confidence: 0.95, sponsor: 'Globex', reason: 'Sponsor read with a promo code', detection_stage: 'llm' },
  ],
  processingRuns: [run(3, 1), run(2, 4), run(1, 9)],
  cueDetections: [
    cueDet(1, 120, 121, 'ad_break_boundary'), cueDet(2, 122, 131, 'show_intro', { role: 'non_ad', outcome: 'none', match_score: 0.9 }),
    cueDet(3, 1398, 1399, 'ad_break_boundary', { outcome: 'pair', match_score: 0.99 }), cueDet(4, 1510, 1511, 'ad_break_boundary'),
    cueDet(5, 2059, 2061, 'ad_break_boundary', { outcome: 'pair', match_score: 0.99 }), cueDet(6, 2125, 2126, 'ad_break_boundary'),
    cueDet(7, 2632, 2652, 'show_outro', { outcome: 'below_threshold', match_score: 0.6, role: 'non_ad' }), cueDet(8, 2652, 2653, 'ad_break_boundary', { match_score: 0.99 }),
  ],
};

const DASH_STATS = {
  totalEpisodesProcessed: 40, totalRuns: 46, episodesWithTimeSaved: 38, avgTimeSavedSeconds: 330, minTimeSavedSeconds: 0, maxTimeSavedSeconds: 900,
  totalTimeSavedSeconds: 12_540, avgAdsRemoved: 3, minAdsRemoved: 0, maxAdsRemoved: 6, totalAdsRemoved: 118, avgCostPerEpisode: 0.06,
  minCostPerEpisode: 0.01, maxCostPerEpisode: 0.19, avgProcessingTimeSeconds: 148, minProcessingTimeSeconds: 60, maxProcessingTimeSeconds: 420,
  avgEpisodeLengthSeconds: 2400, minEpisodeLengthSeconds: 900, maxEpisodeLengthSeconds: 5400, totalInputTokens: 3_600_000, totalOutputTokens: 380_000,
  totalLlmCost: 2.41, avgInputTokens: 90_000, avgOutputTokens: 9500, avgAudioCuesDetected: 0, minAudioCuesDetected: 0, maxAudioCuesDetected: 0, totalAudioCuesDetected: 0,
};

async function mockLibrary(page: Page, busy = false, real = false) {
  const realOn = real && !!REAL_FEEDS;
  await mockEpisodeAudio(page, ['**/original.mp3', `**/episodes/${SLUG}/*.mp3`, '**/episodes/*/*.mp3'], DURATION_S);
  await page.route('**/api/v1/**', async (route: Route) => {
    const u = new URL(route.request().url());
    const p = u.pathname.replace(/^.*\/api\/v1/, '');
    if (/\.mp3$/.test(p)) return route.fallback();
    const art = p.match(/^\/feeds\/([^/]+)\/artwork$/);
    if (art && realOn) {
      const r = REAL_SHOWS![Number(art[1].replace('example-podcast-', '')) - 1];
      if (r) return route.fulfill({ contentType: r.type, body: readFileSync(r.file) });
    }
    if (art) {
      const show = SHOWS.find((x) => x[0] === art[1]) ?? SHOWS[0];
      return route.fulfill({ contentType: 'image/svg+xml', body: artSvg(show[1], show[2]) });
    }
    let body: unknown = sharedStub(p);
    if (p === '/stats/dashboard') body = DASH_STATS;
    else if (p === '/feeds') body = { feeds: realOn ? REAL_FEEDS : SHOW_FEEDS, lastRefreshCompletedAt: iso(-1_800_000), total: SHOW_FEEDS.length, totalPages: 1, page: 1, limit: 100 };
    else if (p === '/feeds/problems') body = { problems: [] };
    else if (SHOWS.some(([s]) => p === `/feeds/${s}`)) body = SHOW_FEEDS.find((f) => p === `/feeds/${f.slug}`);
    else if (p === `/feeds/${SLUG}/episodes`) body = { episodes: feedEpisodes(), total: 240, limit: 50, offset: 0 };
    else if (p === '/history') body = { history: Array.from({ length: 12 }, (_, i) => historyRow(i)), total: 312, page: 1, limit: 25, totalPages: 13 };
    else if (p === '/history/stats') body = { totalProcessed: 312, completedCount: 301, failedCount: 11, totalAdsDetected: 742, avgProcessingTimeSeconds: 148, totalProcessingTime: 46_176, totalInputTokens: 28_000_000, totalOutputTokens: 2_900_000, totalLlmCost: 18.42 };
    else if (p === '/detections') {
      body = {
        detections: Array.from({ length: 8 }, (_, i) => detection(i)), total: 312, page: 1, totalPages: 13, limit: 25,
        counts: { total: 312, needsReview: 6, pending: 6, rejected: 12, accepted: 294, confirmed: 40, dismissed: 3, pendingByHoldReason: {} },
        cutSummary: { count: 294, durationSeconds: 18_960, byCategory: { sponsor: 210, intro: 30, cross_promo: 24, outro: 20, self_promo: 10 }, distinctSponsors: 41, distinctPodcasts: 9 },
      };
    } else if (p === '/status') body = busy ? librarySettings.status : sharedStub('/status');
    else if (p === '/settings') body = { ...settings, llmEnabled: true, audioCueCaptureMinSeconds: { value: 0.2, isDefault: true }, audioCueCaptureMaxSeconds: { value: 10, isDefault: true } };
    else if (/\/cue-candidates$/.test(p)) body = { episodeId: EPISODE_ID, status: 'idle', candidates: [] };
    else if (p === '/settings/youtube') body = youtubeSettings;
    else if (p === '/settings/processing-schedule') body = { enabled: false, open: true, nextChangeAt: null };
    else if (p === '/settings/offline-queue') body = { enabled: false, ttlHours: 48, deferredCount: 0 };
    else if (p === '/settings/rate-limit-hold') body = { enabled: false, holdUntil: null, llmUsageUrl: '', rateLimitProbeMinutes: 5 };
    else if (p === '/episodes/processing') body = (busy ? librarySettings.jobs : []).map((j) => ({ episodeId: j.episodeId, slug: j.slug, title: j.title, podcast: j.podcastName, startedAt: j.startedAt, stage: j.stage }));
    else if (p === '/settings/update-check') body = { enabled: false, channel: 'stable' };
    else if (p === '/settings/community-sync' || p === '/community-patterns/sync-status') body = syncStatus('contribute');
    else if (/^\/feeds\/[^/]+\/cue-templates$/.test(p)) body = { templates: CUE_TEMPLATES };
    else if (/\/cue-detections\/advisory$/.test(p)) body = CUE_ADVISORY;
    else if (/^\/feeds\/[^/]+\/episodes\/[^/]+\/peaks$/.test(p)) {
      const start = Number(u.searchParams.get('start') ?? 0);
      const end = Number(u.searchParams.get('end') ?? DURATION_S);
      const res = Number(u.searchParams.get('resolution_ms') ?? 100);
      body = { episodeId: EPISODE_ID, start, end, resolutionMs: res, peaks: Array.from({ length: Math.ceil(((end - start) * 1000) / res) }, (_, i) => peak(start * 1000 / res + i)) };
    } else if (/^\/feeds\/[^/]+\/episodes\/[^/]+$/.test(p)) body = { ...fullEpisode, id: p.split('/').pop() };
    else if (p === '/changelog') body = { current: '2.104.24', sections: [] };
    else if (p === '/health') body = { status: 'ok', version: '2.104.24' };
    else if (p === '/episodes/pending-recuts') body = { count: 0, episodes: [] };
    else if (p === '/patterns') body = { patterns: [] };
    else if (p.endsWith('/admission') || p === '/status/processing-admission') body = { paused: false, activeRuns: busy ? 1 : 0, queuedEpisodes: 0 };
    if (body === undefined) {
      console.log('UNMOCKED', route.request().method(), p);
      return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

const feedEpisodes = () => HIST_TITLES.concat(HIST_TITLES).map((title, i) => ({
  id: `f${i}c3d4e5f6a1`.slice(0, 12), title: `${title}${i >= 8 ? ' (part 2)' : ''}`, published: iso(-86_400_000 * (i * 7 + 1)),
  description: 'A short placeholder description of what the episode covers, with a few notes for listeners.',
  duration: 1800 + i * 240, status: i === 0 ? 'discovered' : i === 1 ? 'pending' : 'completed', ad_count: i % 5, hasBeenProcessed: i > 1,
  processedAt: i > 1 ? iso(-86_400_000 * (i * 7)) : null, artworkUrl: `/api/v1/feeds/${SLUG}/artwork`, artworkThumbUrl: `/api/v1/feeds/${SLUG}/artwork`,
  processedMode: 'standard', pendingReviewCount: 0, jobState: 'idle',
}));

const librarySettings = (() => {
  const jobs = [{
    slug: SLUG, episodeId: 'a1b2c3d4e5f6', title: 'Choosing the right soil', podcastName: 'Example Podcast', stage: 'pass1:detecting', progress: 45,
    startedAt: Date.now() / 1000 - 140, elapsed: 140, stageDetail: null,
  }];
  return {
    jobs,
    status: {
      currentJob: jobs[0], jobs, queueLength: 0, queuedEpisodes: [], feedRefreshes: [],
      hold: { queuePaused: false, holdUntil: null, holdSince: null, offlineHeld: 0, offlineServices: [] }, lastUpdated: Date.now() / 1000,
    },
  };
})();

async function dashReady(page: Page) {
  await expect(page.getByText(REAL_SHOWS?.[1]?.title ?? 'Weekend Gardening').first()).toBeVisible({ timeout: 15_000 });
  await page.waitForFunction(() => [...document.images].every((i) => i.complete && i.naturalWidth > 0));
}

const LIB_PAGES: Array<[string, string, (page: Page) => Promise<void>, boolean?]> = [
  ['dashboard', '', dashReady],
  ['cue-templates', `feeds/${SLUG}`, async (page) => {
    await page.getByRole('tab', { name: 'Audio cues', exact: true }).click();
    await expect(page.getByText('show outro').first()).toBeVisible({ timeout: 15_000 });
    await page.evaluate(() => {
      const tab = [...document.querySelectorAll('[role=tab]')].find((b) => b.textContent?.trim() === 'Audio cues');
      if (tab) window.scrollBy(0, tab.getBoundingClientRect().top - 72);
    });
  }],
  ['episode-processing', `feeds/${SLUG}/episodes/${EPISODE_ID}`, async (page) => {
    await page.getByRole('tab', { name: /^Processing/ }).click();
    await expect(page.getByText('Processing stats').first()).toBeVisible({ timeout: 15_000 });
    if (page.viewportSize()!.width > 700) {
      await page.locator('tr', { hasText: '#3' }).getByRole('button').first().click();
      await expect(page.getByText('Detection hits').first()).toBeVisible();
    }
    await page.evaluate(() => {
      const tab = [...document.querySelectorAll('[role=tab]')].find((b) => b.textContent?.trim().startsWith('Processing'));
      if (tab) window.scrollBy(0, tab.getBoundingClientRect().top - 150);
    });
  }],
  ['cue-matches', `feeds/${SLUG}/episodes/${EPISODE_ID}`, async (page) => {
    const section = page.locator('#cue-matches-section');
    await expect(section).toBeVisible({ timeout: 15_000 });
    await page.evaluate(() => { const el = document.getElementById('cue-matches-section'); if (el) window.scrollBy(0, el.getBoundingClientRect().top - 76); });
  }],
  ['cue-editor', `feeds/${SLUG}`, async (page) => {
    await page.getByRole('tab', { name: 'Audio cues', exact: true }).click();
    await page.getByRole('button', { name: 'Mark cue' }).click();
    await page.getByRole('dialog', { name: 'Pick an episode' }).getByRole('button', { name: /Choosing the right soil/ }).first().click();
    await expect(page.getByText('Mark audio cue')).toBeVisible({ timeout: 15_000 });
    await page.waitForTimeout(1500);
  }, true],
  ['ad-editor', 'patterns?tab=detected-ads', async (page) => {
    await page.getByRole('button', { name: 'Edit', exact: true }).first().click();
    await expect(page.getByText('Detected ad').first()).toBeVisible({ timeout: 15_000 });
    await page.waitForTimeout(2000);
  }],
  ['feed-detail', `feeds/${SLUG}`, async (page) => { await expect(page.getByText('Choosing the right soil').first()).toBeVisible({ timeout: 15_000 }); }],
  ['queue', 'queue', async (page) => { await expect(page.getByText('In progress')).toBeVisible({ timeout: 15_000 }); }],
  ['history', 'history', async (page) => { await expect(page.getByText('Total processed')).toBeVisible({ timeout: 15_000 }); }],
  ['ads-detected', 'patterns?tab=detected-ads', async (page) => { await expect(page.getByText('Time cut').first()).toBeVisible({ timeout: 15_000 }); }],
];

for (const s of SHOTS) {
  test.describe(`doc screenshot library ${s.name}`, () => {
    test.use({ viewport: { width: s.width, height: s.height }, hasTouch: s.mobile, isMobile: s.mobile, colorScheme: 'dark' });

    for (const [name, url, ready, desktopOnly] of LIB_PAGES) {
      test(name, async ({ page }) => {
        test.skip(!!desktopOnly && s.mobile, 'desktop only');
        await page.addInitScript(() => { localStorage.setItem('theme', 'dark'); localStorage.setItem('themeId', 'ayu'); });
        await mockLibrary(page, name === 'queue', name === 'dashboard');
        await page.goto(url);
        await ready(page);
        await page.mouse.move(0, 0);
        await page.waitForTimeout(600);
        await page.screenshot({ path: path.join(OUT, `${name}-${s.name}.png`), fullPage: false });
      });
    }
  });
}

// Dashboard in Nord for the README, and one tile per theme and mode composed into a labelled grid.
for (const s of SHOTS) {
  test(`doc screenshot dashboard nord ${s.name}`, async ({ browser }) => {
    const ctx = await browser.newContext({ viewport: { width: s.width, height: s.height }, hasTouch: s.mobile, isMobile: s.mobile, colorScheme: 'dark' });
    const page = await ctx.newPage();
    await page.addInitScript(() => { localStorage.setItem('theme', 'dark'); localStorage.setItem('themeId', 'nord'); });
    await mockLibrary(page, false, true);
    await page.goto('');
    await dashReady(page);
    await page.mouse.move(0, 0);
    await page.waitForTimeout(600);
    await page.screenshot({ path: path.join(OUT, `dashboard-${s.name}-nord.png`), fullPage: false });
    await ctx.close();
  });
}

test('doc screenshot dashboard themes', async ({ browser }) => {
  test.setTimeout(300_000);
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 720 }, colorScheme: 'dark' });
  const page = await ctx.newPage();
  await mockLibrary(page, false, true);
  await page.goto('');
  await dashReady(page);
  const themes = await page.evaluate(async () => {
    const mod = await import('/ui/src/themes/themes.ts');
    return mod.THEMES.map((t: { id: string; label: string; group: string; light: unknown; dark: unknown }) => ({
      id: t.id, label: t.group === 'Other' || t.label === t.group ? t.label : `${t.group} ${t.label}`,
      light: t.light !== null || t.dark === null, dark: t.dark !== null || t.light === null,
    }));
  });
  const tiles: Array<{ label: string; data: string }> = [];
  for (const t of themes) {
    for (const mode of ['dark', 'light'] as const) {
      if (!t[mode]) continue;
      await page.evaluate(([id, m]) => { localStorage.setItem('themeId', id); localStorage.setItem('theme', m); }, [t.id, mode]);
      await page.reload();
      await dashReady(page);
      await page.mouse.move(0, 0);
      await page.waitForTimeout(250);
      tiles.push({ label: `${t.label} (${mode})`, data: (await page.screenshot()).toString('base64') });
    }
  }
  const sheet = await ctx.newPage();
  await sheet.setViewportSize({ width: 1992, height: 800 });
  await sheet.setContent(`<body style="margin:0;background:#111;font:24px sans-serif;color:#fff"><div style="display:grid;grid-template-columns:repeat(6,311px);gap:12px 11px;padding:6px">${
    tiles.map((t) => `<figure style="margin:0;text-align:center"><img src="data:image/png;base64,${t.data}" width="311" height="175" style="display:block"><figcaption style="padding-top:2px">${t.label}</figcaption></figure>`).join('')
  }</div></body>`);
  await sheet.screenshot({ path: path.join(OUT, 'dashboard-themes.png'), fullPage: true });
  await ctx.close();
});
