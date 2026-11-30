import { test, expect, type Page, type Route } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import path from 'node:path';

// Screenshots are written only when MINUSPOD_SHOTS names a directory.
const SHOTS = process.env.MINUSPOD_SHOTS;

const feed = {
  slug: 'example-podcast',
  title: 'The Daily Tech Show',
  sourceUrl: 'https://example.com/feed.xml',
  feedUrl: 'https://example.com/modified.xml',
  feedType: 'subscribed',
  episodeCount: 3,
  processingMode: 'standard',
};

const settings = {
  llmEnabled: true,
  defaults: {},
  segmentCategoryActions: { value: { sponsor: 'remove', intro: 'keep', outro: 'keep', recap: 'mark', preview: 'mark', interaction: 'keep', selfPromo: 'remove' } },
};

async function mockApi(page: Page) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/auth/status') body = { passwordSet: true, authenticated: true };
    else if (p === '/feeds/example-podcast') body = feed;
    else if (p === '/feeds') body = { feeds: [feed] };
    else if (p.endsWith('/episodes')) body = { episodes: [], total: 0 };
    else if (p === '/settings') body = settings;
    else if (p.endsWith('/cue-templates')) body = [];
    else if (p === '/status') body = { currentJob: null, jobs: [], queueLength: 0, queuedEpisodes: [], feedRefreshes: [], hold: { queuePaused: false, holdUntil: null, holdSince: null, offlineHeld: 0, offlineServices: [] }, lastUpdated: Date.now() / 1000 };
    await route.fulfill({ status: 200, contentType: 'application/json', body: body === undefined ? '{}' : JSON.stringify(body) });
  });
}

async function shoot(page: Page, name: string) {
  if (!SHOTS) return;
  mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: path.join(SHOTS, name), fullPage: false });
}

const WIDTHS = [320, 344, 360, 375, 390];

test('feed segment action selector fits the container at narrow widths', async ({ page }, info) => {
  const phone = info.project.name.startsWith('phone');
  const widths = phone ? (info.project.name === 'phone-320' ? WIDTHS : [390]) : [page.viewportSize()!.width];
  await mockApi(page);
  await page.goto('feeds/example-podcast?section=settings');
  await page.getByRole('button', { name: /Segment actions/ }).click();
  const group = page.getByRole('radiogroup', { name: 'Sponsor action' });
  await expect(group.getByRole('radio')).toHaveCount(5);

  for (const width of widths) {
    await page.setViewportSize({ width, height: 844 });
    await group.scrollIntoViewIfNeeded();
    await page.waitForTimeout(150);
    const m = await group.evaluate((el) => {
      const g = el.getBoundingClientRect();
      const parent = el.parentElement!.getBoundingClientRect();
      const radios = [...el.querySelectorAll('button')].map((b) => {
        const r = b.getBoundingClientRect();
        return { right: r.right, height: r.height, clipped: b.scrollWidth > b.clientWidth, wraps: b.getClientRects().length > 1 || r.height > 50 };
      });
      const doc = document.documentElement;
      return { groupRight: g.right, groupWidth: g.width, parentRight: parent.right, parentWidth: parent.width, radios, docOverflow: doc.scrollWidth > doc.clientWidth };
    });
    console.log(`[${info.project.name}] ${width}px: selector ${m.groupWidth.toFixed(1)} in container ${m.parentWidth.toFixed(1)}`);
    expect(m.groupRight, `${width}px selector inside container`).toBeLessThanOrEqual(m.parentRight + 0.5);
    for (const r of m.radios) {
      expect(r.right, `${width}px choice inside container`).toBeLessThanOrEqual(m.parentRight + 0.5);
      expect(r.clipped, `${width}px choice text clipped`).toBe(false);
      expect(r.wraps, `${width}px choice wraps`).toBe(false);
      if (phone) expect(r.height).toBeGreaterThanOrEqual(44);
    }
    expect(m.docOverflow, `${width}px page scrolls sideways`).toBe(false);
    await shoot(page, `feed-segment-actions-inherit-${width}.png`);
  }
});
