import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { test, expect, type Page } from '@playwright/test';
import { shoot } from './fixtures/shots';

const PAGE_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../src/main_app/pair_page');
const IP_BASE = 'http://192.0.2.10:8000';
const NAME_BASE = 'http://example-mac.local:8000';
const TOKEN = 'T'.repeat(43);
const KEY = 'c'.repeat(64);

const feed = (slug: string, title: string) => ({ slug, title, path: `/${slug}?key=${KEY}` });
const FEEDS = [
  feed('example-podcast', 'Example Podcast'),
  feed('daily-example', 'Daily Example'),
  feed('long-title-example', 'An Example Podcast With an Extremely Long Title That Keeps Going Across Several Lines of a Narrow Phone Screen'),
  feed('weekly-example', 'Weekly Example Show'),
  feed('night-example', 'Night Example'),
];

// 1x1 solid PNG, scaled by the page
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg==', 'base64');
const NO_ART = 'daily-example';

type Mode = { feeds?: typeof FEEDS; expired?: boolean; nameOk?: boolean; httpsBase?: string; addPage?: boolean };

async function mount(page: Page, mode: Mode = {}) {
  const posts: unknown[] = [];
  const nameHits: string[] = [];
  const artHits: string[] = [];
  const asset = (name: string, type: string) => ({ status: 200, contentType: type, body: readFileSync(path.join(PAGE_DIR, name)) });
  await page.route(`${IP_BASE}/**`, async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === `/pair/${TOKEN}`) return route.fulfill(asset('index.html', 'text/html'));
    if (url.pathname === '/pair-assets/pair.js') return route.fulfill(asset('pair.js', 'text/javascript'));
    if (url.pathname === '/pair-assets/pair.css') return route.fulfill(asset('pair.css', 'text/css'));
    if (url.pathname === `/api/v1/app/pairing/${TOKEN}`) {
      if (mode.expired) return route.fulfill({ status: 404, json: { error: 'Not found', status: 404 } });
      return route.fulfill({ json: {
        ipBase: mode.httpsBase ?? IP_BASE, nameBase: mode.httpsBase ? null : NAME_BASE, healthPath: '/api/v1/health', addPage: mode.addPage ?? false, expiresAt: '2026-12-19T12:10:00Z',
        feeds: mode.feeds ?? FEEDS,
      } });
    }
    const art = url.pathname.match(/^\/api\/v1\/feeds\/([^/]+)\/artwork$/);
    if (art) {
      artHits.push(art[1]);
      return art[1] === NO_ART ? route.fulfill({ status: 404 }) : route.fulfill({ status: 200, contentType: 'image/png', body: PNG });
    }
    if (url.pathname === `/api/v1/app/pairing/${TOKEN}/address`) {
      posts.push(route.request().postDataJSON());
      return route.fulfill({ status: 204 });
    }
    return route.fulfill({ status: 404 });
  });
  await page.route(`${NAME_BASE}/**`, async (route) => {
    nameHits.push(new URL(route.request().url()).pathname);
    if (mode.nameOk) return route.fulfill({ status: 200, contentType: 'application/json', body: '{}', headers: { 'access-control-allow-origin': '*' } });
    return route.abort('namenotresolved');
  });
  await page.goto(`${IP_BASE}/pair/${TOKEN}`);
  return { posts, nameHits, artHits };
}

const subscribeHrefs = (page: Page) => page.locator('a:has-text("Subscribe")').evaluateAll((els) => els.map((e) => (e as HTMLAnchorElement).getAttribute('href')));

const HTTPS_BASE = 'https://relay.example.com/t/abc123';
const IOS_UA = 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1';
const INSTRUCTION = 'Tap Copy. In Apple Podcasts, open Library, tap the menu (three dots), choose Follow a Show by URL and paste the address.';

const SCHEME = process.env.PAIR_SHOTS_DARK ? 'dark' : 'light';

test.describe('pairing page', () => {
  test.use({ colorScheme: SCHEME });

  test('links stay on the IP when the name does not resolve', async ({ page }) => {
    const { posts, nameHits } = await mount(page);
    await expect(page.getByRole('heading', { name: 'Add MinusPod feeds' })).toBeVisible();
    await expect(page.locator('.feed')).toHaveCount(FEEDS.length);
    for (const href of await subscribeHrefs(page)) expect(href).toContain('192.0.2.10:8000/');
    for (const href of await subscribeHrefs(page)) expect(href).not.toContain('example-mac.local');
    expect(nameHits).toEqual(['/api/v1/health']);
    await expect.poll(() => posts).toEqual([{ address: 'ip' }]);
    await expect(page.getByText(/opml/i)).toHaveCount(0);
    await shoot(page, `feeds-${SCHEME}-${page.viewportSize()!.width}`, 'pair');
    await shoot(page, `pair-${page.viewportSize()!.width}`);
  });

  test('links use the name when it answers', async ({ page }) => {
    const { posts } = await mount(page, { nameOk: true });
    await expect(page.locator('.feed')).toHaveCount(FEEDS.length);
    for (const href of await subscribeHrefs(page)) expect(href).toContain('example-mac.local:8000/');
    await expect.poll(() => posts).toEqual([{ address: 'name' }]);
  });

  test('Subscribe uses the pcast scheme off iOS and Copy falls back to a selected field', async ({ page }) => {
    await mount(page);
    await expect(page.locator('.feed')).toHaveCount(FEEDS.length);
    expect((await subscribeHrefs(page))[0]).toBe(`pcast://192.0.2.10:8000/example-podcast?key=${KEY}`);
    await page.evaluate(() => { document.execCommand = () => false; });
    await page.locator('.feed').first().getByRole('button', { name: 'Copy' }).click();
    await expect(page.locator('.fallback')).toHaveValue(`${IP_BASE}/example-podcast?key=${KEY}`);
  });

  test('empty state', async ({ page }) => {
    await mount(page, { feeds: [] });
    await expect(page.getByText('No feeds yet. Add a podcast in MinusPod on your Mac first.')).toBeVisible();
    await shoot(page, `empty-${SCHEME}-${page.viewportSize()!.width}`, 'pair');
  });

  test('expired token', async ({ page }) => {
    const { posts } = await mount(page, { expired: true });
    await expect(page.getByText('This code has expired. Open MinusPod on your Mac and choose Add to My Phone again.')).toBeVisible();
    expect(posts).toEqual([]);
    await shoot(page, `expired-${SCHEME}-${page.viewportSize()!.width}`, 'pair');
  });

  test('targets meet the 44 px floor on a coarse pointer and nothing overflows', async ({ page }, info) => {
    await mount(page);
    await expect(page.locator('.feed')).toHaveCount(FEEDS.length);
    const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
    for (const el of await page.locator('.feed .btn').all()) {
      const box = (await el.boundingBox())!;
      if (coarse) { expect(box.height).toBeGreaterThanOrEqual(44); expect(box.width).toBeGreaterThanOrEqual(44); }
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    const first = page.locator('.feed').first();
    const sub = (await first.getByRole('link', { name: 'Subscribe' }).boundingBox())!;
    const cp = (await first.getByRole('button', { name: 'Copy' }).boundingBox())!;
    console.log(`TARGETS ${info.project.name} subscribe ${sub.width}x${sub.height} copy ${cp.width}x${cp.height}`);
  });

  test('cards share one height, titles clamp and artwork falls back to a placeholder', async ({ page }) => {
    const { artHits } = await mount(page);
    const cards = page.locator('.feed');
    await expect(cards).toHaveCount(FEEDS.length);
    await expect.poll(() => artHits.sort()).toEqual(FEEDS.map((f) => f.slug).sort());
    await expect(page.locator('img.cover')).toHaveCount(FEEDS.length - 1);
    await expect(page.locator('.cover-ph')).toHaveCount(1);
    await expect(cards.nth(1).locator('.cover-ph')).toHaveCount(1);
    const heights = await cards.evaluateAll((els) => els.map((e) => Math.round(e.getBoundingClientRect().height * 100) / 100));
    expect(new Set(heights).size).toBe(1);
    const box = async (sel: string, i: number) => (await cards.nth(i).locator(sel).boundingBox())!;
    const withArt = await box('img.cover', 0);
    const noArt = await box('.cover-ph', 1);
    expect([withArt.width, withArt.height]).toEqual([56, 56]);
    expect([noArt.width, noArt.height]).toEqual([56, 56]);
    expect(withArt.x).toBe(noArt.x);
    const title = cards.nth(2).locator('.feed-title');
    await expect(title).toHaveAttribute('title', FEEDS[2].title);
    const t = await title.evaluate((el) => ({ client: el.clientHeight, scroll: el.scrollHeight, line: parseFloat(getComputedStyle(el).lineHeight) }));
    expect(t.scroll).toBeGreaterThan(t.client);
    expect(t.client).toBeLessThanOrEqual(t.line * 2 + 1);
    const short = await cards.nth(0).locator('.feed-title').evaluate((el) => el.clientHeight);
    expect(short).toBeLessThan(t.client);
    for (const el of await page.locator('.feed .btn').all()) {
      const b = (await el.boundingBox())!;
      expect(b.height).toBeGreaterThanOrEqual(44);
      expect(b.width).toBeGreaterThanOrEqual(44);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  });

  test.describe('https addresses', () => {
    test('Android nests the https address after pcast://', async ({ page }) => {
      await mount(page, { httpsBase: HTTPS_BASE });
      await expect(page.locator('.feed')).toHaveCount(FEEDS.length);
      expect((await subscribeHrefs(page))[0]).toBe(`pcast://${HTTPS_BASE}/example-podcast?key=${KEY}`);
      await expect(page.getByText(INSTRUCTION)).toHaveCount(0);
      await shoot(page, `android-https-${page.viewportSize()!.width}`, 'https-links');
    });

    test.describe('on iOS', () => {
      test.use({ userAgent: IOS_UA });

      test('has no Subscribe link, Copy is primary and the steps show once', async ({ page }) => {
        await mount(page, { httpsBase: HTTPS_BASE });
        await expect(page.locator('.feed')).toHaveCount(FEEDS.length);
        await expect(page.locator('a:has-text("Subscribe")')).toHaveCount(0);
        await expect(page.locator('.feed .btn')).toHaveCount(FEEDS.length);
        await expect(page.locator('.feed .btn-primary')).toHaveCount(FEEDS.length);
        await expect(page.locator('.feed').first().getByRole('button', { name: 'Copy' })).toHaveClass(/btn-primary/);
        await expect(page.getByText(INSTRUCTION)).toBeVisible();
        for (const el of await page.locator('.feed .btn').all()) {
          expect((await el.boundingBox())!.height).toBeGreaterThanOrEqual(44);
        }
        const cp = (await page.locator('.feed .btn').first().boundingBox())!;
        console.log(`TARGETS ios-https ${page.viewportSize()!.width} copy ${cp.width}x${cp.height}`);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
        await shoot(page, `ios-https-${page.viewportSize()!.width}`, 'https-links');
      });

      test('keeps podcast:// on an http address', async ({ page }) => {
        await mount(page);
        await expect(page.locator('.feed')).toHaveCount(FEEDS.length);
        expect((await subscribeHrefs(page))[0]).toBe(`podcast://192.0.2.10:8000/example-podcast?key=${KEY}`);
      });
    });

    test.describe('with the relay add page', () => {
      const addHref = (slug: string) => `https://relay.example.com/add#${HTTPS_BASE}/${slug}?key=${KEY}`;

      const check = async (page: Page, shotName: string) => {
        await expect(page.locator('.feed')).toHaveCount(FEEDS.length);
        expect((await subscribeHrefs(page))[0]).toBe(addHref('example-podcast'));
        await expect(page.locator('.feed .btn-primary')).toHaveCount(FEEDS.length);
        await expect(page.locator('.feed').first().getByRole('button', { name: 'Copy' })).toHaveClass(/btn-secondary/);
        await expect(page.getByText(INSTRUCTION)).toHaveCount(0);
        const first = page.locator('.feed').first();
        const sub = (await first.getByRole('link', { name: 'Subscribe' }).boundingBox())!;
        const cp = (await first.getByRole('button', { name: 'Copy' }).boundingBox())!;
        for (const el of await page.locator('.feed .btn').all()) {
          expect((await el.boundingBox())!.height).toBeGreaterThanOrEqual(44);
        }
        console.log(`TARGETS ${shotName} ${page.viewportSize()!.width} subscribe ${sub.width}x${sub.height} copy ${cp.width}x${cp.height}`);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
        await shoot(page, `${shotName}-${page.viewportSize()!.width}`, 'add-page');
      };

      test('Subscribe opens the add page on Android and Copy stays secondary', async ({ page }) => {
        await mount(page, { httpsBase: HTTPS_BASE, addPage: true });
        await check(page, 'pair-android');
      });

      test.describe('on iOS', () => {
        test.use({ userAgent: IOS_UA });

        test('Subscribe opens the add page and the Apple Podcasts steps are gone', async ({ page }) => {
          await mount(page, { httpsBase: HTTPS_BASE, addPage: true });
          await check(page, 'pair-ios');
        });
      });

      test('an http base never uses the add page', async ({ page }) => {
        await mount(page, { addPage: true });
        await expect(page.locator('.feed')).toHaveCount(FEEDS.length);
        expect((await subscribeHrefs(page))[0]).toBe(`pcast://192.0.2.10:8000/example-podcast?key=${KEY}`);
      });
    });
  });
});
