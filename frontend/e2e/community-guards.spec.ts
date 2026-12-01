import { test, expect, type Locator, type Page, type Route } from '@playwright/test';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';

// Screenshots and measurements are written only when MINUSPOD_SHOTS names a directory.
const SHOTS = process.env.MINUSPOD_SHOTS;

const SETTINGS = {
  enabled: true, cron: '0 3 * * 0', lastRun: '2026-11-30T03:00:00Z', lastError: null, manifestVersion: '31',
  lastSummary: null, categories: ['sponsor', 'cross_promo'], categoryBreakdown: { sponsor: 312, cross_promo: 24 },
  communityPatternsMatchingEnabled: true,
};
const SNAPSHOTS = [
  { id: 7, takenAt: '2026-11-30T03:00:00Z', patternCount: 412, cursor: '31' },
  { id: 6, takenAt: '2026-11-23T03:00:00Z', patternCount: 398, cursor: '30' },
];

// Fills every required Settings key from its declared type so the real page renders.
function settingsFixture(): Record<string, unknown> {
  const src = readFileSync(path.resolve('src/api/types.ts'), 'utf8');
  const body = src.slice(src.indexOf('export interface Settings {')).split('\n}\n')[0];
  const fill: Record<string, unknown> = {
    SettingValue: { value: '', isDefault: true }, SettingValueNumber: { value: 1, isDefault: true },
    SettingValueBoolean: { value: false, isDefault: true }, SettingValueNumberOrNull: { value: null, isDefault: true },
    boolean: false, string: '', number: 1, 'string | null': null, WhisperBackend: 'local', LlmProvider: 'anthropic',
  };
  const out: Record<string, unknown> = {};
  for (const m of body.matchAll(/^ {2}(\w+): (.+?);/gm)) if (m[2] in fill) out[m[1]] = fill[m[2]];
  return Object.assign(out, {
    segmentCategoryActions: { value: {}, isDefault: true }, jitBlockedUserAgents: { value: [], isDefault: true },
    modelPricingOverrides: { value: {}, isDefault: true }, llmEnabled: true, defaults: {},
  });
}

async function mockApi(page: Page, matching = true) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/auth/status') body = { passwordSet: true, authenticated: true };
    else if (p === '/settings/community-sync') body = { ...SETTINGS, communityPatternsMatchingEnabled: matching };
    else if (p === '/community-patterns/snapshots') body = { snapshots: SNAPSHOTS };
    else if (p === '/patterns') body = { patterns: [] };
    else if (p === '/patterns/stats') {
      body = { total: 0, active: 0, inactive: 0, by_scope: {}, no_sponsor: 0, never_matched: 0, stale_count: 0,
        high_false_positive_count: 0, stale_patterns: [], no_sponsor_patterns: [], high_false_positive_patterns: [] };
    } else if (p === '/settings') body = settingsFixture();
    else if (p === '/settings/providers') body = { cryptoReady: true };
    else if (p === '/failover') body = { targets: {}, probes: {}, policy: {}, events: [] };
    else if (p === '/settings/whisper-models') body = { models: [] };
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

async function box(loc: Locator) {
  const b = (await loc.boundingBox())!;
  return { width: Math.round(b.width * 10) / 10, height: Math.round(b.height * 10) / 10 };
}

async function shoot(page: Page, name: string) {
  if (!SHOTS) return;
  const width = page.viewportSize()!.width;
  mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: path.join(SHOTS, `${name}-${width}.png`), fullPage: false });
}

function record(page: Page, name: string, data: unknown) {
  if (!SHOTS) return;
  const width = page.viewportSize()!.width;
  mkdirSync(SHOTS, { recursive: true });
  writeFileSync(path.join(SHOTS, `m-${name}-${width}.json`), JSON.stringify(data, null, 1));
}

async function openSection(page: Page) {
  await page.goto('settings');
  const header = page.getByRole('button', { name: /Community patterns/ }).first();
  for (const tab of ['Detection', 'Data and security', 'Output', 'General']) {
    if (await header.count()) break;
    await page.getByRole('navigation', { name: 'Settings categories' }).getByRole('button', { name: new RegExp(`^${tab}`) }).click();
  }
  await header.scrollIntoViewIfNeeded();
  if ((await header.getAttribute('aria-expanded')) !== 'true') await header.click();
}

test('sync history lists snapshots and restores through a confirm dialog', async ({ page }) => {
  await mockApi(page);
  let restored: string | null = null;
  await page.route('**/api/v1/community-patterns/snapshots/*/restore', async (route) => {
    restored = route.request().url();
    await route.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ restored: 400, reinserted: 12, reinsertedNewId: 0, removed: 0, skippedProtected: 1 }) });
  });
  await openSection(page);
  const history = page.getByRole('heading', { name: 'Sync history' });
  await expect(page.getByRole('button', { name: /Restore the snapshot/ })).toHaveCount(2);
  await page.waitForTimeout(500);
  await history.evaluate((el) => el.scrollIntoView({ block: 'start' }));
  await page.evaluate(() => window.scrollBy(0, -90));
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  await shoot(page, 'g3-history');
  const restore = page.getByRole('button', { name: /Restore the snapshot/ }).first();
  await restore.click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  await shoot(page, 'g3-confirm');
  const dialogButtons = { cancel: await box(dialog.getByRole('button', { name: 'Cancel' })), confirm: await box(dialog.getByRole('button', { name: 'Restore' })) };
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  record(page, 'g3', { restoreButton: await box(restore), dialogButtons, coarsePointer: coarse });
  if (coarse) {
    for (const b of [await box(restore), dialogButtons.cancel, dialogButtons.confirm]) expect(b.height).toBeGreaterThanOrEqual(44);
  }
  await dialog.getByRole('button', { name: 'Restore' }).click();
  await expect(page.getByRole('status').filter({ hasText: 'Restored 400 patterns' })).toBeVisible();
  expect(restored).toContain('/snapshots/7/restore');
});
