import { test, expect } from '@playwright/test';
import { expectNoHorizontalScroll } from './fixtures/no-scroll';
import { shoot } from './fixtures/shots';
import { patternRow, mockPatterns } from './fixtures/stubs';

const WIDTHS = [320, 390, 768, 1024, 1440];
const PATTERNS = [
  patternRow(1, {}),
  patternRow(2, { sponsor: 'Widgetco', cleanup_queued: true }),
  patternRow(3, { sponsor: 'Example Co', created_by: 'user' }),
  patternRow(4, { sponsor: null, text_template: null, last_matched_at: null, audio: undefined }),
  patternRow(5, { sponsor: 'Globex', is_active: false }),
  patternRow(6, { sponsor: 'Initech', source: 'community', community_id: 'abc12345', version: 1, trust: 'active' }),
];

for (const width of WIDTHS) {
  for (const scheme of ['light', 'dark'] as const) {
    test.describe(`pattern card heights ${width} ${scheme}`, () => {
      const coarse = width <= 1024;
      test.use({ viewport: { width, height: 900 }, hasTouch: coarse, isMobile: width <= 768, colorScheme: scheme });
      test.beforeEach(({}, info) => {
        test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
      });

      test('cards have one height and one set of line offsets', async ({ page }) => {
        await mockPatterns(page, PATTERNS);
        await page.goto('patterns');
        await page.getByText('Initech', { exact: true }).locator('visible=true').first().waitFor({ timeout: 20_000 });
        await expectNoHorizontalScroll(page);
        if (width < 1280) {
          const m = await page.getByTestId('pattern-card').locator('visible=true').evaluateAll((els) => els.map((el) => {
            const r = el.getBoundingClientRect();
            const audio = el.querySelector('[data-testid^="pattern-card-audio-"]')!.getBoundingClientRect();
            const select = el.querySelector('select')!.getBoundingClientRect();
            const btns = Array.from(el.querySelectorAll('button')).filter((b) => b.querySelector('svg')).map((b) => b.getBoundingClientRect().height);
            const wrapped = (el.children[0] as HTMLElement).getBoundingClientRect().height > 24;
            return { wrapped, top: Math.round(r.top), h: r.height, audioOffset: r.bottom - audio.bottom, selectOffset: select.top - r.top, btns };
          }));
          expect(m).toHaveLength(6);
          // Cards in the same row as one with action buttons grow with it through the subgrid; every other card matches.
          const actionTops = new Set(m.filter((c) => c.btns.length > 0).map((c) => c.top));
          const plain = m.filter((c) => !actionTops.has(c.top) && !c.wrapped);
          expect(plain.length).toBeGreaterThan(0);
          for (const c of plain) {
            expect(Math.abs(c.h - plain[0].h), `card heights ${JSON.stringify(m.map((x) => x.h))}`).toBeLessThanOrEqual(1);
            expect(Math.abs(c.audioOffset - plain[0].audioOffset)).toBeLessThanOrEqual(1);
            expect(Math.abs(c.selectOffset - plain[0].selectOffset)).toBeLessThanOrEqual(1);
          }
          // A row that holds a card with buttons is one height, and the buttons keep their touch size on coarse pointers.
          for (const top of actionTops) {
            const row = m.filter((c) => c.top === top);
            for (const c of row) expect(Math.abs(c.h - row[0].h)).toBeLessThanOrEqual(1);
          }
          if (coarse) for (const c of m) for (const h of c.btns) expect(h).toBeGreaterThanOrEqual(44);
          console.log(`heights ${width}`, JSON.stringify(m.map((c) => c.h)));
        }
        await (width < 1280 ? page.getByTestId('pattern-card').locator('visible=true') : page.locator('tbody tr:visible')).first().evaluate((el) =>
          window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 90, behavior: 'instant' }));
        await shoot(page, `patterns-${width}-${scheme}`, 'pattern-cards');
      });
    });
  }
}
