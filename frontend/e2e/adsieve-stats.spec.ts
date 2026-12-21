import { test, expect, type Page, type Route } from '@playwright/test';
import { setTextScale } from './fixtures/text-scale';
import { shoot } from './fixtures/shots';
import { sharedStub, syncStatus } from './fixtures/stubs';

type State = 'contribute' | 'receive' | 'neither' | 'error';

const STATS = (state: State) => ({
  consent: state === 'error' ? 'contribute' : state, enabled: state === 'contribute' || state === 'receive', contributing: state === 'contribute',
  adsCut: 128, secondsSaved: 9420, patternMatchedAds: 410,
  topSponsors: [{ sponsor: 'Acme', ads: 41 }, { sponsor: 'Globex', ads: 27 }, { sponsor: 'Initech', ads: 19 }, { sponsor: 'Umbrella', ads: 8 }, { sponsor: 'Hooli', ads: 3 }],
  patternsHeld: 1840, patternsByCategory: [{ category: 'sponsor', patterns: 1320 }, { category: 'intro', patterns: 310 }, { category: 'outro', patterns: 140 }, { category: 'cross_promo', patterns: 70 }],
  patternsMatched: 212, patternsNeverMatched: 1628, upvotesSent: 31, downvotesSent: 6,
  downvoteReasons: [{ reason: 'not_an_ad', votes: 3 }, { reason: 'wrong_sponsor', votes: 2 }, { reason: 'other', votes: 1 }],
  contributed: { created: 9, variant: 4, duplicate: 6, rejected: 2 }, protectedPatterns: 12, editedPatterns: 5, removedAfterKeeping: 2,
  since: '2026-12-03T00:00:00Z',
});

async function mockApi(page: Page, state: State) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let status = 200;
    let body: unknown;
    if (p === '/stats/adsieve') {
      if (state === 'error') { status = 500; body = { error: 'boom' }; } else body = STATS(state);
    } else if (p === '/settings/community-sync' || p === '/community-patterns/sync-status') {
      body = syncStatus(state === 'error' ? 'contribute' : state);
    } else if (p === '/feeds') body = { feeds: [] };
    else if (sharedStub(p) !== undefined) body = sharedStub(p);
    // 404, not 503: the client retries a 503 with backoff, which holds the page skeleton for about 4 s.
    else { status = 404; body = { error: 'not mocked' }; }
    await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

const CASES = [{ width: 320, scale: 100 }, { width: 390, scale: 100 }, { width: 712, scale: 125 }, { width: 768, scale: 100 },
  { width: 1280, scale: 100 }, { width: 1440, scale: 100 }];

for (const { width, scale } of CASES) {
  test.describe(`Stats AdSieve section at ${width} px, text ${scale}%`, () => {
    test.use({ viewport: { width, height: 900 }, hasTouch: width < 1280 });

    for (const state of ['contribute', 'receive', 'neither', 'error'] as State[]) {
      test(`${state} state fits without sideways scroll`, async ({ page }, info) => {
        test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
        await setTextScale(page, scale);
        await mockApi(page, state);
        await page.goto('stats');
        const section = page.locator('#stats-adsieve');
        await expect(section.getByRole('heading', { level: 2, name: 'AdSieve', exact: true })).toBeVisible();
        if (state === 'error') await expect(section.getByRole('alert')).toContainText('Could not load AdSieve stats', { timeout: 20_000 });
        else if (state === 'neither') await expect(section.getByRole('link', { name: 'Open AdSieve settings' })).toBeVisible();
        else {
          await expect(section.getByText('Ads cut by AdSieve patterns')).toBeVisible();
          expect(await section.getByRole('heading', { level: 3 }).count()).toBe(state === 'contribute' ? 8 : 7);
        }
        await section.scrollIntoViewIfNeeded();
        await section.evaluate((el) => window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 90, behavior: 'instant' }));
        const tiles = await section.locator('div.row-span-3').evaluateAll((els) => els.map((el) => {
          const r = el.getBoundingClientRect();
          return { left: r.left, right: r.right, over: el.scrollWidth > el.clientWidth + 1 };
        }));
        for (const t of tiles) {
          expect(t.left).toBeGreaterThanOrEqual(0);
          expect(t.right).toBeLessThanOrEqual(width + 0.5);
          expect(t.over).toBe(false);
        }
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
        await shoot(page, `${state}-${width}-${scale}-top`, 'stats');
        if (state === 'contribute') {
          const group = section.getByRole('heading', { level: 3, name: 'Patterns from AdSieve' }).locator('..');
          const tops = await group.locator('div.row-span-3 > div:nth-child(2)').evaluateAll((els) => els.map((el) => Math.round(el.getBoundingClientRect().top)));
          expect(tops).toHaveLength(3);
          if (width >= 1024) expect(new Set(tops).size, `value rows at ${tops.join(', ')}`).toBe(1);
          else expect(tops[0], `first two value rows at ${tops.join(', ')}`).toBe(tops[1]);
          await group.evaluate((el) => window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 90, behavior: 'instant' }));
          await shoot(page, `stats-adsieve-${width}-${scale}`, 'pass5');
        }
        if (state === 'contribute' || state === 'receive') {
          await page.evaluate(() => window.scrollBy({ top: 650, behavior: 'instant' }));
          await shoot(page, `${state}-${width}-${scale}-mid`, 'stats');
          await page.evaluate(() => window.scrollBy({ top: 650, behavior: 'instant' }));
          await shoot(page, `${state}-${width}-${scale}-bottom`, 'stats');
        }
      });
    }
  });
}
