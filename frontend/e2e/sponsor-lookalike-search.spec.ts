import { test, expect, type Page, type Route } from '@playwright/test';
import { shoot } from './fixtures/shots';
import { sponsorRow, mockSponsors, sharedStub } from './fixtures/stubs';
import { expectNoHorizontalScroll } from './fixtures/no-scroll';
import { mockEpisodeAudio } from './fixtures/audio';

const WIDTHS = [320, 390, 466, 626, 768, 890, 1024, 1280, 1440];
const SLUG = 'example-podcast';
const EPISODE_ID = 'a1b2c3d4e5f6';
const SPONSORS = [sponsorRow(1, 'Ink', [], null), sponsorRow(2, 'Acme', ['Acme Co'], null), sponsorRow(3, 'Widgetco', [], null)];
const feed = {
  slug: SLUG, title: 'The Daily Tech Show', sourceUrl: 'https://example.com/rss', feedUrl: `https://example.com/feeds/${SLUG}`,
  feedType: 'rss', episodeCount: 1, processedCount: 1, lastRefreshed: '2026-12-01T00:00:00Z', createdAt: '2026-11-01T00:00:00Z',
};
const episode = {
  id: EPISODE_ID, title: 'Episode three', published: '2026-12-01T00:00:00Z', status: 'completed', description: 'Example.',
  duration: 1800, originalDuration: 1800, newDuration: 1800, timeSaved: 0, adMarkers: [], rejectedAdMarkers: [],
  pendingReviewMarkers: [], keptMarkers: [], corrections: [], processedUrl: `/episodes/${SLUG}/${EPISODE_ID}.mp3`,
  transcriptAvailable: true, hasOriginalAudio: true,
  transcript: '[00:00:00.000 --> 00:00:10.000] This episode is brought to you by Acme.\n[00:00:10.000 --> 00:00:20.000] Visit acme dot com today.',
};

async function mockEditorApi(page: Page) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/sponsors') body = { sponsors: SPONSORS };
    else if (p === '/feeds') body = { feeds: [feed], lastRefreshCompletedAt: null };
    else if (p === `/feeds/${SLUG}`) body = feed;
    else if (p === `/feeds/${SLUG}/episodes/${EPISODE_ID}`) body = episode;
    else body = sharedStub(p);
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
  await mockEpisodeAudio(page, `**/episodes/${SLUG}/${EPISODE_ID}.mp3`);
}

for (const width of WIDTHS) {
  test.describe(`sponsor look-alike search ${width}`, () => {
    test.use({ viewport: { width, height: 900 }, hasTouch: width <= 1024, isMobile: width <= 890 });
    test.beforeEach(({}, info) => {
      test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
    });

    test('the Sponsors tab finds Ink for lnk', async ({ page }) => {
      await mockSponsors(page, SPONSORS);
      await page.goto('patterns?tab=sponsors');
      await page.locator('#sponsors-search').waitFor({ timeout: 20_000 });
      await page.locator('#sponsors-search').fill('lnk');
      await expect(page.getByText('Ink', { exact: true }).locator('visible=true').first()).toBeVisible();
      await expect(page.getByText('Widgetco', { exact: true })).toHaveCount(0);
      await expectNoHorizontalScroll(page);
      await page.locator('#sponsors-search').evaluate((el) =>
        window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 90, behavior: 'instant' }));
      await shoot(page, `sponsors-${width}`, 'search-shots');
    });

    test('the ad editor sponsor field suggests Ink for lnk and offers no duplicate', async ({ page }) => {
      await mockEditorApi(page);
      await page.goto(`feeds/${SLUG}/episodes/${EPISODE_ID}`);
      await page.getByRole('button', { name: 'Add ad' }).locator('visible=true').first().click();
      const field = page.getByPlaceholder('e.g. BetterHelp, Squarespace, Progressive');
      await field.waitFor({ timeout: 20_000 });
      await field.fill('lnk');
      await expect(page.getByRole('option', { name: 'Ink' })).toBeVisible();
      await expect(page.getByRole('option', { name: /^Add/ })).toHaveCount(0);
      await expectNoHorizontalScroll(page);
      await page.getByRole('option', { name: 'Ink' }).scrollIntoViewIfNeeded();
      await shoot(page, `editor-${width}`, 'search-shots');
    });
  });
}
