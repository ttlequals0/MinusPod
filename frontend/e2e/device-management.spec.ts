import { test, expect, type Locator, type Page, type Route } from '@playwright/test';
import { settingsFixture } from './fixtures/settings-page';
import { shoot } from './fixtures/shots';
import { noOverflow } from './fixtures/settings-section';
import { sharedStub, processingTimeouts } from './fixtures/stubs';

const PROFILES = [
  { id: 1, username: 'owner', displayName: 'Owner', createdAt: 1_700_000_000_000, deviceCount: 0 },
  { id: 2, username: 'alex-k', displayName: 'Alex', createdAt: 1_700_000_000_000, deviceCount: 2 },
];
const DEVICES = [
  { deviceId: 'd1', type: 'device', name: 'Pixel 9', appId: 'com.example.player', appVersion: '2.1.0', createdAt: 1, lastSeenAt: Date.now() - 300_000, pairedBy: { source: 'web_ui' } },
  { deviceId: 'd2', type: 'device', name: 'Living room tablet', appId: 'com.example.player', appVersion: '2.0.3', createdAt: 2, lastSeenAt: Date.now() - 86_400_000, pairedBy: { source: 'device', deviceId: 'd1', deviceName: 'Pixel 9' } },
];
const CLIENT_SETTINGS = {
  serverName: 'MinusPod',
  addresses: ['https://minuspod.example.com'],
  addressesAreDefault: true,
  limits: { profiles: 50, devicesPerProfile: 25, pairingCodeMinutes: 10, pairingPinAttempts: 5 },
};

async function mockApi(page: Page, clientSettings: unknown = CLIENT_SETTINGS) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const req = route.request();
    const p = new URL(req.url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    let status = 200;
    if (p === '/settings') body = settingsFixture();
    else if (p === '/profiles') body = { profiles: PROFILES };
    else if (/^\/profiles\/\d+\/devices$/.test(p)) body = { devices: p.startsWith('/profiles/2/') ? DEVICES : [] };
    else if (/^\/profiles\/\d+\/pairing$/.test(p)) {
      status = 201;
      body = {
        username: 'alex-k', pin: '482916', expiresAt: Date.now() + 9 * 60_000 + 42_000,
        qrPayload: { v: 1, serverId: '0d6f2a3e-8c1b-4f5e-9a7d-2b3c4d5e6f70', addresses: CLIENT_SETTINGS.addresses, qrToken: 'q'.repeat(43) },
      };
    } else if (p === '/settings/client') body = clientSettings;
    else if (p === '/settings/whisper-models') body = { models: [] };
    else if (p === '/settings/processing-timeouts') body = processingTimeouts;
    else if (p === '/settings/webhooks') body = { webhooks: [] };
    else if (p === '/auth/tokens') body = { tokens: [] };
    else if (p === '/feeds') body = { feeds: [{ slug: 'example-podcast', title: 'Example Podcast' }], lastRefreshCompletedAt: null };
    else if (p.endsWith('/problems')) body = { count: 0, threshold: 3, problems: [] };
    body ??= sharedStub(p);
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

async function openSection(page: Page) {
  await page.addInitScript(() => localStorage.setItem('settings-section-device-management', 'true'));
  await page.goto('settings#device-management');
  const section = page.locator('[data-search-key="settings-section-device-management"]');
  await expect(section.getByText('Alex', { exact: true })).toBeVisible({ timeout: 15_000 });
  await expect(section.getByLabel('Server name')).toHaveValue('MinusPod');
  await page.waitForTimeout(400);
  return section;
}

const isCoarse = (page: Page) => page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);

// On coarse pointers every interactive control under the root is at least 44 px tall.
async function expectTouchFloor(page: Page, root: Locator) {
  if (!(await isCoarse(page))) return;
  const failures: string[] = [];
  for (const el of await root.locator('button:visible, input:visible, [role=menuitem]:visible').all()) {
    if (await el.locator('xpath=ancestor::*[self::h2]').count()) continue;
    if ((await el.getAttribute('type')) === 'checkbox') continue;
    const box = await el.boundingBox();
    if (box && box.height < 43.5) failures.push(`${(await el.innerText().catch(() => '')).trim() || (await el.getAttribute('aria-label')) || (await el.getAttribute('id'))}: ${box.height}px`);
  }
  expect(failures).toEqual([]);
}

async function scrollTo(page: Page, target: Locator, offset = 90) {
  await target.evaluate((el, off) => window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - off, behavior: 'instant' }), offset);
  await page.waitForTimeout(250);
}

async function runSection(page: Page, suffix = '', clientSettings: unknown = CLIENT_SETTINGS) {
  await mockApi(page, clientSettings);
  const section = await openSection(page);
  const width = page.viewportSize()!.width;
  const alex = section.locator('li', { hasText: 'alex-k' }).first();
  await alex.getByRole('button', { name: /Show devices/ }).click();
  await expect(alex.getByText('Paired by Pixel 9')).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
  await expectTouchFloor(page, section);
  await scrollTo(page, section.getByRole('heading', { name: 'Profiles' }), 70);
  await shoot(page, `section-profiles-${width}${suffix}`);
  await scrollTo(page, section.getByRole('heading', { name: 'Server' }), 70);
  await shoot(page, `section-server-${width}${suffix}`);
  await scrollTo(page, section.getByRole('heading', { name: 'Limits' }), 70);
  await shoot(page, `section-limits-${width}${suffix}`);
  return { section, alex, width };
}

async function runDialog(page: Page, suffix = '') {
  const { alex, width } = await runSection(page, suffix);
  await alex.getByRole('button', { name: 'Add a device' }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByText('482916')).toBeVisible();
  await expect(dialog.getByRole('timer')).toContainText('Expires in 9:');
  await page.waitForTimeout(250);
  const box = (await dialog.boundingBox())!;
  const view = page.viewportSize()!;
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.y).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(view.width);
  expect(box.y + box.height).toBeLessThanOrEqual(view.height);
  expect(await noOverflow(page)).toBe(true);
  await expectTouchFloor(page, dialog);
  await shoot(page, `pairing-dialog-${width}${suffix}`);
}

test('section: no sideways scroll, touch floor, screenshots', async ({ page }) => {
  await runSection(page);
});

test('pairing dialog fits the viewport and meets the touch floor', async ({ page }) => {
  await runDialog(page);
});

test('stored address list meets the touch floor', async ({ page }) => {
  const stored = { ...CLIENT_SETTINGS, addressesAreDefault: false, addresses: ['https://minuspod.example.com', 'http://192.168.1.50:8000'] };
  const { section, width } = await runSection(page, '-stored', stored);
  await expect(section.getByRole('list', { name: 'Addresses in order of use' })).toBeVisible();
  await scrollTo(page, section.getByRole('heading', { name: 'Addresses' }), 70);
  expect(await noOverflow(page)).toBe(true);
  await expectTouchFloor(page, section);
  await shoot(page, `server-stored-${width}`);
});

test('removal confirmation fits the viewport and meets the touch floor', async ({ page }) => {
  const { alex, width } = await runSection(page);
  await alex.getByRole('button', { name: 'Remove Pixel 9' }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByRole('checkbox', { name: 'Also remove the devices it paired' })).toBeVisible();
  await page.waitForTimeout(250);
  const box = (await dialog.boundingBox())!;
  const view = page.viewportSize()!;
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(view.width);
  expect(box.y + box.height).toBeLessThanOrEqual(view.height);
  expect(await noOverflow(page)).toBe(true);
  await expectTouchFloor(page, dialog);
  if (await isCoarse(page)) expect((await dialog.getByRole('checkbox').locator('xpath=ancestor::label').boundingBox())!.height).toBeGreaterThanOrEqual(43.5);
  await shoot(page, `remove-device-${width}`);
});

test('dark mode at 390', async ({ page }, info) => {
  test.skip(info.project.name !== 'phone-390', 'one width is enough for dark mode');
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.addInitScript(() => localStorage.setItem('theme', 'dark'));
  await runDialog(page, '-dark');
});
