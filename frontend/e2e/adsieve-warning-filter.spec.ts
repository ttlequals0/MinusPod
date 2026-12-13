import { test, expect, type Locator, type Page, type Route } from '@playwright/test';
import { expectNoHorizontalScroll } from './fixtures/no-scroll';
import { shoot } from './fixtures/shots';
import { sharedStub, syncStatus } from './fixtures/stubs';

// Every width UI-CONTRACT.md lists; 890 is a landscape foldable.
const WIDTHS = [320, 390, 466, 626, 768, 890, 1024, 1280, 1440];
const COUNT = 120;
const FOREIGN = { code: 'foreign_domain', message: "names a web domain that is not the sponsor's" };
const NEW = { code: 'new_sponsor', message: 'new sponsor, check the spelling' };
const LONG = { code: 'long_duration', message: 'long, check for more than one ad' };
const SPONSORS = ['Acme', 'Widgetco', 'Example Co', 'Globex'];
const textFor = (n: number) => `This episode is brought to you by ${SPONSORS[n % 4]}. Go to ${SPONSORS[n % 4].toLowerCase().replace(' ', '')}.example slash show and use code SHOW at checkout today.`;
const pattern = (i: number) => ({
  id: 101 + i, scope: 'global', network_id: null, podcast_id: null, podcast_name: null, dai_platform: null, text_template: textFor(i),
  intro_variants: '[]', outro_variants: '[]', sponsor: SPONSORS[i % 4], confirmation_count: 5, false_positive_count: 0,
  last_matched_at: '2026-10-01T00:00:00Z', created_at: '2026-09-01T00:00:00Z', created_from_episode_id: null, is_active: true,
  can_split: false, disabled_at: null, disabled_reason: null, created_by: 'auto', source: 'local', category: 'sponsor', trust: 'active',
});
const INDEXES = Array.from({ length: COUNT }, (_, i) => i);
// The first 110 carry the longest message, every third also NEW, every fifth LONG; the last 10 carry none.
const warningsFor = (i: number) => (i >= 110 ? [] : [FOREIGN, ...(i % 3 === 0 ? [NEW] : []), ...(i % 5 === 0 ? [LONG] : [])]);
const tierFor = (i: number) => (i % 2 === 0 ? 'show' : 'all');

function previewFor(withWarnings: boolean) {
  const ids = INDEXES.map((i) => 101 + i);
  return {
    ready: ids, ready_count: COUNT, warning_count: withWarnings ? 110 : 0, rejected_count: 0, pattern_count: COUNT, omitted_count: 0,
    omitted_reasons: { disabled: 0, unused: 0, submitted: 0 }, rejected: [],
    warnings: withWarnings ? INDEXES.filter((i) => warningsFor(i).length).map((i) => ({ id: 101 + i, sponsor: SPONSORS[i % 4], warnings: warningsFor(i) })) : [],
    tiers: ids.map((id) => ({ id, allowed: ['show', 'all'], narrowest: 'all' })),
    submissions: ids.map((id, i) => ({
      id, tier: tierFor(i), base: { sponsor: SPONSORS[i % 4], aliases: [] },
      body: { text_template: textFor(i), sponsor: SPONSORS[i % 4], category: 'sponsor', source_language: 'en', tier: tierFor(i) },
    })),
    dedupe: ids.map((id) => ({ id, band: 'new', communityId: null, similarity: null })),
  };
}

async function mockApi(page: Page, withWarnings: boolean) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/settings/community-sync' || p === '/community-patterns/sync-status') body = syncStatus('contribute');
    else if (p === '/community-patterns/sync') body = { started: true };
    else if (p === '/patterns') body = { patterns: INDEXES.map(pattern) };
    else if (p === '/patterns/preview-export') body = previewFor(withWarnings);
    body ??= sharedStub(p, COUNT) ?? {};
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

async function openReview(page: Page, withWarnings: boolean) {
  await mockApi(page, withWarnings);
  await page.goto('patterns');
  await page.getByRole('button', { name: /^Export/ }).locator('visible=true').first().click();
  const dialog = page.getByRole('dialog', { name: /^(Export patterns|Share to AdSieve)$/ });
  await dialog.getByRole('radio', { name: /Check readiness/ }).check({ force: true });
  await dialog.getByRole('button', { name: 'Check readiness' }).click();
  await dialog.getByRole('button', { name: 'Submit to AdSieve' }).click();
  await dialog.getByRole('region', { name: 'Pattern 101' }).waitFor({ timeout: 10_000 });
  return { dialog, bar: dialog.getByRole('group', { name: 'Bulk actions' }) };
}

// Whether the closed select shows its whole label: the text width against the room inside its padding.
const labelFits = (select: Locator) => select.evaluate((el: HTMLSelectElement) => {
  const cs = getComputedStyle(el);
  const probe = document.createElement('span');
  probe.style.cssText = `position:absolute;visibility:hidden;white-space:nowrap;font-size:${cs.fontSize};font-family:${cs.fontFamily};font-weight:${cs.fontWeight}`;
  probe.textContent = el.selectedOptions[0].textContent;
  document.body.appendChild(probe);
  const need = probe.getBoundingClientRect().width;
  probe.remove();
  return { need, room: el.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight) };
});

for (const width of WIDTHS) {
  for (const scheme of ['light', 'dark'] as const) {
    test.describe(`warning filter ${width} ${scheme}`, () => {
      const coarse = width <= 890;
      test.use({ viewport: { width, height: width === 890 ? 500 : 900 }, hasTouch: coarse, isMobile: coarse, colorScheme: scheme });
      test.beforeEach(({}, info) => {
        test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
      });

      test('filters by warning beside the tier filter', async ({ page }) => {
        const { dialog, bar } = await openReview(page, true);
        const select = bar.getByRole('combobox', { name: 'Filter by warning' });
        await expect(select).toBeVisible();
        await expectNoHorizontalScroll(page);
        await shoot(page, `rest-${width}-${scheme}`, 'warning-filter');
        if (coarse) {
          const box = (await select.boundingBox())!;
          expect(box.height).toBeGreaterThanOrEqual(44);
        }
        await select.selectOption('foreign_domain');
        await expect(bar.getByRole('combobox', { name: 'Filter by tier' })).toContainText('All tiers (110)');
        await expect(select.locator('option:checked')).toHaveText("Names a web domain that is not the sponsor's (110)");
        await expectNoHorizontalScroll(page);
        await shoot(page, `applied-${width}-${scheme}`, 'warning-filter');
        const fit = await labelFits(select);
        if (width >= 768) expect(fit.need).toBeLessThanOrEqual(fit.room);
        await select.selectOption('@none');
        await expect(dialog.getByRole('region', { name: /^Pattern \d+$/ })).toHaveCount(10);
      });

      test('hides the warning filter when nothing has a warning', async ({ page }) => {
        const { bar } = await openReview(page, false);
        await expect(bar.getByRole('combobox', { name: 'Filter by tier' })).toBeVisible();
        await expect(bar.getByRole('combobox', { name: 'Filter by warning' })).toHaveCount(0);
        await expectNoHorizontalScroll(page);
        await shoot(page, `hidden-${width}-${scheme}`, 'warning-filter');
      });
    });
  }
}
