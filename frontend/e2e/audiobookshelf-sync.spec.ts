import { test, expect, type Locator, type Page, type Route } from '@playwright/test';
import { settingsFixture } from './fixtures/settings-page';
import { shoot } from './fixtures/shots';
import { sharedStub, processingTimeouts, audiobookshelfSettings } from './fixtures/stubs';

const defaults = audiobookshelfSettings.defaults;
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

interface Opts { libraries?: 'ok' | 'fail' | 'empty'; patches?: Record<string, unknown>[]; }

async function mockApi(page: Page, abs: Record<string, unknown>, opts: Opts = {}) {
  const state: Record<string, unknown> = { ...feed };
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
    else if (p.endsWith('/problems')) body = { count: 0, threshold: 3, problems: [] };
    body ??= sharedStub(p);
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

async function openSection(page: Page) {
  await page.addInitScript(() => localStorage.setItem('settings-section-audiobookshelf-sync', 'true'));
  await page.goto('settings#audiobookshelf-sync');
  const section = page.locator('[data-search-key="settings-section-audiobookshelf-sync"]');
  await expect(section.getByRole('button', { name: 'Save' })).toBeVisible({ timeout: 15_000 });
  await section.scrollIntoViewIfNeeded();
  await page.waitForTimeout(400);
  return section;
}

const noOverflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

async function expectTargets(page: Page, section: Locator) {
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  if (!coarse) return;
  const failures: string[] = [];
  for (const el of await section.locator('button:visible, [role=switch]:visible, input:visible, select:visible').all()) {
    if (await el.getAttribute('aria-expanded') !== null) continue;
    const box = await el.boundingBox();
    if (box && box.height < 44) failures.push(`${(await el.innerText().catch(() => '')).trim() || (await el.getAttribute('aria-label')) || (await el.getAttribute('id'))}: ${box.height}px`);
  }
  expect(failures).toEqual([]);
}

// Scrolls so the given text sits near the top, then takes the viewport capture.
async function capture(page: Page, section: Locator, name: string, anchor?: string) {
  const width = page.viewportSize()!.width;
  const target = anchor ? section.getByText(anchor, { exact: true }).first() : section;
  await target.evaluate((el) => window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 90, behavior: 'instant' }));
  await page.waitForTimeout(250);
  await shoot(page, `${name}-${width}`);
}

test('off by default', async ({ page }) => {
  await mockApi(page, audiobookshelfSettings);
  const section = await openSection(page);
  await expect(section.getByRole('switch', { name: 'Enable Audiobookshelf sync' })).toHaveAttribute('aria-checked', 'false');
  await expect(section.getByText('Save the server URL and API key to load your libraries.')).toBeVisible();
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
  await expect(section.getByText('Last sync 2m ago, 3 podcasts and 12 episodes in Audiobookshelf')).toBeVisible();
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
  await expect(section.getByText(/Set BASE_URL to the public address of this server/)).toBeVisible();
  await expect(section.getByText('Never synced')).toBeVisible();
  await expect(section.getByRole('button', { name: 'Sync now' })).toBeDisabled();
  expect(await noOverflow(page)).toBe(true);
  await expectTargets(page, section);
  await capture(page, section, 'e-blocked-top');
});

test('last error and plain HTTP warning', async ({ page }) => {
  await mockApi(page, { ...configured, serverUrl: 'http://192.168.1.20:13378', feedAuthEnabled: true, status: { ...idle, state: 'error', lastError: 'token_refused' } });
  const section = await openSection(page);
  await expect(section.getByText(/Authenticated feeds are on, so each feed URL in Audiobookshelf contains your feed key/)).toBeVisible();
  await expect(section.getByText('This connection is not encrypted. The API key is sent in clear text.')).toBeVisible();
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
  await expect(section.getByText('Sync finished. 2 created, 5 queued, 1 updated.')).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
  await expectTargets(page, section);
  await capture(page, section, 'g-synced', 'Sync finished. 2 created, 5 queued, 1 updated.');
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
  const toggle = page.getByRole('switch', { name: 'Exclude from Audiobookshelf sync' });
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
  await expect(page.getByRole('switch', { name: 'Exclude from Audiobookshelf sync' })).toHaveCount(0);
});
