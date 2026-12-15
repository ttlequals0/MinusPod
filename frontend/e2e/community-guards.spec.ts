import { test, expect, type Locator, type Page, type Route } from '@playwright/test';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';

// Screenshots and measurements are written only when MINUSPOD_SHOTS names a directory.
const SHOTS = process.env.MINUSPOD_SHOTS;

const SETTINGS = {
  consent: 'neither', consentPromptMoved: false, enabled: false, serverUrl: 'https://patterns.example.com', frequency: 'daily',
  nextSyncAt: null, lastRun: '2026-11-30T03:00:00Z', lastSuccessAt: null, lastChanged: null, lastError: null,
  lastSummary: null, cursor: 0, categories: ['sponsor', 'cross_promo'], categoryBreakdown: { sponsor: 2, cross_promo: 0 },
  instanceIdSet: false, publicSubmitterId: null, cryptoReady: true, serverContract: null, writesPaused: null, running: false,
  communityPatternsMatchingEnabled: true, communitySnapshotsKeep: 3,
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
  { id: 7, takenAt: '2026-11-30T03:00:00Z', patternCount: 2, cursor: '31' },
  { id: 6, takenAt: '2026-11-23T03:00:00Z', patternCount: 2, cursor: '30' },
  { id: 5, takenAt: '2026-11-16T03:00:00Z', patternCount: 1, cursor: '29' },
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

async function mockApi(page: Page, matching = true, snapshots = SNAPSHOTS, overrides: Record<string, unknown> = {}) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/auth/status') body = { passwordSet: true, authenticated: true };
    else if (p === '/settings/community-sync') body = { ...SETTINGS, ...overrides, communityPatternsMatchingEnabled: matching };
    else if (p === '/community-patterns/snapshots') body = { snapshots };
    else if (p === '/community-patterns/sync-status') body = { ...SETTINGS, ...overrides, communityPatternsMatchingEnabled: matching };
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
  const header = page.getByRole('button', { name: /AdSieve \(Beta\)/ }).first();
  for (const tab of ['Detection', 'Data and security', 'Output', 'General']) {
    if (await header.count()) break;
    await page.getByRole('navigation', { name: 'Settings categories' }).getByRole('button', { name: new RegExp(`^${tab}`) }).click();
  }
  await header.scrollIntoViewIfNeeded();
  if ((await header.getAttribute('aria-expanded')) !== 'true') await header.click();
  // Opening animates max-height for 300 ms inside a clipped box that scrolls to a focused field; a click in that window can lose its mouseup.
  await expect(page.locator('#adsieve > div').last()).toHaveCSS('max-height', 'none');
}

test('sync history lists snapshots and restores through a confirm dialog', async ({ page }) => {
  await mockApi(page);
  let restored: string | null = null;
  await page.route('**/api/v1/community-patterns/snapshots/*/restore', async (route) => {
    restored = route.request().url();
    await route.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify({ restored: 1, reinserted: 1, reinsertedNewId: 0, removed: 0, skippedProtected: 1 }) });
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
  const result = page.getByRole('status').filter({ hasText: 'Restored 1 pattern' });
  await expect(result).toBeVisible();
  await expect(result).toHaveText('Restored 1 pattern. Re-added 1, removed 0, skipped 1 protected.');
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
    await page.getByRole('button', { name: /AdSieve \(Beta\)/ }).first().evaluate((el) => el.scrollIntoView({ block: 'start' }));
    await page.evaluate(() => window.scrollBy(0, -90));
    await page.waitForTimeout(300);
    await expect(page.getByRole('radiogroup', { name: 'AdSieve sharing' })).toBeVisible();
    await shoot(page, `adsieve-section-top-${matching ? 'on' : 'off'}`);
    const toggle = page.getByRole('switch', { name: 'Use AdSieve patterns to find ads' });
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
    const banner = page.getByText(/is off, so AdSieve patterns are not matched/);
    if (matching) await expect(banner).toHaveCount(0);
    else {
      await expect(banner).toBeVisible();
      await expect(page.getByText('Not used').locator('visible=true')).toHaveCount(1);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    await shoot(page, `g4-patterns-${matching ? 'on' : 'off'}`);
    if (!matching) {
      const badge = page.getByText('Not used').locator('visible=true');
      await badge.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      expect(await badge.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
      await expect(badge.locator('xpath=..')).toHaveAttribute('title', '"Use AdSieve patterns to find ads" is off');
      await page.waitForTimeout(300);
      await shoot(page, 'g4-patterns-off-badge');
    }
  });
}

for (const withCopies of [true, false]) {
  test(`Copies to keep ${withCopies ? 'with copies' : 'with no copies'}`, async ({ page }) => {
    await mockApi(page, true, withCopies ? SNAPSHOTS : []);
    let sent: unknown = null;
    await page.route('**/api/v1/settings/community-sync', async (route) => {
      if (route.request().method() === 'PUT') {
        sent = route.request().postDataJSON();
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ...SETTINGS, communitySnapshotsKeep: 2 }) });
      }
      return route.fallback();
    });
    await openSection(page);
    const select = page.getByLabel('Copies to keep');
    await expect(select).toHaveValue('3');
    await expect(page.getByText('Saved before each sync that changes patterns.', { exact: true })).toBeVisible();
    if (withCopies) await expect(page.getByRole('button', { name: /Restore the snapshot/ })).toHaveCount(3);
    else await expect(page.getByText('No copies yet.', { exact: true })).toBeVisible();
    await page.waitForTimeout(500);
    await page.getByRole('heading', { name: 'Sync history' }).evaluate((el) => el.scrollIntoView({ block: 'start' }));
    await page.evaluate(() => window.scrollBy(0, -90));
    await page.waitForTimeout(300);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
    const selectBox = await box(select);
    record(page, `keep-${withCopies ? 'copies' : 'empty'}`, { select: selectBox, coarsePointer: coarse });
    if (coarse) expect(selectBox.height).toBeGreaterThanOrEqual(44);
    await shoot(page, `keep-${withCopies ? 'copies' : 'empty'}`);
    await select.selectOption('2');
    await expect.poll(() => sent).toEqual({ communitySnapshotsKeep: 2 });
  });
}

test('purge control uses the AdSieve wording', async ({ page }) => {
  await mockApi(page);
  await openSection(page);
  const heading = page.getByRole('heading', { name: 'Remove all AdSieve patterns' });
  await expect(page.getByText('Deletes every AdSieve pattern on this instance, including protected ones, and the sync history. Your own patterns are kept.')).toBeVisible();
  const button = page.getByRole('button', { name: 'Remove all AdSieve patterns' });
  await page.waitForTimeout(500);
  await heading.evaluate((el) => el.scrollIntoView({ block: 'center' }));
  await page.waitForTimeout(300);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  const buttonBox = await box(button);
  record(page, 'purge', { button: buttonBox, coarsePointer: coarse });
  if (coarse) expect(buttonBox.height).toBeGreaterThanOrEqual(44);
  await shoot(page, 'adsieve-purge');
});

test('Patterns header has no sync button and does not overflow', async ({ page }) => {
  await mockApi(page);
  await page.goto('patterns');
  await expect(page.getByRole('button', { name: 'Import' })).toBeVisible();
  await expect(page.getByRole('button', { name: /Synced/ })).toHaveCount(0);
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.waitForTimeout(300);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  await shoot(page, 'patterns-header');
});

// Elements in the table whose text is wider than their box, ignoring the sponsor cell (its name and snippet truncate by design).
const clippedInTable = (page: Page) => page.evaluate(() => [...document.querySelectorAll('table thead th, table thead th *, table tbody td:not(:nth-child(4)) *')].filter((el) => {
  const range = document.createRange();
  range.selectNodeContents(el);
  return el.clientWidth > 0 && (el.scrollWidth > el.clientWidth || range.getBoundingClientRect().width > el.getBoundingClientRect().width + 0.05);
}).map((el) => `${el.tagName} ${el.textContent}`));

test('patterns table shows the top state badge with a +N control and clips nothing at its smallest and widest widths', async ({ page }) => {
  test.skip(page.viewportSize()!.width < 1280, 'the table replaces the cards from 1280 px');
  await mockApi(page);
  const worst = { ...community(4, 1), adsieveEditState: 'edited', community_removal_reason: 'withdrawn', community_submit_result: 'variant', created_by: 'user' };
  const rejected = { ...community(5, 0), community_submit_result: 'rejected' };
  await page.route(/\/api\/v1\/patterns(\?.*)?$/, (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ patterns: [...PATTERNS, worst, rejected] }) }));
  for (const width of [1280, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto('patterns');
    const table = page.getByRole('table');
    await expect(table).toBeVisible();
    const row = table.getByRole('row').filter({ hasText: '#4' });
    await expect(row.getByText('Removed: withdrawn')).toBeVisible();
    await expect(row.getByText('Edited')).toHaveCount(0);
    const toggle = row.getByRole('button', { name: '3 more: Edited, Submitted as a variant, Manual' });
    await expect(toggle).toHaveText('+3');
    expect(await clippedInTable(page)).toEqual([]);
    await toggle.click();
    for (const text of ['Removed: withdrawn', 'Edited', 'Submitted as a variant', 'Manual']) await expect(row.getByText(text, { exact: true })).toBeVisible();
    const less = row.getByRole('button', { name: 'Show less' });
    await expect(less).toHaveAttribute('aria-expanded', 'true');
    expect(await clippedInTable(page)).toEqual([]);
    await less.click();
    await expect(row.getByText('Edited')).toHaveCount(0);
    expect(await clippedInTable(page)).toEqual([]);
    // Every category option must fit the select's content box (width minus both paddings, which hold the chevron).
    const select = await page.evaluate(() => {
      const sel = document.querySelector('table tbody select') as HTMLSelectElement;
      const cs = getComputedStyle(sel);
      const ctx = document.createElement('canvas').getContext('2d')!;
      ctx.font = `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
      const avail = sel.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
      return { avail, widest: Math.max(...[...sel.options].map((o) => ctx.measureText(o.textContent ?? '').width)) };
    });
    expect(select.widest).toBeLessThanOrEqual(select.avail);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  }
});

const LONG_HOST = 'https://a-very-long-subdomain-name.patterns.example.org:8443';

for (const consent of ['contribute', 'receive'] as const) {
  test(`changing the server asks first (${consent})`, async ({ page }) => {
    const width = Number(process.env.MINUSPOD_WIDTH);
    if (width) await page.setViewportSize({ width, height: width < 768 ? 844 : 1000 });
    await mockApi(page, true, SNAPSHOTS, { consent, enabled: true, instanceIdSet: consent === 'contribute' });
    let sent: unknown = null;
    await page.route('**/api/v1/settings/community-sync', async (route) => {
      if (route.request().method() === 'PUT') {
        sent = route.request().postDataJSON();
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ...SETTINGS, consent, enabled: true }) });
      }
      return route.fallback();
    });
    await openSection(page);
    const input = page.getByLabel('Server URL');
    await input.fill(LONG_HOST);
    const save = page.getByRole('button', { name: 'Save URL' });
    await save.click();
    const dialog = page.getByRole('dialog', { name: 'Change the AdSieve server?' });
    await expect(dialog).toBeVisible();
    expect(sent).toBeNull();
    await expect(dialog).toContainText('a-very-long-subdomain-name.patterns.example.org:8443');
    await page.waitForTimeout(300);
    await shoot(page, `server-confirm-${consent}`);
    const cancel = dialog.getByRole('button', { name: 'Cancel' });
    const confirm = dialog.getByRole('button', { name: 'Change server' });
    const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
    const buttons = { cancel: await box(cancel), confirm: await box(confirm) };
    record(page, `server-confirm-${consent}`, { buttons, coarsePointer: coarse });
    if (coarse) for (const b of Object.values(buttons)) expect(b.height).toBeGreaterThanOrEqual(44);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    expect(await dialog.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    await expect(input).toHaveValue(LONG_HOST);
    await expect(save).toBeFocused();
    expect(sent).toBeNull();
    await save.click();
    await dialog.getByRole('button', { name: 'Change server' }).click();
    await expect.poll(() => sent).toEqual({ serverUrl: LONG_HOST });
  });
}
