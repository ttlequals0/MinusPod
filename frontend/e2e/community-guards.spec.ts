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
const community = (id: number, protectedFromSync: number) => ({
  id, scope: 'global', network_id: null, podcast_id: null, podcast_name: null, dai_platform: null,
  text_template: 'This episode is brought to you by Acme. Visit acme dot com slash show for twenty percent off.',
  intro_variants: '[]', outro_variants: '[]', sponsor: 'Acme', confirmation_count: 5, false_positive_count: 0,
  last_matched_at: '2026-10-01T00:00:00Z', created_at: '2026-09-01T00:00:00Z', created_from_episode_id: null,
  is_active: true, can_split: false, disabled_at: null, disabled_reason: null, created_by: 'community',
  source: 'community', community_id: `abc1234${id}`, version: 2, protected_from_sync: protectedFromSync,
  category: 'sponsor', trust: 'trusted',
});
const PATTERNS = [community(1, 0), community(2, 1), { ...community(3, 0), source: 'local', community_id: null, created_by: 'auto' }];
const SNAPSHOTS = [
  { id: 7, takenAt: '2026-11-30T03:00:00Z', patternCount: 412, cursor: '31' },
  { id: 6, takenAt: '2026-11-23T03:00:00Z', patternCount: 398, cursor: '30' },
  { id: 5, takenAt: '2026-11-16T03:00:00Z', patternCount: 391, cursor: '29' },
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
    else if (p === '/community-patterns/sync-status') body = { ...SETTINGS, communityPatternsMatchingEnabled: matching };
    else if (p === '/patterns') body = { patterns: PATTERNS };
    else if (p === '/patterns/stats') {
      body = { total: 3, active: 3, inactive: 0, by_scope: { global: 3, network: 0, platform: 0, podcast: 0 }, no_sponsor: 0, never_matched: 0, stale_count: 0,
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
      body: JSON.stringify({ restored: 400, reinserted: 12, reinsertedNewId: 2, removed: 3, skippedProtected: 1 }) });
  });
  await openSection(page);
  const history = page.getByRole('heading', { name: 'Sync history' });
  await expect(page.getByRole('button', { name: /Restore the snapshot/ })).toHaveCount(3);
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
  const result = page.getByRole('status').filter({ hasText: 'Restored 400 patterns in place' });
  await expect(result).toBeVisible();
  await expect(result).toHaveText('Restored 400 patterns in place. Added back 12 removed patterns (2 under a new id). Removed 3 patterns the sync added. Left 1 protected pattern as it was.');
  await result.evaluate((el) => el.scrollIntoView({ block: 'center' }));
  await page.waitForTimeout(300);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  const resultBox = (await result.boundingBox())!;
  expect(resultBox.x + resultBox.width).toBeLessThanOrEqual(page.viewportSize()!.width);
  await shoot(page, 'g3-result');
  expect(restored).toContain('/snapshots/7/restore');
});

for (const matching of [true, false]) {
  test(`kill switch ${matching ? 'on' : 'off'}: toggle in settings and the Patterns page`, async ({ page }) => {
    await mockApi(page, matching);
    let sent: unknown = null;
    await page.route('**/api/v1/settings/community-sync', async (route) => {
      if (route.request().method() === 'PUT') {
        sent = route.request().postDataJSON();
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ...SETTINGS, communityPatternsMatchingEnabled: !matching }) });
      }
      return route.fallback();
    });
    await openSection(page);
    const toggle = page.getByRole('switch', { name: 'Use community patterns to find ads' });
    await expect(toggle).toHaveAttribute('aria-checked', String(matching));
    await toggle.evaluate((el) => el.scrollIntoView({ block: 'center' }));
    await page.waitForTimeout(300);
    await shoot(page, `g4-settings-${matching ? 'on' : 'off'}`);
    const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
    const toggleBox = await box(toggle);
    record(page, `g4-toggle-${matching ? 'on' : 'off'}`, { toggle: toggleBox, coarsePointer: coarse });
    if (coarse) expect(toggleBox.height).toBeGreaterThanOrEqual(44);
    await toggle.click();
    await expect.poll(() => sent).toEqual({ communityPatternsMatchingEnabled: !matching });

    await page.goto('patterns');
    const banner = page.getByText(/Synced patterns are not used to find ads/);
    if (matching) await expect(banner).toHaveCount(0);
    else {
      await expect(banner).toBeVisible();
      await expect(page.getByText('Not used for matching').locator('visible=true')).toHaveCount(1);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    await shoot(page, `g4-patterns-${matching ? 'on' : 'off'}`);
    if (!matching) {
      const badge = page.getByText('Not used for matching').locator('visible=true');
      await badge.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await page.waitForTimeout(300);
      await shoot(page, 'g4-patterns-off-badge');
    }
  });
}

test('merge suggestion that mixes local and community rows is disabled and explains why', async ({ page }) => {
  await mockApi(page);
  const cluster = (members: { id: number; source: string }[]) => ({
    sponsor_id: 1, sponsor: 'Acme', suggested_keep_id: members[0].id, pattern_ids: members.map((m) => m.id),
    count: members.length, result_intro_variant_count: 2, result_outro_variant_count: 1,
    members: members.map((m) => ({ ...m, text_template: 'This episode is brought to you by Acme. Visit acme dot com.',
      confirmation_count: 2, false_positive_count: 0, category: 'sponsor' })),
  });
  await page.route('**/api/v1/patterns/merge-suggestions', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ suggestions: [
      cluster([{ id: 1, source: 'local' }, { id: 2, source: 'community' }]),
      cluster([{ id: 3, source: 'local' }, { id: 4, source: 'local' }]),
    ] }),
  }));
  await page.goto('patterns');
  const heading = page.getByRole('heading', { name: 'Merge suggestions' });
  await expect(heading).toBeVisible();
  const mixed = page.getByRole('button', { name: 'Merge 2 into 1' });
  await expect(mixed).toHaveCount(2);
  await expect(mixed.first()).toBeDisabled();
  await expect(mixed.nth(1)).toBeEnabled();
  await expect(page.getByText(/never merged with each other/)).toBeVisible();
  await heading.evaluate((el) => el.scrollIntoView({ block: 'start' }));
  await page.evaluate(() => window.scrollBy(0, -90));
  await page.waitForTimeout(300);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  await shoot(page, 'g5-merge-mixed');
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  record(page, 'g5', { disabledMerge: await box(mixed.first()), enabledMerge: await box(mixed.nth(1)), coarsePointer: coarse });
  if (coarse) expect((await box(mixed.first())).height).toBeGreaterThanOrEqual(44);
});
