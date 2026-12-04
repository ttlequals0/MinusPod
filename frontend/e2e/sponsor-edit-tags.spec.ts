import { test, expect, type Route } from '@playwright/test';
import { shoot } from './fixtures/shots';
import { sharedStub } from './fixtures/stubs';
import { tagVocabulary } from './fixtures/tag-vocabulary';

const SPONSOR = {
  id: 3, name: 'Acme', aliases: ['Acme Inc'], category: 'technology', segment_category: null, common_ctas: [], tags: ['technology', 'vpn'],
  is_active: true, pattern_count: 4, last_matched_at: '2026-11-01T00:00:00Z', created_at: '2026-09-01T00:00:00Z',
};

for (const width of [390, 1280]) {
  test.describe(`Sponsor edit dialog at ${width} px`, () => {
    test.use({ viewport: { width, height: 900 }, hasTouch: width < 1280 });

    test('shows the tag list as grouped toggle chips and saves the toggled tags', async ({ page }, info) => {
      test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
      const saved: unknown[] = [];
      await page.route('**/api/v1/**', async (route: Route) => {
        const req = route.request();
        const p = new URL(req.url()).pathname.replace(/^.*\/api\/v1/, '');
        let body: unknown;
        if (p === '/sponsors') body = { sponsors: [SPONSOR] };
        else if (p === '/tags/vocabulary') body = tagVocabulary();
        else if (p === '/sponsors/3/tags') { saved.push(req.postDataJSON()); body = { sponsor_id: 3, tags: req.postDataJSON().tags }; }
        else if (p === '/sponsors/3') body = SPONSOR;
        else body = sharedStub(p, 1) ?? {};
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
      });
      await page.goto('patterns?tab=sponsors');
      await page.getByRole('button', { name: 'Edit', exact: true }).first().click();
      const dialog = page.getByRole('dialog', { name: 'Edit Acme' });
      const tags = dialog.getByRole('group', { name: 'Tags' });
      await expect(tags.getByRole('button')).toHaveCount(49);
      await expect(tags.getByRole('button', { name: 'vpn', exact: true })).toHaveAttribute('aria-pressed', 'true');
      await expect(tags.getByRole('button', { name: 'business', exact: true })).toHaveAttribute('aria-pressed', 'false');
      if (width < 1280) {
        const heights = await tags.getByRole('button').evaluateAll((els) => els.map((el) => el.getBoundingClientRect().height));
        expect(Math.min(...heights), 'chip height').toBeGreaterThanOrEqual(44);
      }
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
      await tags.scrollIntoViewIfNeeded();
      await shoot(page, `sponsor-edit-${width}-100`, 'sponsor-edit-v4');
      await tags.getByRole('button', { name: 'business', exact: true }).click();
      await dialog.getByRole('button', { name: /^Save/ }).click();
      await expect.poll(() => saved.length).toBe(1);
      expect(saved[0]).toEqual({ tags: ['technology', 'vpn', 'business'] });
    });
  });
}
