import { test, expect, type Page, type Route } from '@playwright/test';
import { shoot } from './fixtures/shots';
import { sharedStub } from './fixtures/stubs';

const WIDTHS = [320, 390, 768, 1024, 1440];
const sponsor = (id: number, name: string, aliases: string[], category: string | null, active = true) => ({
  id, name, aliases, category, segment_category: category ? 'sponsor' : null, common_ctas: [], is_active: active,
  pattern_count: 3, last_matched_at: '2026-10-01T00:00:00Z', created_at: '2026-09-01T00:00:00Z',
});
const ORDINARY = [
  sponsor(1, 'Acme', ['Acme Co', 'Acme Corp'], 'Consumer goods'),
  sponsor(2, 'Widgetco', [], null),
  sponsor(3, 'Example Co', ['Example'], null, false),
  sponsor(4, 'Globex', [], 'Software'),
];
const LONG = sponsor(5, 'Acme Holdings International Trading Company of Example Products and Services', ['AcmeHoldingsInternationalTradingCompanyAlias'], 'Consumer goods');

async function mockApi(page: Page, sponsors: unknown[]) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    const body = p === '/sponsors' ? { sponsors } : (sharedStub(p) ?? {});
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

for (const width of WIDTHS) {
  for (const scheme of ['light', 'dark'] as const) {
    test.describe(`sponsor cards ${width} ${scheme}`, () => {
      const coarse = width <= 1024;
      test.use({ viewport: { width, height: 900 }, hasTouch: coarse, isMobile: width <= 768, colorScheme: scheme });
      test.beforeEach(({}, info) => {
        test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
      });

      test('cards share one anatomy and height', async ({ page }) => {
        await mockApi(page, ORDINARY);
        await page.goto('patterns?tab=sponsors');
        await page.getByText('Widgetco', { exact: true }).locator('visible=true').first().waitFor({ timeout: 20_000 });
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
        if (width >= 1280) {
          await shoot(page, `sponsors-${width}-${scheme}`, 'sponsor-cards');
          return;
        }
        const cards = page.locator('div.row-span-5:visible');
        await expect(cards).toHaveCount(4);
        const m = await cards.evaluateAll((els) => els.map((el) => {
          const r = el.getBoundingClientRect();
          const edit = Array.from(el.querySelectorAll('button')).find((b) => b.textContent === 'Edit')!.getBoundingClientRect();
          return { top: Math.round(r.top), h: r.height, editBottomOffset: r.bottom - edit.bottom, kids: el.children.length };
        }));
        for (const c of m) expect(c.kids).toBe(5);
        for (const c of m) {
          expect(Math.abs(c.h - m[0].h)).toBeLessThanOrEqual(1);
          expect(Math.abs(c.editBottomOffset - m[0].editBottomOffset)).toBeLessThanOrEqual(1);
        }
        console.log(`cards ${width}`, JSON.stringify(m.map((c) => [c.top, c.h, c.editBottomOffset])));
        await shoot(page, `sponsors-${width}-${scheme}`, 'sponsor-cards');
      });

      test('a long name makes only its own row taller and keeps Edit on the card bottom', async ({ page }) => {
        test.skip(width >= 1280, 'the table takes over from 1280 px');
        await mockApi(page, [...ORDINARY, LONG, sponsor(6, 'Initech', [], null)]);
        await page.goto('patterns?tab=sponsors');
        await page.getByText('Initech', { exact: true }).locator('visible=true').first().waitFor({ timeout: 20_000 });
        const rows = await page.locator('div.row-span-5:visible').evaluateAll((els) => els.map((el) => {
          const r = el.getBoundingClientRect();
          const edit = Array.from(el.querySelectorAll('button')).find((b) => b.textContent === 'Edit')!.getBoundingClientRect();
          return { top: Math.round(r.top), h: r.height, offset: r.bottom - edit.bottom };
        }));
        const byTop = new Map<number, typeof rows>();
        for (const r of rows) byTop.set(r.top, [...(byTop.get(r.top) ?? []), r]);
        for (const row of byTop.values()) {
          for (const c of row) {
            expect(Math.abs(c.h - row[0].h)).toBeLessThanOrEqual(1);
            expect(Math.abs(c.offset - row[0].offset)).toBeLessThanOrEqual(1);
          }
        }
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
        await shoot(page, `sponsors-long-${width}-${scheme}`, 'sponsor-cards');
      });
    });
  }
}
