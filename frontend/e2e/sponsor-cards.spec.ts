import { test, expect, type Page } from '@playwright/test';
import { shoot } from './fixtures/shots';
import { sponsorRow, mockSponsors } from './fixtures/stubs';
import { expectNoHorizontalScroll } from './fixtures/no-scroll';

const CARD_WIDTHS = [320, 390, 768, 1024];
const TABLE_WIDTH = 1440;
const ORDINARY = [
  sponsorRow(1, 'Acme', ['Acme Co', 'Acme Corp'], 'Consumer goods'),
  sponsorRow(2, 'Widgetco', [], null),
  sponsorRow(3, 'Example Co', ['Example'], null, false),
  sponsorRow(4, 'Globex', [], 'Software'),
];
const LONG = sponsorRow(5, 'Acme Holdings International Trading Company of Example Products and Services', ['AcmeHoldingsInternationalTradingCompanyAlias'], 'Consumer goods');

async function openSponsors(page: Page, sponsors: unknown[], last: string) {
  await mockSponsors(page, sponsors);
  await page.goto('patterns?tab=sponsors');
  await page.getByText(last, { exact: true }).locator('visible=true').first().waitFor({ timeout: 20_000 });
}

// Top, height and the distance from the card bottom to its Edit button, per visible card.
const measureCards = (page: Page) => page.getByTestId('sponsor-card').locator('visible=true').evaluateAll((els) => els.map((el) => {
  const r = el.getBoundingClientRect();
  const edit = Array.from(el.querySelectorAll('button')).find((b) => b.textContent === 'Edit')!.getBoundingClientRect();
  return { top: Math.round(r.top), h: r.height, editOffset: r.bottom - edit.bottom };
}));

for (const scheme of ['light', 'dark'] as const) {
  for (const width of CARD_WIDTHS) {
    test.describe(`sponsor cards ${width} ${scheme}`, () => {
      test.use({ viewport: { width, height: 900 }, hasTouch: true, isMobile: width <= 768, colorScheme: scheme });
      test.beforeEach(({}, info) => {
        test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
      });

      test('ordinary cards share one height and one Edit offset', async ({ page }) => {
        await openSponsors(page, ORDINARY, 'Widgetco');
        await expectNoHorizontalScroll(page);
        const cards = await measureCards(page);
        expect(cards).toHaveLength(4);
        for (const c of cards) {
          expect(Math.abs(c.h - cards[0].h)).toBeLessThanOrEqual(1);
          expect(Math.abs(c.editOffset - cards[0].editOffset)).toBeLessThanOrEqual(1);
        }
        await shoot(page, `sponsors-${width}-${scheme}`, 'sponsor-cards');
      });

      test('a long name only grows its own row and keeps Edit on the card bottom', async ({ page }) => {
        await openSponsors(page, [...ORDINARY, LONG, sponsorRow(6, 'Initech', [], null)], 'Initech');
        const rows = new Map<number, Awaited<ReturnType<typeof measureCards>>>();
        for (const c of await measureCards(page)) rows.set(c.top, [...(rows.get(c.top) ?? []), c]);
        for (const row of rows.values()) {
          for (const c of row) {
            expect(Math.abs(c.h - row[0].h)).toBeLessThanOrEqual(1);
            expect(Math.abs(c.editOffset - row[0].editOffset)).toBeLessThanOrEqual(1);
          }
        }
        await expectNoHorizontalScroll(page);
        await shoot(page, `sponsors-long-${width}-${scheme}`, 'sponsor-cards');
      });
    });
  }

  test.describe(`sponsor table ${TABLE_WIDTH} ${scheme}`, () => {
    test.use({ viewport: { width: TABLE_WIDTH, height: 900 }, colorScheme: scheme });
    test.beforeEach(({}, info) => {
      test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
    });

    test('the table takes over from 1280 px', async ({ page }) => {
      await openSponsors(page, ORDINARY, 'Widgetco');
      await expectNoHorizontalScroll(page);
      await expect(page.getByTestId('sponsor-card').locator('visible=true')).toHaveCount(0);
      await shoot(page, `sponsors-${TABLE_WIDTH}-${scheme}`, 'sponsor-cards');
    });
  });
}
