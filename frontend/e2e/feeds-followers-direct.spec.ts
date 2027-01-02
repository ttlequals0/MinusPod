import { test, expect, type Page, type Route } from '@playwright/test';
import { apiPath, fulfillJson } from './fixtures/api-mock';
import { expectNoHorizontalScroll } from './fixtures/no-scroll';
import { shoot } from './fixtures/shots';
import { exampleFeed } from './fixtures/stubs';

const EPISODE = { id: 'a1b2c3d4e5f6', title: 'Example episode', published: '2026-12-01T00:00:00Z', status: 'discovered', ad_count: 0 };

interface MockOptions { feeds?: Record<string, unknown>[]; feed?: Record<string, unknown> }

async function mockApi(page: Page, { feeds = [], feed = exampleFeed() }: MockOptions = {}) {
  const feedRequests: string[] = [];
  await page.route('**/api/v1/**', async (route: Route) => {
    const url = new URL(route.request().url());
    const p = apiPath(route);
    if (p === '/auth/status') return fulfillJson(route, 200, { passwordSet: true, authenticated: true });
    if (p === '/feeds') {
      feedRequests.push(url.search);
      const list = url.searchParams.get('followers') === 'none' ? feeds.filter((f) => f.followerCount === 0) : feeds;
      return fulfillJson(route, 200, { feeds: list, lastRefreshCompletedAt: null, total: list.length, totalPages: 1, page: 1, limit: 24 });
    }
    if (p === `/feeds/${feed.slug}`) return fulfillJson(route, 200, feed);
    if (p === `/feeds/${feed.slug}/episodes`) return fulfillJson(route, 200, { episodes: [EPISODE], total: 1, limit: 50, offset: 0 });
    if (p === '/settings') return fulfillJson(route, 200, { llmEnabled: true, defaults: {} });
    if (p === '/platforms') return fulfillJson(route, 200, { platforms: [] });
    if (p === '/networks') return fulfillJson(route, 200, { networks: [] });
    if (p.endsWith('/cue-templates')) return fulfillJson(route, 200, []);
    return fulfillJson(route, 200, {});
  });
  return feedRequests;
}

const coarse = (name: string) => !name.endsWith('-1440');

test.describe('feeds page followers', () => {
  const feeds = [
    exampleFeed({ slug: 'example-podcast', title: 'Example Podcast', followerCount: 3 }),
    exampleFeed({ slug: 'example-two', title: 'Example Two', followerCount: 1 }),
    exampleFeed({ slug: 'example-three', title: 'Example Three', followerCount: 0 }),
  ];

  test('counts show and the filter asks the server and keeps its state', async ({ page }, info) => {
    const requests = await mockApi(page, { feeds });
    await page.goto('./');
    await expect(page.getByText('3 followers')).toBeVisible();
    await expect(page.getByText('1 follower', { exact: true })).toBeVisible();
    await expect(page.getByText('No followers', { exact: true })).toBeVisible();
    await expectNoHorizontalScroll(page);
    await shoot(page, `feeds-followers-${page.viewportSize()!.width}`, 'followers');

    await page.getByRole('button', { name: 'View options' }).click();
    await shoot(page, `feeds-view-menu-${page.viewportSize()!.width}`, 'followers');
    const option = page.getByRole('button', { name: 'No followers' });
    if (coarse(info.project.name)) expect((await option.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await option.click();
    await expect(page.getByText('Showing feeds with no followers')).toBeVisible();
    await expect(page.getByRole('link', { name: 'Example Three' }).first()).toBeVisible();
    await expect(page.getByRole('link', { name: 'Example Two' })).toHaveCount(0);
    expect(requests.some((s) => s.includes('followers=none'))).toBe(true);
    await expectNoHorizontalScroll(page);
    await page.keyboard.press('Escape');
    await shoot(page, `feeds-filter-${page.viewportSize()!.width}`, 'followers');

    await expect(page).toHaveURL(/followers=none/);
    await page.getByRole('link', { name: 'Example Three' }).first().click();
    await page.goBack();
    await expect(page.getByText('Showing feeds with no followers')).toBeVisible();
  });

  test('an empty filter result says so and offers all feeds', async ({ page }, info) => {
    await mockApi(page, { feeds: feeds.filter((f) => f.followerCount !== 0) });
    await page.goto('./?followers=none');
    await expect(page.getByText('Every feed has at least one follower.')).toBeVisible();
    const all = page.getByRole('button', { name: 'Show all feeds' });
    if (coarse(info.project.name)) expect((await all.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await expectNoHorizontalScroll(page);
    await all.click();
    await expect(page.getByText('Every feed has at least one follower.')).toHaveCount(0);
    await expect(page).not.toHaveURL(/followers=/);
  });
});

test.describe('direct processing mode', () => {
  const direct = exampleFeed({ processingMode: 'direct', followerCount: 2 });

  test('the mode control offers Direct with its help text for a subscribed feed', async ({ page }) => {
    await mockApi(page, { feed: direct });
    await page.goto('feeds/example-podcast?section=settings');
    const select = page.getByLabel('Processing mode');
    await expect(select).toHaveValue('direct');
    await expect(page.getByText(/processes nothing/)).toBeVisible();
    await select.scrollIntoViewIfNeeded();
    await expectNoHorizontalScroll(page);
    if (coarse(test.info().project.name)) expect((await select.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await shoot(page, `mode-direct-${page.viewportSize()!.width}`, 'direct');
  });

  test('a local feed does not offer Direct', async ({ page }) => {
    await mockApi(page, { feed: exampleFeed({ feedType: 'local', sourceUrl: '' }) });
    await page.goto('feeds/example-podcast?section=settings');
    await expect(page.getByLabel('Processing mode')).toBeVisible();
    await expect(page.getByRole('option', { name: /^Direct/ })).toHaveCount(0);
  });

  test('a direct feed hides the processing actions and shows followers', async ({ page }) => {
    await mockApi(page, { feed: direct });
    await page.goto('feeds/example-podcast');
    await expect(page.getByText('This feed is in direct mode, so its episodes are not processed.')).toBeVisible();
    await expect(page.getByText('2 followers')).toBeVisible();
    await shoot(page, `feed-direct-top-${page.viewportSize()!.width}`, 'direct');
    await page.getByRole('checkbox', { name: 'Select Example episode' }).check();
    await expect(page.getByText('1 episode selected')).toBeVisible();
    await expect(page.getByRole('button', { name: /^Process now/ })).toHaveCount(0);
    await expect(page.getByRole('button', { name: /^Reprocess/ })).toHaveCount(0);
    await expect(page.getByRole('button', { name: /^Pass-through/ })).toHaveCount(0);
    await expectNoHorizontalScroll(page);
    await shoot(page, `feed-direct-${page.viewportSize()!.width}`, 'direct');
  });

  test('a standard feed still offers the processing actions', async ({ page }) => {
    await mockApi(page, { feed: exampleFeed() });
    await page.goto('feeds/example-podcast');
    await page.getByRole('checkbox', { name: 'Select Example episode' }).check();
    await expect(page.getByRole('button', { name: /^Process now/ })).toBeVisible();
    await expect(page.getByRole('button', { name: /^Pass-through/ })).toBeVisible();
  });
});
