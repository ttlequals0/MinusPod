import { test, expect, type Page, type Route } from '@playwright/test';
import { expectNoHorizontalScroll } from './fixtures/no-scroll';
import { shoot } from './fixtures/shots';
import { sharedStub, patternStats } from './fixtures/stubs';

const pattern = (id: number, over: Record<string, unknown>) => ({
  id, scope: 'global', network_id: null, podcast_id: null, podcast_name: null, dai_platform: null,
  text_template: 'This episode is brought to you by Acme. Visit acme dot com slash show for twenty percent off.',
  intro_variants: '[]', outro_variants: '[]', sponsor: 'Acme', confirmation_count: 5, false_positive_count: 0,
  last_matched_at: '2026-10-01T00:00:00Z', created_at: '2026-09-01T00:00:00Z', created_from_episode_id: null,
  is_active: true, can_split: false, disabled_at: null, disabled_reason: null, created_by: 'auto', source: 'sponsorblock',
  category: 'sponsor', trust: 'active', cleanup_queued: false, ...over,
});

async function mockApi(page: Page, sources: string[]) {
  const patterns = [
    pattern(1, {}),
    pattern(2, { sponsor: null, category: 'intro', text_template: 'Welcome back to the show, where we talk about gadgets every week.' }),
    pattern(3, { sponsor: 'Widgetco', source: 'local' }),
  ];
  await page.route('**/api/v1/**', async (route: Route) => {
    const url = new URL(route.request().url());
    const p = url.pathname.replace(/^.*\/api\/v1/, '');
    if (p === '/patterns') sources.push(url.searchParams.get('source') ?? 'all');
    const source = url.searchParams.get('source');
    const rows = source ? patterns.filter((r) => r.source === source) : patterns;
    const body = p === '/patterns' ? { patterns: rows } : p === '/patterns/stats' ? patternStats(3) : (sharedStub(p) ?? {});
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

test('SponsorBlock patterns show their chip and no AdSieve controls', async ({ page }, info) => {
  const sources: string[] = [];
  await mockApi(page, sources);
  await page.goto('patterns');
  const chips = page.getByText('SponsorBlock', { exact: true }).locator('visible=true');
  await expect(chips).toHaveCount(2, { timeout: 20_000 });
  await expect(page.getByRole('button', { name: /Submit to AdSieve|Upvote|Downvote|Unprotect|Protect/ }).locator('visible=true')).toHaveCount(0);

  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  const open = page.getByRole('button', { name: /View pattern \d+:/ }).locator('visible=true');
  expect(await open.count()).toBeGreaterThanOrEqual(3);
  for (const box of await open.evaluateAll((els) => els.map((el) => el.getBoundingClientRect().height))) {
    if (coarse) expect(box).toBeGreaterThanOrEqual(44);
  }
  const vw = page.viewportSize()!.width;
  const b = (await chips.first().boundingBox())!;
  expect(b.x).toBeGreaterThanOrEqual(0);
  expect(b.x + b.width).toBeLessThanOrEqual(vw);
  await expectNoHorizontalScroll(page);
  await chips.first().scrollIntoViewIfNeeded();
  await page.evaluate(() => window.scrollBy(0, -140));
  await shoot(page, `patterns-${info.project.name}`, 'sponsorblock-source');

  const filter = page.getByLabel('Source');
  await filter.selectOption('sponsorblock');
  await expect.poll(() => sources.at(-1)).toBe('sponsorblock');
  await expect(page.getByText('Widgetco').locator('visible=true')).toHaveCount(0);
  await expectNoHorizontalScroll(page);
  await chips.first().scrollIntoViewIfNeeded();
  await page.evaluate(() => window.scrollBy(0, -140));
  await shoot(page, `patterns-filtered-${info.project.name}`, 'sponsorblock-source');
});
