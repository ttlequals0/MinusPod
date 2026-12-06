import { test, expect } from '@playwright/test';
import { expectNoHorizontalScroll } from './fixtures/no-scroll';
import { shoot } from './fixtures/shots';
import { sponsorRow, mockSponsors } from './fixtures/stubs';

const WIDTHS = [320, 390, 768, 1440];
const LONG_WORDS = 'Acme Holdings International Trading Company of Example Products and Services Limited';
const LONG_TOKEN = 'AcmeHoldingsInternationalTradingCompanyExample';
const SPONSORS = [
  sponsorRow(1, LONG_WORDS.slice(0, 70).trim(), ['Acme Holdings Intl Trading Co', 'AcmeHoldingsInternationalTradingCompanyAlias'], 'Consumer goods'),
  sponsorRow(2, LONG_TOKEN, [LONG_TOKEN + 'Alias'], 'Software', false),
  sponsorRow(3, 'Widgetco', ['Widget Co'], 'Software'),
];

for (const width of WIDTHS) {
  for (const scheme of ['light', 'dark'] as const) {
    test.describe(`sponsor name wrap ${width} ${scheme}`, () => {
      const coarse = width <= 768;
      test.use({ viewport: { width, height: 900 }, hasTouch: coarse, isMobile: coarse, colorScheme: scheme });
      test.beforeEach(({}, info) => {
        test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
      });

      test('long names and aliases wrap inside their column or card', async ({ page }) => {
        await mockSponsors(page, SPONSORS);
        await page.goto('patterns?tab=sponsors');
        const table = width >= 1280;
        await expect(page.getByText(LONG_TOKEN, { exact: true }).locator('visible=true').first()).toBeVisible({ timeout: 20_000 });
        const cells = await page.evaluate((isTable) => {
          const sel = isTable ? 'tbody tr td:nth-child(-n+2) span, tbody tr td:nth-child(2) div' : '.rounded-lg.border div.text-sm.font-medium, .rounded-lg.border div.text-xs.break-words';
          return Array.from(document.querySelectorAll<HTMLElement>(sel))
            .filter((el) => el.offsetParent !== null && el.textContent)
            .map((el) => ({ text: el.textContent!.slice(0, 20), over: el.scrollWidth - el.clientWidth, parentOver: el.parentElement!.scrollWidth - el.parentElement!.clientWidth }));
        }, table);
        expect(cells.length).toBeGreaterThan(0);
        for (const c of cells) {
          expect(c.over, `${c.text} overflows`).toBeLessThanOrEqual(0);
          expect(c.parentOver, `${c.text} parent overflows`).toBeLessThanOrEqual(0);
        }
        await expectNoHorizontalScroll(page);
        await shoot(page, `sponsors-${width}-${scheme}`, 'sponsor-name-wrap');
      });
    });
  }
}
