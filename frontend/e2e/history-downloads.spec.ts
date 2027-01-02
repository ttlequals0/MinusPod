import { test, expect } from '@playwright/test';
import { apiPath, fulfillJson, notMocked } from './fixtures/api-mock';
import { shoot } from './fixtures/shots';
import { noOverflow } from './fixtures/settings-section';
import { settingsFixture } from './fixtures/settings-page';
import { sharedStub } from './fixtures/stubs';

const ROW = {
  id: 1, episodeId: 'a1b2c3d4e5f6', episodeTitle: 'Episode one', podcastSlug: 'example-podcast', podcastTitle: 'Example Podcast',
  clientIp: '192.168.1.20', userAgent: 'ExamplePlayer/2.1.0', subscriberLabel: null, subscriberKeyId: null, subscriberRevoked: false,
  device: { id: 7, name: "Alex's phone", profileUsername: 'alex-k' }, userAgentBlocked: false,
  lastRequestLine: null, lastRequestHeaders: null, country: null, region: null, city: null, geoStatus: 'private',
  firstSeenAt: '2027-01-01T10:00:00Z', lastSeenAt: '2027-01-01T10:05:00Z', requestCount: 3,
};

test('downloads tab shows the device and profile without sideways scroll', async ({ page }) => {
  await page.route('**/api/v1/**', async (route) => {
    const p = apiPath(route);
    let body: unknown;
    if (p === '/history/downloads') body = { downloads: [ROW], total: 1, page: 1, limit: 25 };
    else if (p === '/settings') body = settingsFixture();
    else if (p === '/feeds') body = { feeds: [{ slug: 'example-podcast', title: 'Example Podcast' }], lastRefreshCompletedAt: null };
    else if (p.startsWith('/history')) body = { history: [], total: 0, page: 1, limit: 25, totalPages: 1 };
    body ??= sharedStub(p);
    if (body === undefined) return notMocked(route);
    return fulfillJson(route, 200, body);
  });
  await page.goto('history?tab=downloads');
  // The Subscriber column is hidden below 1024 px in the table; cards (under 768 px) show it.
  const subscriberShown = page.viewportSize()!.width < 768 || page.viewportSize()!.width >= 1024;
  const label = subscriberShown
    ? page.getByText("Alex's phone (alex-k)").locator('visible=true').first()
    : page.getByText('Episode one').locator('visible=true').first();
  await expect(label).toBeVisible({ timeout: 15_000 });
  await label.evaluate((el) => window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 300, behavior: 'instant' }));
  await page.waitForTimeout(400);
  expect(await noOverflow(page)).toBe(true);
  await shoot(page, `downloads-${page.viewportSize()!.width}`, 'downloads');
});
