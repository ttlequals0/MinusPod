import { test, expect } from '@playwright/test';
import { shoot } from './fixtures/shots';
import { noOverflow } from './fixtures/settings-section';
import { settingsPageApi } from './fixtures/settings-page-api';

const ROW = {
  id: 1, episodeId: 'a1b2c3d4e5f6', episodeTitle: 'Episode one', podcastSlug: 'example-podcast', podcastTitle: 'Example Podcast',
  clientIp: '192.168.1.20', userAgent: 'ExamplePlayer/2.1.0', subscriberLabel: null, subscriberKeyId: null, subscriberRevoked: false,
  device: { id: 7, name: "Alex's phone", profileUsername: 'alex-k' }, userAgentBlocked: false,
  lastRequestLine: null, lastRequestHeaders: null, country: null, region: null, city: null, geoStatus: 'private',
  firstSeenAt: '2027-01-01T10:00:00Z', lastSeenAt: '2027-01-01T10:05:00Z', requestCount: 3,
};

test('downloads tab shows the device and profile without sideways scroll', async ({ page }) => {
  await settingsPageApi(page, (p) => {
    if (p === '/history/downloads') return { body: { downloads: [ROW], total: 1, page: 1, limit: 25 } };
    if (p.startsWith('/history')) return { body: { history: [], total: 0, page: 1, limit: 25, totalPages: 1 } };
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
