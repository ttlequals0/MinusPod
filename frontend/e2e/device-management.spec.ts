import { test, expect, type Locator, type Page } from '@playwright/test';
import { PROFILES, settingsPageApi } from './fixtures/settings-page-api';
import { shoot } from './fixtures/shots';
import { expectTargets, noOverflow } from './fixtures/settings-section';

const DEVICES = [
  { deviceId: 'd1', type: 'device', name: 'Pixel 9', appId: 'com.example.player', appVersion: '2.1.0', createdAt: 1, lastSeenAt: Date.now() - 300_000, pairedBy: { source: 'web_ui' } },
  { deviceId: 'd2', type: 'device', name: 'Living room tablet', appId: 'com.example.player', appVersion: '2.0.3', createdAt: 2, lastSeenAt: Date.now() - 86_400_000, pairedBy: { source: 'device', deviceId: 'd1', deviceName: 'Pixel 9' } },
];
const CLIENT_SETTINGS = {
  serverName: 'MinusPod',
  addresses: ['https://minuspod.example.com'],
  addressesAreDefault: true,
  retentionProtectInUse: true,
  retentionProtectDays: 30,
  limits: {
    profiles: 50, devicesPerProfile: 25, itemsPerProfile: 200_000, itemBytesPerProfile: 67_108_864,
    statisticsRowsPerProfile: 1_000_000, eventRetentionDays: 30, pairingCodeMinutes: 10, pairingPinAttempts: 5,
    requestsPerDay: 50, latestPerRequest: 10, newFeedsPerDay: 50,
  },
};

const THREE_PROFILES = [
  ...PROFILES,
  { id: 3, username: 'sam-r', displayName: 'Sam', createdAt: 1_700_000_000_000, deviceCount: 0, requestsToday: 50 },
];

const mockApi = (page: Page, clientSettings: unknown = CLIENT_SETTINGS, profiles = PROFILES) => settingsPageApi(page, (p) => {
  if (/^\/profiles\/\d+\/devices$/.test(p)) return { body: { devices: p.startsWith('/profiles/2/') ? DEVICES : [] } };
  if (/^\/profiles\/\d+\/pairing$/.test(p)) {
    return {
      status: 201,
      body: {
        username: 'alex-k', pin: '482916', expiresAt: Date.now() + 9 * 60_000 + 42_000,
        qrPayload: { v: 1, serverId: '0d6f2a3e-8c1b-4f5e-9a7d-2b3c4d5e6f70', addresses: CLIENT_SETTINGS.addresses, qrToken: 'q'.repeat(43) },
      },
    };
  }
  if (p === '/settings/client') return { body: clientSettings };
}, profiles);

const SECTION_KEYS = ['device-profiles', 'device-server', 'device-limits', 'device-episodes-in-use'];

async function openSection(page: Page) {
  await page.addInitScript((keys) => keys.forEach((k) => localStorage.setItem(`settings-section-${k}`, 'true')), SECTION_KEYS);
  await page.goto('settings#device-management');
  const section = page.locator('[data-settings-category="device"]');
  await expect(section.getByText('Alex', { exact: true })).toBeVisible({ timeout: 15_000 });
  await expect(section.getByLabel('Server name')).toHaveValue('MinusPod');
  await page.waitForTimeout(400);
  return section;
}

const isCoarse = (page: Page) => page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);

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
  await expectTargets(page, section);
  await scrollTo(page, section.getByRole('heading', { name: 'Profiles' }), 70);
  await shoot(page, `section-profiles-${width}${suffix}`);
  await scrollTo(page, section.getByRole('heading', { name: 'Server' }), 70);
  await shoot(page, `section-server-${width}${suffix}`);
  await scrollTo(page, section.getByRole('heading', { name: 'Limits' }), 70);
  await shoot(page, `section-limits-${width}${suffix}`);
  await scrollTo(page, section.getByRole('heading', { name: 'Episodes in use' }), 70);
  await shoot(page, `section-episodes-in-use-${width}${suffix}`);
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
  await expectTargets(page, dialog);
  await shoot(page, `pairing-dialog-${width}${suffix}`);
}

test('section: no sideways scroll, touch floor, screenshots', async ({ page }) => {
  await runSection(page);
});

test('limits block: eleven fields, no sideways scroll, touch floor', async ({ page }) => {
  await mockApi(page);
  const section = await openSection(page);
  const width = page.viewportSize()!.width;
  const limits = section.locator('form', { has: page.getByRole('button', { name: 'Save limits' }) });
  await expect(limits.getByRole('spinbutton')).toHaveCount(11);
  for (const label of ['Sync items per profile', 'Stored item size per profile (bytes)', 'Statistics rows per profile', 'Change history retention (days)', 'Requests per profile per day', 'Latest episodes per request', 'New feeds per profile per day']) {
    await expect(limits.getByLabel(label)).toBeVisible();
  }
  await expect(limits.getByText(/resets at midnight in the server's time zone/)).toBeVisible();
  await scrollTo(page, section.getByRole('heading', { name: 'Limits' }), 70);
  expect(await noOverflow(page)).toBe(true);
  await expectTargets(page, limits);
  for (const input of await limits.getByRole('spinbutton').all()) {
    const box = (await input.boundingBox())!;
    expect(box.x + box.width).toBeLessThanOrEqual(page.viewportSize()!.width);
  }
  await shoot(page, `limits-${width}`, 'limits');
  await scrollTo(page, limits.getByLabel('Stored item size per profile (bytes)'), 200);
  await shoot(page, `limits-more-${width}`, 'limits');
  await scrollTo(page, limits.getByLabel('Requests per profile per day'), 200);
  await shoot(page, `limits-requests-${width}`, 'limits');
  await scrollTo(page, limits.getByLabel('New feeds per profile per day'), 200);
  await shoot(page, `limits-new-feeds-${width}`, 'limits');
  await limits.getByLabel('New feeds per profile per day').fill('501');
  await expect(limits.getByText('Enter a whole number from 1 to 500.')).toBeVisible();
  await limits.getByLabel('New feeds per profile per day').fill('50');
  await limits.getByLabel('Sync items per profile').fill('9999');
  await expect(limits.getByText('Enter a whole number from 10,000 to 2,000,000.')).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
  await shoot(page, `limits-invalid-${width}`, 'limits');
});

test('episodes in use: switch, days, save payload, no sideways scroll, touch floor', async ({ page }) => {
  await mockApi(page);
  const puts: unknown[] = [];
  page.on('request', (r) => { if (r.method() === 'PUT' && r.url().endsWith('/settings/client')) puts.push(r.postDataJSON()); });
  const section = await openSection(page);
  const width = page.viewportSize()!.width;
  const block = section.locator('form', { has: page.getByRole('button', { name: 'Save protection settings' }) });
  const sw = block.getByRole('switch', { name: 'Protect episodes in use from cleanup' });
  const days = block.getByLabel('Partly played within (days)');
  await expect(sw).toHaveAttribute('aria-checked', 'true');
  await expect(days).toHaveValue('30');
  await expect(block.getByText(/processed audio of these episodes/)).toBeVisible();
  await scrollTo(page, section.getByRole('heading', { name: 'Episodes in use' }), 70);
  expect(await noOverflow(page)).toBe(true);
  await expectTargets(page, block);
  await shoot(page, `retention-on-${width}`, 'retention-protect');
  await days.fill('0');
  await expect(block.getByText('Enter a whole number from 1 to 365.')).toBeVisible();
  await expect(block.getByRole('button', { name: 'Save protection settings' })).toBeDisabled();
  await days.fill('90');
  await sw.click();
  await expect(sw).toHaveAttribute('aria-checked', 'false');
  await expect(days).toBeDisabled();
  expect(await noOverflow(page)).toBe(true);
  await shoot(page, `retention-off-${width}`, 'retention-protect');
  await block.getByRole('button', { name: 'Save protection settings' }).click();
  await expect(block.getByText('Protection settings saved.')).toBeVisible();
  expect(puts).toEqual([{ retentionProtectInUse: false, retentionProtectDays: 90 }]);
});

test('profiles show requests against the limit and the reset dialog fits', async ({ page }) => {
  await mockApi(page, CLIENT_SETTINGS, THREE_PROFILES);
  let resets = 0;
  await page.route('**/api/v1/profiles/2/requests/reset', (route) => {
    resets += 1;
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ...THREE_PROFILES[1], requestsToday: 0 }) });
  });
  const section = await openSection(page);
  const width = page.viewportSize()!.width;
  await expect(section.getByText('0 of 50 requests today', { exact: true })).toBeVisible();
  await expect(section.getByText('12 of 50 requests today', { exact: true })).toBeVisible();
  const sam = section.locator('li', { hasText: 'sam-r' }).first();
  await expect(sam.getByText('50 of 50 requests today', { exact: true })).toBeVisible();
  await expect(sam.getByText('Limit reached')).toBeVisible();
  await expect(section.getByText('Limit reached')).toHaveCount(1);
  await scrollTo(page, section.getByRole('heading', { name: 'Profiles' }), 70);
  expect(await noOverflow(page)).toBe(true);
  await expectTargets(page, section);
  await shoot(page, `profiles-requests-${width}`, 'profiles');

  const alex = section.locator('li', { hasText: 'alex-k' }).first();
  await alex.getByRole('button', { name: 'Actions for Alex' }).click();
  await expect(page.getByRole('menuitem', { name: "Reset today's requests" })).toBeEnabled();
  await page.keyboard.press('Escape');
  await section.locator('li', { hasText: 'owner' }).first().getByRole('button', { name: 'Actions for Owner' }).click();
  await expect(page.getByRole('menuitem', { name: "Reset today's requests" })).toBeDisabled();
  await page.keyboard.press('Escape');

  await alex.getByRole('button', { name: 'Actions for Alex' }).click();
  await page.getByRole('menuitem', { name: "Reset today's requests" }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByText('Sets the requests that Alex made today to 0.')).toBeVisible();
  await page.waitForTimeout(250);
  const box = (await dialog.boundingBox())!;
  const view = page.viewportSize()!;
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.y).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(view.width);
  expect(box.y + box.height).toBeLessThanOrEqual(view.height);
  expect(await noOverflow(page)).toBe(true);
  await expectTargets(page, dialog);
  await shoot(page, `reset-dialog-${width}`, 'profiles');
  await dialog.getByRole('button', { name: 'Reset requests' }).click();
  await expect(dialog).toBeHidden();
  expect(resets).toBe(1);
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
  await expectTargets(page, section);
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
  await expectTargets(page, dialog);
  if (await isCoarse(page)) expect((await dialog.getByRole('checkbox').locator('xpath=ancestor::label').boundingBox())!.height).toBeGreaterThanOrEqual(43.5);
  await shoot(page, `remove-device-${width}`);
});

test('dark mode at 390', async ({ page }, info) => {
  test.skip(info.project.name !== 'phone-390', 'one width is enough for dark mode');
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.addInitScript(() => localStorage.setItem('theme', 'dark'));
  await runDialog(page, '-dark');
});

test('category nav: six categories, Device management selected, no sideways scroll, touch floor', async ({ page }) => {
  await mockApi(page);
  await page.goto('settings#device-management');
  const width = page.viewportSize()!.width;
  const nav = page.getByRole('navigation', { name: 'Settings categories' }).filter({ visible: true });
  await expect(nav.getByRole('button')).toHaveCount(6);
  await expect(nav.getByRole('button', { name: /^Device management/ })).toHaveAttribute('aria-current', 'true');
  await expect(page.locator('[data-settings-category="device"]').getByRole('heading', { name: 'Profiles' })).toBeVisible();
  await expect(page.locator('#device-profiles [aria-expanded="true"]')).toHaveCount(1);
  expect(await noOverflow(page)).toBe(true);
  await expectTargets(page, nav);
  await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'instant' }));
  await shoot(page, `category-nav-${width}`);
});

for (const anchor of SECTION_KEYS) {
  test(`anchor #${anchor} opens the Device management category and its section`, async ({ page }) => {
    await mockApi(page);
    await page.goto(`settings#${anchor}`);
    const card = page.locator(`#${anchor}`);
    await expect(card).toBeVisible();
    await expect(card.locator('[aria-expanded="true"]').first()).toBeVisible();
  });
}
