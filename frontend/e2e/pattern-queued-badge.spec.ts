import { test, expect, type Page, type Route } from '@playwright/test';
import { expectNoHorizontalScroll } from './fixtures/no-scroll';
import { shoot } from './fixtures/shots';
import { sharedStub, patternStats } from './fixtures/stubs';

const WIDTHS = [320, 390, 768, 1440];
const pattern = (id: number, over: Record<string, unknown>) => ({
  id, scope: 'global', network_id: null, podcast_id: null, podcast_name: null, dai_platform: null,
  text_template: 'This episode is brought to you by Acme. Visit acme dot com slash show for twenty percent off.',
  intro_variants: '[]', outro_variants: '[]', sponsor: 'Acme', confirmation_count: 5, false_positive_count: 0,
  last_matched_at: '2026-10-01T00:00:00Z', created_at: '2026-09-01T00:00:00Z', created_from_episode_id: null,
  is_active: true, can_split: false, disabled_at: null, disabled_reason: null, created_by: 'auto', source: 'local',
  category: 'sponsor', trust: 'trusted', cleanup_queued: false, ...over,
});

async function mockApi(page: Page, queuedIds: number[]) {
  const patterns = [1, 2, 3, 4].map((id) => pattern(id, { sponsor: ['Acme', 'Widgetco', 'Example Co', 'Globex'][id - 1], cleanup_queued: queuedIds.includes(id) }));
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    const body = p === '/patterns' ? { patterns } : p === '/patterns/stats' ? patternStats(4) : (sharedStub(p) ?? {});
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

for (const width of WIDTHS) {
  for (const scheme of ['light', 'dark'] as const) {
    test.describe(`waiting for review badge ${width} ${scheme}`, () => {
      const coarse = width <= 768;
      test.use({ viewport: { width, height: 900 }, hasTouch: coarse, isMobile: coarse, colorScheme: scheme });
      test.beforeEach(({}, info) => {
        test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
      });

      test('badge is visible, fits, and cards in a row stay equal', async ({ page }) => {
        await mockApi(page, [1]);
        await page.goto('patterns');
        const badge = page.getByText('Waiting for review', { exact: true }).locator('visible=true');
        await expect(badge).toHaveCount(1, { timeout: 20_000 });
        await expect(badge.locator('xpath=ancestor::*[@title][1]')).toHaveAttribute('title', 'Not used for matching until Pattern Cleanup has reviewed it.');
        await expectNoHorizontalScroll(page);
        const b = (await badge.boundingBox())!;
        expect(b.x).toBeGreaterThanOrEqual(0);
        expect(b.x + b.width).toBeLessThanOrEqual(width);
        if (width < 1280) {
          const heights = await page.locator('div.row-span-9:visible').evaluateAll((els) =>
            els.map((el) => ({ top: Math.round(el.getBoundingClientRect().top), h: el.getBoundingClientRect().height })));
          expect(heights).toHaveLength(4);
          const rows = new Map<number, number[]>();
          for (const x of heights) rows.set(x.top, [...(rows.get(x.top) ?? []), x.h]);
          for (const hs of rows.values()) for (const h of hs) expect(Math.abs(h - hs[0])).toBeLessThanOrEqual(1);
          console.log(`card heights ${width}`, JSON.stringify(heights));
        }
        await badge.scrollIntoViewIfNeeded();
        await page.evaluate(() => window.scrollBy(0, -140));
        await shoot(page, `patterns-${width}-${scheme}`, 'queued-badge');
      });
    });
  }
}
