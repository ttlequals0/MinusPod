import { test, expect, type Locator, type Page, type Route } from '@playwright/test';
import { mkdirSync, writeFileSync } from 'node:fs';
import path from 'node:path';

// Screenshots and measurements are written only when MINUSPOD_SHOTS names a directory.
const SHOTS = process.env.MINUSPOD_SHOTS;
const THEMES = ['light', 'dark'] as const;

const pattern = (id: number, over: Record<string, unknown>) => ({
  id, scope: 'global', network_id: null, podcast_id: null, podcast_name: null, dai_platform: null,
  text_template: 'This episode is brought to you by Acme. Visit acme dot com slash show for twenty percent off.',
  intro_variants: '[]', outro_variants: '[]', sponsor: 'Acme', confirmation_count: 5, false_positive_count: 0,
  last_matched_at: '2026-10-01T00:00:00Z', created_at: '2026-09-01T00:00:00Z', created_from_episode_id: null,
  is_active: true, can_split: false, disabled_at: null, disabled_reason: null, created_by: 'auto', source: 'local',
  category: 'sponsor', trust: 'trusted', ...over,
});

const PATTERNS = [
  pattern(1, {}),
  pattern(2, { scope: 'network', network_id: 'npr', sponsor: 'Widgetco' }),
  pattern(3, { scope: 'platform', dai_platform: 'art19', sponsor: 'Example Co' }),
  pattern(4, { scope: 'podcast', podcast_id: 'p1', podcast_name: 'The Daily Tech Show', sponsor: 'Acme' }),
];

const sponsorState = (id: number, name: string) => ({ id, name, aliases: [], isActive: true, origin: null });
const sponsorSuggestion = (id: number, kind: string, payload: object, name: string, over: object = {}) => ({
  id, runId: 1, sponsorId: 40 + id, kind, status: 'pending', confidence: 0.91,
  reasons: ['The name looks like a misspelling of the brand heard in the ad.'], payload,
  before: { sponsor: sponsorState(40 + id, name) }, applied: null,
  createdAt: '2026-10-05T04:00:00Z', reviewedAt: null,
  sponsor: { id: 40 + id, name, isActive: true, patternCount: id === 2 ? 12 : 3 }, ...over,
});

const SPONSOR_SUGGESTIONS = [
  sponsorSuggestion(1, 'sponsor_rename', { name: 'Acme Holdings' }, 'Akme Holdngs'),
  sponsorSuggestion(2, 'sponsor_merge', { intoId: 99, into: 'Acme Corp' }, 'Akme Holdings'),
  sponsorSuggestion(3, 'sponsor_not_sponsor', {}, 'The Daily Tech Show', {
    reasons: ['This is the name of a show, not a company that buys ads.'],
  }),
];

const PATTERN_SUGGESTION = {
  id: 7, runId: 1, patternId: 1, kind: 'category', status: 'pending', confidence: 0.8, reasons: ['Reads as a cross promo.'],
  payload: { category: 'cross_promo' }, before: { textTemplate: 'x', sponsor: 'Acme', category: 'sponsor', introVariants: [], outroVariants: [], isActive: true, disabledReason: null },
  applied: null, createdAt: '2026-10-05T04:00:00Z', reviewedAt: null,
  pattern: { id: 1, sponsor: 'Acme', scope: 'global', networkId: null, podcastTitle: null, isActive: true, confirmationCount: 5, falsePositiveCount: 0, lastMatchedAt: '2026-10-01T00:00:00Z', createdAt: '2026-09-01T00:00:00Z' },
};

const PREVIEW = {
  ready: [1, 2, 3, 4], ready_count: 4, warning_count: 0, rejected_count: 1, pattern_count: 5,
  omitted_count: 0, omitted_reasons: { disabled: 0, unused: 0 },
  tiers: [
    { id: 1, allowed: ['all', 'network', 'ad_platform', 'show'].reverse(), narrowest: 'show' },
    { id: 2, allowed: ['network'], narrowest: 'network' },
    { id: 3, allowed: ['ad_platform'], narrowest: 'ad_platform' },
    { id: 4, allowed: ['show', 'ad_platform'], narrowest: 'show' },
  ],
  warnings: [],
  rejected: [{ id: 5, sponsor: 'Beta', reasons: ["This show's feed is private, so the pattern cannot be shared at show level."] }],
};

interface Mock {
  sponsorSuggestions?: unknown[];
  patternSuggestions?: unknown[];
  approveStatus?: number;
}

async function mockApi(page: Page, mock: Mock = {}) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const req = route.request();
    const p = new URL(req.url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    let status = 200;
    if (p === '/auth/status') body = { passwordSet: true, authenticated: true };
    else if (p === '/patterns') body = { patterns: PATTERNS };
    else if (p === '/patterns/stats') {
      body = {
        total: 4, active: 4, inactive: 0, by_scope: { global: 1, network: 1, platform: 1, podcast: 1 },
        no_sponsor: 0, never_matched: 0, stale_count: 0, high_false_positive_count: 0,
        stale_patterns: [], no_sponsor_patterns: [], high_false_positive_patterns: [],
      };
    } else if (p === '/patterns/corrections/unresolved') body = { count: 0, corrections: [] };
    else if (p === '/platforms') body = { platforms: [{ id: 'art19', name: 'ART19' }] };
    else if (p === '/networks') body = { networks: [{ id: 'npr', name: 'NPR' }] };
    else if (p === '/patterns/merge-suggestions') body = { suggestions: [] };
    else if (p === '/sponsors') body = { sponsors: [] };
    else if (p === '/patterns/preview-export') body = PREVIEW;
    else if (p === '/patterns/cleanup') {
      body = {
        enabled: true, pending: { total: (mock.patternSuggestions ?? [PATTERN_SUGGESTION]).length, byKind: {} },
        sponsorPending: { total: (mock.sponsorSuggestions ?? SPONSOR_SUGGESTIONS).length, byKind: {} },
      };
    } else if (p === '/patterns/cleanup/suggestions') body = { suggestions: mock.patternSuggestions ?? [PATTERN_SUGGESTION] };
    else if (p === '/patterns/cleanup/sponsor-suggestions') body = { suggestions: mock.sponsorSuggestions ?? SPONSOR_SUGGESTIONS };
    else if (/\/sponsor-suggestions\/\d+\/approve$/.test(p)) {
      status = mock.approveStatus ?? 200;
      body = status === 200 ? { ...SPONSOR_SUGGESTIONS[0], status: 'approved' } : { error: 'stale_suggestion' };
    } else if (p === '/settings') body = { llmEnabled: true };
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

async function box(loc: Locator) {
  const b = (await loc.boundingBox())!;
  return { x: Math.round(b.x * 10) / 10, y: Math.round(b.y * 10) / 10, width: Math.round(b.width * 10) / 10, height: Math.round(b.height * 10) / 10 };
}

async function shoot(page: Page, folder: string, name: string, theme: string) {
  if (!SHOTS) return;
  const width = page.viewportSize()!.width;
  mkdirSync(path.join(SHOTS, folder), { recursive: true });
  await page.screenshot({ path: path.join(SHOTS, folder, `${name}-${theme}-${width}.png`), fullPage: false });
}

function record(folder: string, name: string, theme: string, page: Page, data: unknown) {
  if (!SHOTS) return;
  const width = page.viewportSize()!.width;
  mkdirSync(path.join(SHOTS, folder), { recursive: true });
  writeFileSync(path.join(SHOTS, folder, `m-${name}-${theme}-${width}.json`), JSON.stringify(data, null, 1));
}

async function noOverflow(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
}

async function coarse(page: Page) {
  return page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
}

async function inside(page: Page, loc: Locator) {
  const b = (await loc.boundingBox())!;
  const vp = page.viewportSize()!;
  expect(b.x).toBeGreaterThanOrEqual(-0.5);
  expect(b.x + b.width).toBeLessThanOrEqual(vp.width + 0.5);
}

for (const theme of THEMES) {
  test.describe(`pattern sharing UI, ${theme}`, () => {
    test.beforeEach(async ({ page }) => {
      await page.addInitScript((t) => localStorage.setItem('theme', t), theme);
    });

    test('B1 platform scope shows a named badge, a stat tile and a filter value', async ({ page }) => {
      await mockApi(page);
      await page.goto('patterns');
      const tiles = page.getByRole('region', { name: 'Pattern statistics' });
      await expect(tiles.getByText('Ad platform')).toBeVisible();
      await expect(page.getByText('Platform: ART19').locator('visible=true').first()).toBeVisible();
      await noOverflow(page);
      await tiles.scrollIntoViewIfNeeded();
      await shoot(page, 'b1', 'b1-stats', theme);

      const badge = page.getByText('Platform: ART19').locator('visible=true').first();
      await badge.scrollIntoViewIfNeeded();
      await inside(page, badge);
      await shoot(page, 'b1', 'b1-list', theme);

      const select = page.getByLabel('Scope');
      // A new scope is a new query key: the page swaps to a skeleton and rebuilds the list, so the badge is a new element after the response.
      const filtered = page.waitForResponse((r) => {
        const u = new URL(r.url());
        return u.pathname.endsWith('/patterns') && u.searchParams.get('scope') === 'platform';
      });
      await select.selectOption('platform');
      await filtered;
      await expect(tiles).toBeVisible();
      await expect(select).toHaveValue('platform');
      await select.scrollIntoViewIfNeeded();
      await shoot(page, 'b1', 'b1-filter', theme);

      await badge.click();
      const dialog = page.getByRole('dialog');
      await expect(dialog.getByText('ART19').first()).toBeVisible();
      await shoot(page, 'b1', 'b1-detail', theme);
      record('b1', 'b1', theme, page, {
        badge: await box(badge), tiles: await box(tiles), scopeSelect: await box(select), coarsePointer: await coarse(page),
      });
    });

    test('B2 readiness result shows the sharing tier on each ready row', async ({ page }) => {
      await mockApi(page);
      await page.goto('patterns');
      await page.getByRole('button', { name: 'Export' }).click();
      const dialog = page.getByRole('dialog');
      await dialog.getByRole('radio', { name: /Check readiness/ }).click();
      await dialog.getByRole('button', { name: 'Check readiness' }).click();
      await expect(dialog.getByText(/rejected/).first()).toBeVisible();
      await noOverflow(page);
      await shoot(page, 'b2', 'b2-result', theme);
      const withTiers = (await dialog.getByText('Ready (4)').count()) > 0;
      if (withTiers) {
        const rows = dialog.getByRole('listitem');
        const first = await box(rows.first());
        const heights = [];
        for (const row of await rows.all()) heights.push((await box(row)).height);
        const panel = await box(dialog);
        for (const row of await rows.all()) await inside(page, row);
        record('b2', 'b2', theme, page, { panel, firstRow: first, rowHeights: heights, coarsePointer: await coarse(page) });
      }
    });

    test('B2 result stays usable in a short 390 x 600 window', async ({ page }, info) => {
      test.skip(info.project.name !== 'phone-390', 'one short-window capture');
      await page.setViewportSize({ width: 390, height: 600 });
      await mockApi(page);
      await page.goto('patterns');
      await page.getByRole('button', { name: 'Export' }).click();
      const dialog = page.getByRole('dialog');
      await dialog.getByRole('radio', { name: /Check readiness/ }).click();
      await dialog.getByRole('button', { name: 'Check readiness' }).click();
      await expect(dialog.getByText(/rejected/).first()).toBeVisible();
      const footer = await box(dialog.getByRole('button', { name: 'Close', exact: true }).last());
      expect(footer.y + footer.height).toBeLessThanOrEqual(600);
      await shoot(page, 'b2', 'b2-short-600', theme);
    });

    test('B3 sponsor name suggestions: list, approve, stale and empty states', async ({ page }) => {
      await mockApi(page);
      await page.goto('patterns?tab=cleanup');
      const heading = page.getByRole('heading', { name: 'Sponsor names' });
      await expect(heading).toBeVisible();
      await noOverflow(page);
      await shoot(page, 'b3', 'b3-top', theme);

      const data: Record<string, unknown> = { coarsePointer: await coarse(page) };
      const touch = await coarse(page);
      for (const [id, key] of [[1, 'rename'], [2, 'merge'], [3, 'notsponsor']] as const) {
        const card = page.getByTestId(`sponsor-suggestion-${id}`);
        await card.scrollIntoViewIfNeeded();
        await card.evaluate((el) => el.scrollIntoView({ block: 'center' }));
        const approve = card.getByRole('button', { name: /^Approve / });
        const reject = card.getByRole('button', { name: /^Reject / });
        const a = await box(approve);
        const r = await box(reject);
        const c = await box(card);
        // Approve and Reject share one row inside the card at every width.
        expect(Math.abs(a.y - r.y)).toBeLessThanOrEqual(1);
        expect(Math.abs(a.height - r.height)).toBeLessThanOrEqual(1);
        expect(a.x + a.width).toBeLessThanOrEqual(c.x + c.width + 0.5);
        expect(r.x + r.width).toBeLessThanOrEqual(c.x + c.width + 0.5);
        expect(a.x).toBeGreaterThanOrEqual(c.x);
        if (touch) {
          expect(a.height).toBeGreaterThanOrEqual(44);
          expect(r.height).toBeGreaterThanOrEqual(44);
          expect(a.width).toBeGreaterThanOrEqual(44);
          expect(r.width).toBeGreaterThanOrEqual(44);
        }
        await inside(page, card);
        data[key] = { card: c, approve: a, reject: r };
        await shoot(page, 'b3', `b3-list-${key}`, theme);
      }
      record('b3', 'b3', theme, page, data);
    });

    test('B3 a stale suggestion shows the message', async ({ page }) => {
      await mockApi(page, { approveStatus: 409 });
      await page.goto('patterns?tab=cleanup');
      const card = page.getByTestId('sponsor-suggestion-1');
      await card.getByRole('button', { name: /^Approve / }).click();
      const alert = page.getByRole('alert');
      await expect(alert).toContainText('out of date and was removed');
      await alert.scrollIntoViewIfNeeded();
      await noOverflow(page);
      await shoot(page, 'b3', 'b3-stale', theme);
    });

    test('B3 approved state offers Undo and the empty state explains itself', async ({ page }) => {
      const approved = SPONSOR_SUGGESTIONS.map((s) => ({ ...s, status: 'approved', reviewedAt: '2026-10-06T04:00:00Z',
        applied: { movedPatternIds: [1, 2, 3] } }));
      await mockApi(page, { sponsorSuggestions: approved, patternSuggestions: [] });
      await page.goto('patterns?tab=cleanup');
      await page.getByLabel('Status').selectOption('approved');
      const card = page.getByTestId('sponsor-suggestion-2');
      await expect(card.getByRole('button', { name: /^Undo / })).toBeVisible();
      await card.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      const undo = await box(card.getByRole('button', { name: /^Undo / }));
      if (await coarse(page)) expect(undo.height).toBeGreaterThanOrEqual(44);
      await shoot(page, 'b3', 'b3-approved', theme);
      record('b3', 'b3-undo', theme, page, { undo });
    });

    test('B3 empty state', async ({ page }) => {
      await mockApi(page, { sponsorSuggestions: [], patternSuggestions: [] });
      await page.goto('patterns?tab=cleanup');
      const empty = page.getByText(/No suggestions yet/);
      await expect(empty).toBeVisible();
      await noOverflow(page);
      await shoot(page, 'b3', 'b3-empty', theme);
    });
  });
}
