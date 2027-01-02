import { test, expect, type Page } from '@playwright/test';
import { settingsPageApi } from './fixtures/settings-page-api';
import { shoot } from './fixtures/shots';
import { expectTargets, noOverflow } from './fixtures/settings-section';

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

const mockApi = (page: Page) => settingsPageApi(page, (p) => (p === '/system/config-import/preview' ? { body: PREVIEW } : undefined));

async function openSection(page: Page) {
  await page.addInitScript(() => localStorage.setItem('settings-section-data-management', 'true'));
  await page.goto('settings#data-management');
  const section = page.locator('[data-search-key="settings-section-data-management"]');
  await expect(section.getByRole('button', { name: 'Clear profile listening data' })).toBeVisible({ timeout: 15_000 });
  await page.waitForTimeout(300);
  return section;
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
  await expectTargets(page, dialog);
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
  await expectTargets(page, section.locator('section[aria-labelledby="config-transfer-title"]'));
  await section.getByText(/Listening for owner/).evaluate((el) => el.scrollIntoView({ block: 'center' }));
  await page.waitForTimeout(250);
  await shoot(page, `config-preview-${width}`, 'phase2');
});
