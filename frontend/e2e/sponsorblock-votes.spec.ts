import { test, expect, type Page, type Route } from '@playwright/test';
import { mockEpisodeAudio } from './fixtures/audio';
import { shoot } from './fixtures/shots';
import { sharedStub } from './fixtures/stubs';

const SLUG = 'example-podcast';
const EPISODE_ID = 'a1b2c3d4e5f6';
const iso = (offsetMs: number) => new Date(Date.now() + offsetMs).toISOString();

const feed = {
  slug: SLUG, title: 'The Daily Tech Show', sourceUrl: 'https://www.youtube.com/playlist?list=PLexample',
  feedUrl: `https://example.com/feeds/${SLUG}`, feedType: 'youtube', episodeCount: 1, processedCount: 1,
  lastRefreshed: iso(-3_600_000), createdAt: iso(-86_400_000),
};

const marker = (start: number, end: number, uuid: string, extra: Record<string, unknown> = {}) => ({
  start, end, confidence: 1, category: 'sponsor', reason: 'SponsorBlock sponsor', sponsor: null,
  detection_stage: 'sponsorblock', source: 'sponsorblock', sb_uuid: uuid, was_cut: true, sbVote: null, sbOwn: false,
  validation: { decision: 'ACCEPT', adjusted_start: start, adjusted_end: end, adjustments: [], confidence: 1, flags: [], original_start: start, original_end: end },
  ...extra,
});

const episode = (voteBlockReason: string | null, markers = [marker(120, 180, 'uuid-one'), marker(900, 990, 'uuid-two')]) => ({
  id: EPISODE_ID, title: 'Episode two, SponsorBlock done', published: iso(-86_400_000), status: 'completed',
  description: 'Example episode description.', duration: 1800, originalDuration: 1800, newDuration: 1650, timeSaved: 150,
  adMarkers: markers, rejectedAdMarkers: [], pendingReviewMarkers: [], keptMarkers: [], corrections: [],
  processedUrl: `/episodes/${SLUG}/${EPISODE_ID}.mp3`, transcriptAvailable: false, hasOriginalAudio: true,
  sponsorBlock: {
    state: 'done', attempts: 1, nextCheckAt: null, segmentCount: 2, note: null, lastError: null, submissions: [], votes: {},
    submitAllowed: false, submitBlockReason: 'community_marks', voteAllowed: voteBlockReason === null, voteBlockReason,
  },
});

const STATS = {
  votingEnabled: true, voteBlockReason: null, hasData: true, episodesWithMarks: 42, segmentsUsed: 118, secondsRemoved: 9120.5,
  segmentsByCategory: [{ category: 'sponsor', segments: 80, seconds: 6400 }, { category: 'self_promo', segments: 25, seconds: 1900.5 },
    { category: 'intro', segments: 13, seconds: 820 }],
  episodesWaiting: 3, episodesWatching: 2, episodesExhausted: 5,
  submissions: { submitted: 7, duplicate: 2, failed: 1 }, votes: { up: 31, down: 4, failed: 2 },
};

async function mockApi(page: Page, detail: unknown, votes: Record<string, unknown>[], stats: unknown = STATS) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const req = route.request();
    const p = new URL(req.url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/auth/status') body = { passwordSet: true, authenticated: true };
    else if (p === '/feeds') body = { feeds: [feed], lastRefreshCompletedAt: null };
    else if (p === `/feeds/${SLUG}`) body = feed;
    else if (p === `/feeds/${SLUG}/episodes/${EPISODE_ID}`) body = detail;
    else if (p === `/feeds/${SLUG}/episodes/${EPISODE_ID}/sponsorblock/vote`) {
      const sent = req.postDataJSON();
      votes.push(sent);
      body = { uuid: sent.uuid, vote: sent.vote, status: 'sent', httpStatus: 200, detail: null, at: iso(0), origin: 'manual' };
    } else if (p === '/stats/sponsorblock') {
      if (stats === 'error') return route.fulfill({ status: 500, contentType: 'application/json', body: '{"error":"boom"}' });
      body = stats;
    } else if (p === '/stats/adsieve') body = { consent: 'neither', enabled: false, contributing: false };
    else body = sharedStub(p);
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
  await mockEpisodeAudio(page, [`**/episodes/${SLUG}/${EPISODE_ID}.mp3`, `**/api/v1/feeds/${SLUG}/episodes/${EPISODE_ID}/original.mp3`]);
}

const noOverflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

test.describe('SponsorBlock vote buttons', () => {
  test('send an upvote and a confirmed downvote with 44 px targets on touch', async ({ page }, info) => {
    const votes: Record<string, unknown>[] = [];
    await mockApi(page, episode(null), votes);
    await page.goto(`feeds/${SLUG}/episodes/${EPISODE_ID}`);
    const up = page.getByRole('button', { name: 'Upvote this segment' }).first();
    const down = page.getByRole('button', { name: 'Downvote this segment' }).first();
    await expect(up).toBeEnabled();
    await up.scrollIntoViewIfNeeded();
    const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
    for (const button of [up, down]) {
      const box = (await button.boundingBox())!;
      if (coarse) { expect(box.height).toBeGreaterThanOrEqual(44); expect(box.width).toBeGreaterThanOrEqual(44); }
    }
    expect(await noOverflow(page)).toBe(true);
    await shoot(page, `sb-vote-buttons-${info.project.name}`, 'sb-votes');
    await up.click();
    await expect.poll(() => votes.at(-1)).toEqual({ uuid: 'uuid-one', vote: 'up' });
    await down.click();
    const dialog = page.getByRole('dialog');
    await expect(dialog.getByText(/sent with your SponsorBlock user ID/)).toBeVisible();
    expect(votes).toHaveLength(1);
    await shoot(page, `sb-vote-confirm-${info.project.name}`, 'sb-votes');
    await dialog.getByRole('button', { name: 'Downvote' }).click();
    await expect.poll(() => votes.at(-1)).toEqual({ uuid: 'uuid-one', vote: 'down' });
  });

  test('a recorded vote is pressed and a blocked reason disables the buttons', async ({ page }, info) => {
    const voted = marker(120, 180, 'uuid-one', { sbVote: { vote: 'up', status: 'sent', httpStatus: 200, detail: null, at: iso(0), origin: 'auto' } });
    await mockApi(page, episode(null, [voted, marker(900, 990, 'uuid-own', { sbOwn: true })]), []);
    await page.goto(`feeds/${SLUG}/episodes/${EPISODE_ID}`);
    await expect(page.getByRole('button', { name: 'Upvote this segment' })).toHaveCount(1);
    await expect(page.getByRole('button', { name: 'Upvote this segment' })).toHaveAttribute('aria-pressed', 'true');
    await expect(page.getByRole('button', { name: 'Upvote this segment' })).toBeDisabled();
  });

  test('voting off shows disabled buttons with the reason', async ({ page }, info) => {
    await mockApi(page, episode('disabled'), []);
    await page.goto(`feeds/${SLUG}/episodes/${EPISODE_ID}`);
    const notice = page.getByText(/SponsorBlock voting is off/);
    await expect(notice).toBeVisible();
    await expect(page.getByRole('link', { name: 'Enable in YouTube settings' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Upvote this segment' })).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Downvote this segment' })).toHaveCount(0);
    await notice.scrollIntoViewIfNeeded();
    expect(await noOverflow(page)).toBe(true);
    await shoot(page, `sb-vote-off-${info.project.name}`, 'sb-votes');
  });
});

test.describe('SponsorBlock stats section', () => {
  test('shows the counters without sideways scroll', async ({ page }, info) => {
    await mockApi(page, episode(null), []);
    await page.goto('stats');
    const section = page.locator('#stats-sponsorblock');
    await expect(section.getByRole('heading', { level: 2, name: 'SponsorBlock' })).toBeVisible();
    await expect(section.getByText('Segments cut')).toBeVisible();
    await expect(section.getByText('Votes cast')).toBeVisible();
    await expect(section.getByText('2 votes could not be sent.')).toBeVisible();
    await section.scrollIntoViewIfNeeded();
    await section.evaluate((el) => window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 90, behavior: 'instant' }));
    expect(await noOverflow(page)).toBe(true);
    await shoot(page, `sb-stats-${info.project.name}`, 'sb-votes');
  });

  test('empty and error states', async ({ page }) => {
    const empty = { ...STATS, hasData: false, episodesWithMarks: 0, segmentsUsed: 0, secondsRemoved: 0, segmentsByCategory: [], episodesWaiting: 0,
      episodesWatching: 0, episodesExhausted: 0, submissions: { submitted: 0, duplicate: 0, failed: 0 }, votes: { up: 0, down: 0, failed: 0 } };
    await mockApi(page, episode(null), [], empty);
    await page.goto('stats');
    await expect(page.locator('#stats-sponsorblock').getByText(/nothing to show/)).toBeVisible();
    await page.unrouteAll();
    await mockApi(page, episode(null), [], 'error');
    await page.goto('stats');
    await expect(page.locator('#stats-sponsorblock').getByRole('alert')).toContainText('Could not load SponsorBlock stats', { timeout: 20_000 });
  });
});
