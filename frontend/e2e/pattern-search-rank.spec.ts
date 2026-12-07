import { test, expect, type Page } from '@playwright/test';
import { expectNoHorizontalScroll } from './fixtures/no-scroll';
import { shoot } from './fixtures/shots';
import { patternRow, mockPatterns } from './fixtures/stubs';

const WIDTHS = [320, 390, 466, 626, 768, 890, 1024, 1280, 1440];
const PATTERNS = [
  patternRow(1, { sponsor: 'Example Co', text_template: 'Try a mattress today from our friends at Acme.', created_at: '2026-12-06T00:00:00Z' }),
  patternRow(2, { sponsor: 'Acme', text_template: 'Acme makes things. Visit acme dot com.', created_at: '2026-11-07T00:00:00Z' }),
  patternRow(3, { sponsor: 'Acmeco', text_template: 'Acmeco is a sponsor of this show.', created_at: '2026-11-30T00:00:00Z' }),
  patternRow(4, { sponsor: 'Ink', text_template: 'Learn more at ink dot com.', created_at: '2026-10-01T00:00:00Z' }),
];

const rowOrder = (page: Page) => page.getByRole('button', { name: /^View pattern \d+:/ }).locator('visible=true')
  .evaluateAll((els) => els.map((el) => Number(/pattern (\d+):/.exec(el.getAttribute('aria-label') ?? '')![1])));

// Search, check the row order and layout, then capture with the search field and first results in view.
async function searchAndShoot(page: Page, query: string, order: number[], shot: string) {
  await page.getByLabel('Search patterns').fill(query);
  await expect.poll(() => rowOrder(page)).toEqual(order);
  await expectNoHorizontalScroll(page);
  await page.getByLabel('Search patterns').evaluate((el) =>
    window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 90, behavior: 'instant' }));
  await shoot(page, shot, 'search-shots');
}

for (const width of WIDTHS) {
  test.describe(`pattern search rank ${width}`, () => {
    test.use({ viewport: { width, height: 900 }, hasTouch: width <= 1024, isMobile: width <= 890 });
    test.beforeEach(({}, info) => {
      test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
    });

    test('acme ranks the sponsor first and lnk finds Ink', async ({ page }) => {
      await mockPatterns(page, PATTERNS);
      await page.goto('patterns');
      await page.getByLabel('Search patterns').waitFor({ timeout: 20_000 });
      await searchAndShoot(page, 'acme', [2, 3, 1], `acme-${width}`);
      await searchAndShoot(page, 'lnk', [4], `lnk-${width}`);
    });
  });
}
