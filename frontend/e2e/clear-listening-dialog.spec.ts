import { test, expect, type Locator, type Page, type Route } from '@playwright/test';
import { settingsFixture } from './fixtures/settings-page';
import { shoot } from './fixtures/shots';
import { noOverflow } from './fixtures/settings-section';
import { sharedStub, processingTimeouts } from './fixtures/stubs';

const PROFILES = [
  { id: 1, username: 'owner', displayName: 'Owner', createdAt: 1_700_000_000_000, deviceCount: 0 },
  { id: 2, username: 'alex-k', displayName: 'Alex', createdAt: 1_700_000_000_000, deviceCount: 2 },
];

const CONFIG_DOCUMENT = {
  format: 'minuspod-runtime-config', formatVersion: 1, appVersion: '3.0.0', exportedAt: '2027-01-01T00:00:00Z', containsSecrets: false,
  settings: {}, feeds: [{ slug: 'example-podcast', feedType: 'subscribed', settings: {} }],
  listening: {
    profiles: {
      owner: { progress: [{}, {}, {}], upNext: { items: [{}] }, statistics: [{}, {}] },
      'alex-k': { progress: [{}], items: [{}, {}] },
    },
  },
};

const PREVIEW = {
  previewToken: 'token', scope: 'everything', settings: [], changedSettings: [], addedFeeds: [], updatedFeeds: ['example-podcast'],
  skippedUnknownSettings: ['listening.profiles.alex-k.progress[0]', 'listening.profiles.alex-k.items[1]', 'listening.profiles.owner.upNext.items[0]'],
  preservesTargetOnlyFeeds: true, warning: '', warnings: [], selectedFeedSlugs: [],
};

async function mockApi(page: Page, profiles = PROFILES) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/settings') body = settingsFixture();
    else if (p === '/profiles') body = { profiles };
    else if (p === '/system/config-import/preview') body = PREVIEW;
    else if (p === '/settings/whisper-models') body = { models: [] };
    else if (p === '/settings/processing-timeouts') body = processingTimeouts;
    else if (p === '/settings/webhooks') body = { webhooks: [] };
    else if (p === '/auth/tokens') body = { tokens: [] };
    else if (p === '/feeds') body = { feeds: [{ slug: 'example-podcast', title: 'Example Podcast' }], lastRefreshCompletedAt: null };
    else if (p.endsWith('/problems')) body = { count: 0, threshold: 3, problems: [] };
    body ??= sharedStub(p);
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

async function openSection(page: Page) {
  await page.addInitScript(() => localStorage.setItem('settings-section-data-management', 'true'));
  await page.goto('settings#data-management');
  const section = page.locator('[data-search-key="settings-section-data-management"]');
  await expect(section.getByRole('button', { name: 'Clear profile listening data' })).toBeVisible({ timeout: 15_000 });
  await page.waitForTimeout(300);
  return section;
}

const isCoarse = (page: Page) => page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);

async function expectTouchFloor(page: Page, root: Locator) {
  if (!(await isCoarse(page))) return;
  const failures: string[] = [];
  for (const el of await root.locator('button:visible, select:visible').all()) {
    const box = await el.boundingBox();
    if (box && box.height < 43.5) failures.push(`${(await el.innerText().catch(() => '')).trim() || (await el.getAttribute('aria-label'))}: ${box.height}px`);
  }
  expect(failures).toEqual([]);
}

test('clear listening dialog fits the viewport and meets the touch floor', async ({ page }) => {
  await mockApi(page);
  const section = await openSection(page);
  const width = page.viewportSize()!.width;
  await section.getByRole('button', { name: 'Clear profile listening data' }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByLabel('Profile')).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Clear listening data' })).toBeDisabled();
  await page.waitForTimeout(250);
  const box = (await dialog.boundingBox())!;
  const view = page.viewportSize()!;
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.y).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(view.width);
  expect(box.y + box.height).toBeLessThanOrEqual(view.height);
  expect(await noOverflow(page)).toBe(true);
  await expectTouchFloor(page, dialog);
  await shoot(page, `clear-listening-dialog-${width}`, 'phase2');
  await dialog.getByLabel('Profile').selectOption({ label: 'Alex (alex-k)' });
  await expect(dialog.getByRole('button', { name: 'Clear listening data' })).toBeEnabled();
});

test('configuration transfer preview lists each profile and fits the viewport', async ({ page }) => {
  await mockApi(page);
  const section = await openSection(page);
  const width = page.viewportSize()!.width;
  await section.getByLabel('Import configuration JSON').setInputFiles({
    name: 'config.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(CONFIG_DOCUMENT)),
  });
  await section.getByRole('button', { name: 'Preview import' }).click();
  await expect(section.getByText('Listening for alex-k: 1 listening position, 2 shared items')).toBeVisible();
  await expect(section.getByText('Listening for owner: 3 listening positions, 1 Up next item, 2 statistics days')).toBeVisible();
  await expect(section.getByText(/Listening entries skipped for alex-k/)).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
  await expectTouchFloor(page, section.locator('section[aria-labelledby="config-transfer-title"]'));
  await section.getByText(/Listening for owner/).evaluate((el) => el.scrollIntoView({ block: 'center' }));
  await page.waitForTimeout(250);
  await shoot(page, `config-preview-${width}`, 'phase2');
});
