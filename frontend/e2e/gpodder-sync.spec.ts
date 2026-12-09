import { test, expect, type Page, type Route } from '@playwright/test';
import { settingsFixture } from './fixtures/settings-page';
import { shoot } from './fixtures/shots';
import { sharedStub } from './fixtures/stubs';

const KEY_WARNING = /Authenticated feeds are on\. Each pushed URL contains your feed key/;
const defaults = {
  enabled: false, serverUrl: '', username: '', deviceId: 'minuspod', targetDevices: [],
  syncSubscribed: true, syncYoutube: true, syncLocal: false, syncRecents: false, replaceOriginals: false,
  settleSeconds: 30, fullCheckHours: 24,
};
const idle = { state: 'idle', blockedReason: null, lastSuccessAt: new Date(Date.now() - 120_000).toISOString(), lastError: null, nextAttemptAt: null, pushed: { phone: 42, laptop: 42 } };
const configured = {
  ...defaults, enabled: true, serverUrl: 'https://sync.example.com', username: 'alice', targetDevices: ['phone', 'laptop'],
  passwordConfigured: true, feedAuthEnabled: false, status: idle, defaults,
};
const devices = { devices: [
  { id: 'minuspod', caption: 'MinusPod', type: 'server' },
  { id: 'phone', caption: 'Phone running AntennaPod with a long caption', type: 'mobile' },
  { id: 'laptop', caption: 'Laptop', type: 'laptop' },
] };

async function mockApi(page: Page, gpodder: Record<string, unknown>, extraSettings: Record<string, unknown> = {}) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/settings') body = { ...settingsFixture(), ...extraSettings };
    else if (p === '/settings/gpodder') body = gpodder;
    else if (p === '/settings/gpodder/devices') body = devices;
    else if (p === '/settings/gpodder/sync') body = { ran: true, ok: true, detail: 'ok', devices: { phone: { added: 3, removed: 1, error: null }, laptop: { added: 2, removed: 0, error: null } } };
    else if (p === '/settings/whisper-models') body = { models: [] };
    else if (p === '/settings/processing-timeouts') body = { softTimeoutSeconds: 3600, hardTimeoutSeconds: 7200, defaults: { softTimeoutSeconds: 3600, hardTimeoutSeconds: 7200 }, limits: { softMin: 300, hardMax: 86400 } };
    else if (p === '/settings/webhooks') body = { webhooks: [] };
    else if (p === '/auth/tokens') body = { tokens: [] };
    else if (p === '/feeds') body = { feeds: [{ slug: 'example-podcast', title: 'Example Podcast' }], lastRefreshCompletedAt: null };
    else if (p === '/feeds/problems' || p.endsWith('/problems')) body = { count: 0, threshold: 3, problems: [] };
    body ??= sharedStub(p);
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

async function openSection(page: Page) {
  await page.addInitScript(() => localStorage.setItem('settings-section-gpodder-sync', 'true'));
  await page.goto('settings#gpodder-sync');
  const section = page.locator('[data-search-key="settings-section-gpodder-sync"]');
  await expect(section.getByRole('button', { name: 'Save' })).toBeVisible({ timeout: 15_000 });
  await section.scrollIntoViewIfNeeded();
  await page.waitForTimeout(400);
  return section;
}

const noOverflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

async function expectTargets(page: Page, section: ReturnType<Page['locator']>) {
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  if (!coarse) return;
  const failures: string[] = [];
  for (const el of await section.locator('button:visible, [role=switch]:visible, input:visible').all()) {
    if (await el.getAttribute('aria-expanded') !== null) continue;
    const box = await el.boundingBox();
    if (box && box.height < 44) failures.push(`${(await el.innerText().catch(() => '')).trim() || (await el.getAttribute('aria-label')) || (await el.getAttribute('id'))}: ${box.height}px`);
  }
  expect(failures).toEqual([]);
}

// Scrolls so the given heading sits near the top, then takes the viewport capture.
async function capture(page: Page, section: ReturnType<Page['locator']>, name: string, anchor?: string) {
  const width = page.viewportSize()!.width;
  const target = anchor ? section.getByText(anchor, { exact: true }).first() : section;
  await target.evaluate((el) => window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 90, behavior: 'instant' }));
  await page.waitForTimeout(250);
  await shoot(page, `${name}-${width}`);
}

test('configured and idle section with two devices', async ({ page }) => {
  await mockApi(page, configured);
  const section = await openSection(page);
  await expect(section.getByRole('checkbox', { name: 'Laptop (laptop)' })).toBeVisible();
  await expect(section.getByRole('checkbox', { name: /Phone running AntennaPod with a long caption \(phone\)/ })).toBeChecked();
  await expect(section.getByRole('checkbox', { name: /minuspod\)/ })).toHaveCount(0);
  await expect(section.getByText('Last sync 2m ago, 42 feeds on 2 devices')).toBeVisible();
  await expect(section.getByText(KEY_WARNING)).toHaveCount(0);
  await expect(section.getByText(/On servers that keep one list per account, it is removed for every device\./)).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
  await expectTargets(page, section);
  await capture(page, section, 'a-configured-top');
  await capture(page, section, 'a-configured-bottom', 'Wait after a change (seconds)');
});

test('blocked by an unset BASE_URL', async ({ page }) => {
  await mockApi(page, { ...configured, status: { ...idle, state: 'blocked', blockedReason: 'base_url_unset', lastSuccessAt: null } });
  const section = await openSection(page);
  await expect(section.getByText(/Set BASE_URL to the public address of this server/)).toBeVisible();
  await expect(section.getByText('Never synced')).toBeVisible();
  await expect(section.getByRole('button', { name: 'Sync now' })).toBeDisabled();
  expect(await noOverflow(page)).toBe(true);
  await expectTargets(page, section);
  await capture(page, section, 'b-blocked-top');
});

test('feed key warning and plain HTTP warning', async ({ page }) => {
  await mockApi(page, { ...configured, serverUrl: 'http://192.168.1.20:8080', feedAuthEnabled: true, status: { ...idle, lastError: 'device_not_found:old-tablet', state: 'error' } });
  const section = await openSection(page);
  await expect(section.getByText(KEY_WARNING)).toBeVisible();
  await expect(section.getByText('This connection is not encrypted. The password is sent in clear text.')).toBeVisible();
  await expect(section.getByText('Device old-tablet was not found on the server.')).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
  await expectTargets(page, section);
  await capture(page, section, 'c-warnings-top');
});

test('Sync now shows a sentence', async ({ page }) => {
  await mockApi(page, configured);
  const section = await openSection(page);
  await section.getByRole('button', { name: 'Sync now' }).click();
  await expect(section.getByText('Sync finished. 5 added, 1 removed.')).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
  await expectTargets(page, section);
  await capture(page, section, 'e-synced', 'Sync finished. 5 added, 1 removed.');
});

test('changing the username asks for the password again', async ({ page }) => {
  await mockApi(page, configured);
  const section = await openSection(page);
  const username = section.getByLabel('Username');
  await username.fill('bob');
  await expect(section.getByText('Enter the password again to change the server or username.')).toBeVisible();
  await expect(section.getByRole('button', { name: 'Save' })).toBeDisabled();
  expect(await noOverflow(page)).toBe(true);
  await expectTargets(page, section);
  await capture(page, section, 'f-password-required', 'Server URL');
  await section.getByLabel('Password').fill('pw');
  await expect(section.getByRole('button', { name: 'Save' })).toBeEnabled();
});

test('authenticated feeds confirm warns when gPodder sync is on', async ({ page }) => {
  await mockApi(page, configured, {
    feedAuthEnabled: { value: true, isDefault: false }, feedAuthKey: 'example-feed-key-0123456789abcdef',
  });
  await page.addInitScript(() => localStorage.setItem('settings-section-authenticated-feeds', 'true'));
  await page.goto('settings');
  await page.getByRole('button', { name: 'Data and security' }).click();
  const regenerate = page.getByRole('button', { name: 'Regenerate key' });
  await regenerate.scrollIntoViewIfNeeded();
  await regenerate.click();
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByText(/gPodder sync is on\. Changing the feed key changes every feed URL/)).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  if (coarse) for (const b of await dialog.getByRole('button').all()) expect((await b.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  await page.waitForTimeout(250);
  await shoot(page, `d-confirm-${page.viewportSize()!.width}`);
});
