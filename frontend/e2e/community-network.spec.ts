import { test, expect, type Page, type Route } from '@playwright/test';
import { shoot, SHOTS } from './fixtures/shots';
import { sharedStub, sponsorRow, syncStatus } from './fixtures/stubs';
import { expectNoHorizontalScroll } from './fixtures/no-scroll';

// Placeholder data only. Shots are written when MINUSPOD_SHOTS names a directory.
const LOCAL = [
  sponsorRow(1, 'Acme', ['Acme Co'], 'Consumer goods'),
  sponsorRow(2, 'Widgetco', [], null),
  sponsorRow(3, 'Example Co', ['Example'], null, false),
];
const NETWORK = (status = 'ok') => ({
  status, fetchedAt: status === 'ok' ? '2026-12-05T10:30:00Z' : null,
  sponsors: status !== 'ok' ? [] : [
    { name: 'Acme', aliases: ['Acme Co'], patterns: 14, seed: true, localSponsorId: 1 },
    { name: 'Acmeco Holdings International Trading Company of Example Products', aliases: ['Acmeco', 'AcmecoHoldingsInternationalTradingCompanyAlias'], patterns: 5, seed: false, localSponsorId: null },
    { name: 'Ink', aliases: ['Inkwell'], patterns: 31, seed: true, localSponsorId: null },
    { name: 'Globex', aliases: [], patterns: 2, seed: false, localSponsorId: null },
  ],
});
const STATS = (status = 'ok') => ({
  status, fetchedAt: status === 'ok' ? '2026-12-05T10:30:00Z' : null,
  stats: status !== 'ok' ? null : {
    patterns: 12345, byTier: { all: 9000, network: 3000, ad_platform: 345 }, byCategory: { sponsor: 10000, intro: 1500, outro: 500, cross_promo: 345 },
    sponsors: 812, shows: 640, contributors: 77, activeUsers: 120,
    addedPerDay: ['2026-11-29', '2026-11-30', '2026-12-01', '2026-12-02', '2026-12-03', '2026-12-04', '2026-12-05'].map((date, i) => ({ date, patterns: [4, 0, 7, 1, 3, 2, 5][i] })),
    latestChange: { seq: 99, at: '2026-12-05T09:15:00Z' }, serverVersion: 'x', contractVersion: 'x',
  },
});
const ADSIEVE_STATS = {
  consent: 'contribute', enabled: true, contributing: true, adsCut: 128, secondsSaved: 9420, patternMatchedAds: 410,
  topSponsors: [{ sponsor: 'Acme', ads: 41 }, { sponsor: 'Ink', ads: 27 }], patternsHeld: 1840,
  patternsByCategory: [{ category: 'sponsor', patterns: 1320 }], patternsMatched: 212, patternsNeverMatched: 1628,
  upvotesSent: 31, downvotesSent: 6, downvoteReasons: [{ reason: 'not_an_ad', votes: 3 }],
  contributed: { created: 9, variant: 4, duplicate: 6, rejected: 2 }, protectedPatterns: 12, editedPatterns: 5, removedAfterKeeping: 2,
  since: '2026-12-03T00:00:00Z',
};

const TEXT = 'This episode is brought to you by Acme. Go to acme.example slash show and use code SHOW at checkout today.';
const PATTERN = {
  id: 101, scope: 'global', network_id: null, podcast_id: null, podcast_name: null, dai_platform: null, text_template: TEXT,
  intro_variants: '[]', outro_variants: '[]', sponsor: 'Acme', confirmation_count: 5, false_positive_count: 0,
  last_matched_at: '2026-10-01T00:00:00Z', created_at: '2026-09-01T00:00:00Z', created_from_episode_id: null, is_active: true,
  can_split: false, disabled_at: null, disabled_reason: null, created_by: 'auto', source: 'local', category: 'sponsor', trust: 'active',
};
const preview = (sponsor: string, warn: boolean) => ({
  ready: [101], ready_count: 1, warning_count: warn ? 1 : 0, rejected_count: 0, pattern_count: 1, omitted_count: 0,
  omitted_reasons: { disabled: 0, unused: 0, submitted: 0 },
  warnings: warn ? [{ id: 101, sponsor, warnings: [{ code: 'sponsor_spelling', message: 'AdSieve lists this sponsor as Acme Co', suggestion: 'Acme Co' }] }] : [],
  rejected: [], tiers: [{ id: 101, allowed: ['all'], narrowest: 'all' }],
  submissions: [{ id: 101, tier: 'all', body: { text_template: TEXT, sponsor, category: 'sponsor', source_language: 'en', tier: 'all' }, base: { sponsor: 'Acme', aliases: [] } }],
  dedupe: [{ id: 101, band: 'new', communityId: null, similarity: null }],
});

interface Mock { sponsorStatus?: string; statsStatus?: string; previews?: unknown[] }

async function mockApi(page: Page, { sponsorStatus = 'ok', statsStatus = 'ok', previews }: Mock = {}) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let status = 200;
    let body: unknown;
    if (p === '/sponsors') body = { sponsors: LOCAL };
    else if (p === '/community-patterns/network-sponsors') body = NETWORK(sponsorStatus);
    else if (p === '/community-patterns/network-stats') body = STATS(statsStatus);
    else if (p === '/stats/adsieve') body = ADSIEVE_STATS;
    else if (p === '/feeds') body = { feeds: [] };
    else if (p === '/settings/community-sync' || p === '/community-patterns/sync-status') body = syncStatus('contribute');
    else if (p === '/community-patterns/sync') body = { started: true };
    else if (p === '/patterns') body = { patterns: [PATTERN] };
    else if (p === '/patterns/stats') body = sharedStub(p, 1);
    else if (p === '/patterns/preview-export') {
      const sent = route.request().postDataJSON() as { overrides?: Record<string, { sponsor?: string }> };
      previews?.push(sent);
      body = preview(sent.overrides?.['101']?.sponsor ?? 'Acme', !sent.overrides?.['101']);
    } else if (p === '/feeds') body = { feeds: [] };
    else if (sharedStub(p) !== undefined) body = sharedStub(p);
    else { status = 503; body = { error: 'not mocked' }; }
    await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

const isCoarse = (page: Page) => page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);

async function openSponsors(page: Page, source: string) {
  await page.goto(`patterns?tab=sponsors${source ? `&source=${source}` : ''}`);
  await page.getByLabel('Source').waitFor({ timeout: 20_000 });
}

// Brings the count line under the header so a viewport-only shot shows the list, not just the filters.
async function scrollToList(page: Page) {
  const count = page.getByText(/AdSieve sponsors$|^\d+ sponsors/).locator('visible=true').first();
  await count.evaluate((el) => window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 80, behavior: 'instant' }));
}

async function openReview(page: Page) {
  await page.goto('patterns');
  await page.getByRole('button', { name: /^Export/ }).locator('visible=true').first().click();
  const dialog = page.getByRole('dialog', { name: 'Export patterns' });
  await dialog.getByRole('radio', { name: /Check readiness/ }).check({ force: true });
  await dialog.getByRole('button', { name: 'Check readiness' }).click();
  await dialog.getByRole('button', { name: 'Submit to AdSieve' }).click();
  await expect(dialog.getByRole('region', { name: 'Pattern 101' })).toBeVisible({ timeout: 10_000 });
  return dialog;
}

async function openNetworkStats(page: Page) {
  await page.goto('stats');
  const heading = page.locator('#stats-adsieve').getByRole('heading', { level: 3, name: 'Network' });
  await heading.scrollIntoViewIfNeeded({ timeout: 20_000 });
  await heading.evaluate((el) => window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 90, behavior: 'instant' }));
  return heading;
}

test.describe('Sponsors Source filter', () => {
  test('defaults to Local and keeps every row editable', async ({ page }) => {
    await mockApi(page);
    await openSponsors(page, '');
    await expect(page.getByLabel('Source')).toHaveValue('local');
    await expect(page.getByTestId('network-sponsor-card').locator('visible=true')).toHaveCount(0);
    await expect(page.getByText('Also on AdSieve').locator('visible=true')).toHaveCount(0);
    await expectNoHorizontalScroll(page);
    if (await isCoarse(page)) expect((await page.getByLabel('Source').boundingBox())!.height).toBeGreaterThanOrEqual(44);
  });

  test('AdSieve rows are read only and badged, the filter lives in the URL', async ({ page }) => {
    await mockApi(page);
    await openSponsors(page, '');
    await page.getByLabel('Source').selectOption('adsieve');
    await expect(page).toHaveURL(/source=adsieve/);
    await expect(page.getByText('Globex').locator('visible=true').first()).toBeVisible();
    const rows = page.locator('[data-testid="network-sponsor-card"], [data-testid="network-sponsor-row"]').locator('visible=true');
    expect(await rows.count()).toBe(4);
    for (let i = 0; i < 4; i++) {
      await expect(rows.nth(i).locator('button, input, select, a')).toHaveCount(0);
      await expect(rows.nth(i).getByText('AdSieve', { exact: true })).toBeVisible();
    }
    await expect(page.getByRole('button', { name: /^(Edit|Delete)$/ })).toHaveCount(0);
    await expectNoHorizontalScroll(page);
  });

  test('All lists a shared sponsor once, as the local row', async ({ page }) => {
    await mockApi(page);
    await openSponsors(page, 'all');
    await expect(page.getByText('Globex').locator('visible=true').first()).toBeVisible();
    const local = page.getByTestId('sponsor-card').locator('visible=true').or(page.locator('tbody tr:not([data-testid])').locator('visible=true'));
    expect(await local.count()).toBe(LOCAL.length);
    await expect(page.getByText('Also on AdSieve', { exact: true }).locator('visible=true')).toHaveCount(1);
    await expectNoHorizontalScroll(page);
  });

  test('mixed cards in one grid row share a height and Read only sits where Edit does', async ({ page }) => {
    await mockApi(page);
    await openSponsors(page, 'all');
    await expect(page.getByText('Globex').locator('visible=true').first()).toBeVisible();
    const cards = page.locator('[data-testid="sponsor-card"], [data-testid="network-sponsor-card"]').locator('visible=true');
    if ((await cards.count()) === 0) return; // the table layout has no cards
    const boxes = await cards.evaluateAll((els) => els.map((el) => {
      const r = el.getBoundingClientRect();
      const action = Array.from(el.querySelectorAll('button, span')).find((n) => n.textContent === 'Edit' || n.textContent === 'Read only')!.getBoundingClientRect();
      return { top: Math.round(r.top), h: r.height, off: r.bottom - action.bottom };
    }));
    const rows = new Map<number, typeof boxes>();
    for (const b of boxes) rows.set(b.top, [...(rows.get(b.top) ?? []), b]);
    for (const row of rows.values()) for (const b of row) expect(Math.abs(b.h - row[0].h)).toBeLessThanOrEqual(1);
    for (const b of boxes) expect(Math.abs(b.off - boxes[0].off)).toBeLessThanOrEqual(12);
  });

  for (const status of ['sync_off', 'server_too_old', 'not_fetched']) {
    test(`says why the list is empty for ${status}, without error styling`, async ({ page }) => {
      await mockApi(page, { sponsorStatus: status });
      await openSponsors(page, 'adsieve');
      await expect(page.getByText(/AdSieve sponsor list/).locator('visible=true').first()).toBeVisible();
      await expect(page.getByRole('alert')).toHaveCount(0);
      await expectNoHorizontalScroll(page);
    });
  }
});

test.describe('Stats Network group', () => {
  test('shows whole-network totals and says they are not this instance', async ({ page }) => {
    await mockApi(page);
    await openNetworkStats(page);
    const group = page.locator('#stats-adsieve');
    await expect(group.getByText(/Totals for the whole AdSieve network, not this instance/)).toBeVisible();
    for (const label of ['Patterns', 'Sponsors', 'Shows', 'Active users', 'Added in the last 7 days', 'Latest change']) {
      await expect(group.getByText(label, { exact: true }).last()).toBeVisible();
    }
    await expect(group.getByRole('list', { name: 'AdSieve network patterns by tier' })).toBeVisible();
    await expectNoHorizontalScroll(page);
  });

  test('shows one line instead of tiles when the totals are off', async ({ page }) => {
    await mockApi(page, { statsStatus: 'sync_off' });
    await openNetworkStats(page);
    await expect(page.locator('#stats-adsieve').getByText(/AdSieve sync is off, so the network totals is not available/)).toBeVisible();
    await expect(page.getByText('Ads cut by AdSieve patterns')).toBeVisible();
  });
});

test.describe('Export suggestion', () => {
  test('Use applies the suggested sponsor as an override and the warning clears', async ({ page }) => {
    const previews: unknown[] = [];
    await mockApi(page, { previews });
    const dialog = await openReview(page);
    await expect(dialog.getByText(/AdSieve lists this sponsor as Acme Co/)).toBeVisible();
    const use = dialog.getByRole('button', { name: 'Use Acme Co' });
    if (await isCoarse(page)) expect((await use.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await expectNoHorizontalScroll(page);
    await use.click();
    await expect(dialog.getByText(/AdSieve lists this sponsor as Acme Co/)).toHaveCount(0, { timeout: 5_000 });
    expect(previews.at(-1)).toMatchObject({ ids: [101], overrides: { 101: { sponsor: 'Acme Co' } } });
    await expect(dialog.getByRole('button', { name: /^Use / })).toHaveCount(0);
  });
});

// Screenshot sweep for review, written only when MINUSPOD_SHOTS is set.
const WIDTHS = [320, 390, 466, 626, 768, 890, 1024, 1280, 1440];
const SHOT_SETS = [
  ...WIDTHS.map((width) => ({ width, scheme: 'light' as const })),
  { width: 390, scheme: 'dark' as const }, { width: 1440, scheme: 'dark' as const },
];
for (const { width, scheme } of SHOT_SETS) {
  test.describe(`network shots ${width} ${scheme}`, () => {
    test.use({ viewport: { width, height: 900 }, hasTouch: width <= 1024, isMobile: width <= 768, colorScheme: scheme });
    test.beforeEach(({}, info) => {
      test.skip(!SHOTS || info.project.name !== 'desktop-1440', 'screenshot sweep: set MINUSPOD_SHOTS, one project');
    });
    const suffix = scheme === 'dark' ? `${width}-dark` : `${width}`;

    test('sponsors', async ({ page }) => {
      await mockApi(page);
      await openSponsors(page, 'all');
      await expect(page.getByText('Globex').locator('visible=true').first()).toBeVisible();
      await expectNoHorizontalScroll(page);
      await scrollToList(page);
      await shoot(page, `sponsors-all-${suffix}`);
      await openSponsors(page, 'adsieve');
      await expect(page.getByText('Globex').locator('visible=true').first()).toBeVisible();
      await expectNoHorizontalScroll(page);
      await scrollToList(page);
      await shoot(page, `sponsors-adsieve-${suffix}`);
    });

    test('stats', async ({ page }) => {
      await mockApi(page);
      await openNetworkStats(page);
      await expectNoHorizontalScroll(page);
      await shoot(page, `stats-network-${suffix}`);
    });

    test('export suggestion', async ({ page }) => {
      await mockApi(page);
      const dialog = await openReview(page);
      await expect(dialog.getByRole('button', { name: 'Use Acme Co' })).toBeVisible();
      await expectNoHorizontalScroll(page);
      await shoot(page, `export-suggestion-${suffix}`);
    });
  });
}
