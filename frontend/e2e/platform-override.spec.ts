import { test, expect, type Page, type Route } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import path from 'node:path';

// Screenshots are written only when MINUSPOD_SHOTS names a directory.
const SHOTS = process.env.MINUSPOD_SHOTS;
const WIDTHS = [320, 390, 768, 1440];

const base = {
  slug: 'example-podcast',
  title: 'The Daily Tech Show',
  sourceUrl: 'https://example.com/feed.xml',
  feedUrl: 'https://example.com/modified.xml',
  feedType: 'subscribed',
  episodeCount: 3,
  processingMode: 'standard',
};
const STATES: Record<string, Record<string, unknown>> = {
  detected: { daiPlatform: 'megaphone', daiPlatformOverride: null, daiPlatformHint: null },
  override: { daiPlatform: 'megaphone', daiPlatformOverride: 'acast', daiPlatformHint: null },
  hint: { daiPlatform: null, daiPlatformOverride: null, daiPlatformHint: 'acast' },
  none: { daiPlatform: null, daiPlatformOverride: null, daiPlatformHint: null },
};

async function mockApi(page: Page, feed: Record<string, unknown>) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/auth/status') body = { passwordSet: true, authenticated: true };
    else if (p === '/feeds/example-podcast') body = feed;
    else if (p === '/feeds') body = { feeds: [feed] };
    else if (p === '/platforms') body = { platforms: [{ id: 'acast', name: 'Acast' }, { id: 'megaphone', name: 'Megaphone' }, { id: 'omny', name: 'Omny Studio' }] };
    else if (p === '/networks') body = { networks: [] };
    else if (p.endsWith('/episodes')) body = { episodes: [], total: 0 };
    else if (p === '/settings') body = { llmEnabled: true, defaults: {} };
    else if (p.endsWith('/cue-templates')) body = [];
    if (body === undefined) return route.fulfill({ status: 200, contentType: 'application/json', body: '{}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

async function shoot(page: Page, name: string) {
  if (!SHOTS) return;
  mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: path.join(SHOTS, `${name}.png`), fullPage: false });
}

for (const width of WIDTHS) {
  for (const scheme of width === 390 ? (['dark', 'light'] as const) : (['dark'] as const)) {
    test.describe(`platform override width ${width} ${scheme}`, () => {
      const phone = width < 768;
      test.use({ viewport: { width, height: 900 }, hasTouch: phone, isMobile: phone, colorScheme: scheme });

      for (const [state, fields] of Object.entries(STATES)) {
        test(`state ${state}`, async ({ page }, info) => {
          test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
          await mockApi(page, { ...base, ...fields });
          await page.addInitScript((t) => localStorage.setItem('theme', t), scheme);
          await page.goto('feeds/example-podcast?section=settings');
          const edit = page.getByRole('button', { name: /^(Edit|Add network)$/ }).first();
          await expect(edit).toBeVisible();
          const place = async () => {
            await edit.evaluate((el) => window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 300, behavior: 'instant' }));
            await page.waitForTimeout(300);
          };
          const noOverflow = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
          const suffix = `${state}-${width}-${scheme}`;

          await place();
          await noOverflow();
          const targets = [edit, ...(state === 'hint' ? [page.getByRole('button', { name: 'Use as platform' })] : [])];
          for (const target of targets) {
            const box = (await target.boundingBox())!;
            console.log(`[${suffix}] ${await target.textContent()} box ${box.width} x ${box.height} CSS px`);
            expect(box.height).toBeGreaterThanOrEqual(phone ? 44 : 28);
          }
          await shoot(page, `view-${suffix}`);

          await edit.click();
          const select = page.getByLabel('Platform', { exact: true });
          await expect(select).toBeVisible();
          const box = (await select.boundingBox())!;
          console.log(`[${suffix}] platform select box ${box.width} x ${box.height} CSS px`);
          expect(box.height).toBeGreaterThanOrEqual(phone ? 44 : 40);
          await noOverflow();
          await shoot(page, `edit-${suffix}`);
        });
      }
    });
  }
}
