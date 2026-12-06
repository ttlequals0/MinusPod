import { test, expect, type Page, type Route } from '@playwright/test';
import { settingsFixture } from './fixtures/settings-page';
import { setTextScale } from './fixtures/text-scale';
import { SHOTS, shoot as capture } from './fixtures/shots';
import { sharedStub } from './fixtures/stubs';

const WIDTHS = [320, 390, 768, 1280, 1440];

const node = (name: string, active: boolean) => ({
  node: name, active, consecutiveFailures: 0, lastSuccessAt: new Date().toISOString(), httpStatus: 200, outcome: 'healthy',
});
const sync = (over: Record<string, unknown>) => ({
  mode: 'contribute', reachable: true, checkedAt: '2026-12-03T19:19:00Z', lastSuccessAt: '2026-12-03T19:19:00Z',
  lastChanged: 193, holdUntil: null, holdSince: null, outboxCount: 1, contractCompatible: null, writesPaused: false, ...over,
});
const status = (patternServer: unknown) => ({
  status: 'ok', version: '2.104.2', uptime: 100, feeds: { total: 1 }, episodes: { total: 1, byStatus: {} },
  storage: { usedMb: 1, fileCount: 1 },
  settings: { retentionDays: 30, whisperModel: 'small', whisperDevice: 'cpu', baseUrl: '' },
  podping: { listenerEnabled: true, allNodesDown: false, degradedSince: null, nodes: [node('hive-one.example.com', true), node('hive-two.example.com', false)], check: null },
  patternServer,
});

async function mockApi(page: Page, patternServer: unknown) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/settings') body = settingsFixture();
    else if (p === '/settings/whisper-models') body = { models: [] };
    else if (p === '/settings/processing-timeouts') body = { softTimeoutSeconds: 3600, hardTimeoutSeconds: 7200, defaults: { softTimeoutSeconds: 3600, hardTimeoutSeconds: 7200 }, limits: { softMin: 300, hardMax: 86400 } };
    else if (p === '/settings/webhooks') body = { webhooks: [] };
    else if (p === '/auth/tokens') body = { tokens: [] };
    else if (p === '/system/status') body = status(patternServer);
    else if (p === '/feeds/problems' || p.endsWith('/problems')) body = { count: 0, threshold: 3, problems: [] };
    body ??= sharedStub(p);
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

async function openPanel(page: Page) {
  await page.goto('settings');
  const panel = page.getByRole('button', { name: /system health/i });
  await panel.scrollIntoViewIfNeeded();
  if ((await panel.getAttribute('aria-expanded')) !== 'true') await panel.click();
  await page.getByRole('button', { name: 'AdSieve details' }).waitFor();
}

const isCoarse = (page: Page) => page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);

const noOverflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

async function shoot(page: Page, name: string, width: number) {
  if (!SHOTS) return;
  await page.getByRole('button', { name: 'Podping details' }).evaluate((el) =>
    window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 140, behavior: 'instant' }));
  await page.waitForTimeout(250);
  await capture(page, `${name}-${width}`);
}

test('the AdSieve row collapses to a summary and expands to one line per fact', async ({ page }) => {
  await mockApi(page, sync({}));
  await openPanel(page);
  const toggle = page.getByRole('button', { name: 'AdSieve details' });
  const podping = page.getByRole('button', { name: 'Podping details' });
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await expect(toggle).toHaveText('AdSieve receiving and contributing');
  const [tb, pb] = [(await toggle.boundingBox())!, (await podping.boundingBox())!];
  expect(Math.abs(tb.x - pb.x)).toBeLessThan(1);
  if (await isCoarse(page)) {
    expect(tb.height).toBeGreaterThanOrEqual(44);
    expect(pb.height).toBeGreaterThanOrEqual(44);
  }
  await toggle.focus();
  await page.keyboard.press('Enter');
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  const lines = page.locator('#adsieve-details > div');
  await expect(lines).toHaveCount(3);
  await expect(lines.nth(0)).toContainText('Reachable, checked');
  await expect(lines.nth(2)).toHaveText('1 waiting to send');
  expect(await noOverflow(page)).toBe(true);
});

for (const width of WIDTHS) {
  test.describe(`health row width ${width}`, () => {
    const phone = width < 768;
    test.use({ viewport: { width, height: 900 }, hasTouch: phone, isMobile: phone });

    for (const [name, server, expand] of [
      ['collapsed', sync({}), false],
      ['expanded', sync({}), true],
      ['attention', sync({ holdUntil: '2026-12-04T00:00:00Z', contractCompatible: false, outboxCount: 3 }), true],
    ] as const) {
      test(`shots ${name}`, async ({ page }, info) => {
        test.skip(!SHOTS || info.project.name !== 'desktop-1440', 'screenshots run once, on request');
        await mockApi(page, server);
        await openPanel(page);
        if (expand) await page.getByRole('button', { name: 'AdSieve details' }).click();
        const toggle = page.getByRole('button', { name: 'AdSieve details' });
        const box = (await toggle.boundingBox())!;
        console.log(`BOX ${name} ${width} adsieve=${box.width.toFixed(1)}x${box.height.toFixed(1)} podping=${JSON.stringify(await page.getByRole('button', { name: 'Podping details' }).boundingBox())}`);
        if (phone) expect(box.height).toBeGreaterThanOrEqual(44);
        expect(await noOverflow(page)).toBe(true);
        await shoot(page, name, width);
      });
    }
  });
}

for (const scale of [100, 125, 150]) {
  test(`the AdSieve row stays inside the panel with text ${scale}%`, async ({ page }, info) => {
    await setTextScale(page, scale);
    await mockApi(page, sync({ holdUntil: '2026-12-04T00:00:00Z', contractCompatible: false, outboxCount: 3 }));
    await openPanel(page);
    const toggle = page.getByRole('button', { name: 'AdSieve details' });
    const panel = toggle.locator('xpath=ancestor::div[contains(@class,"border-t")][1]');
    const podping = page.getByRole('button', { name: 'Podping details' });
    expect((await podping.boundingBox())!.width).toBeGreaterThanOrEqual(110);
    const measure = async (label: string) => {
      const tb = (await toggle.boundingBox())!;
      const pb = (await panel.boundingBox())!;
      console.log(`TOGGLE ${info.project.name} ${scale}% ${label} ${tb.width.toFixed(1)}x${tb.height.toFixed(1)}`);
      expect(tb.height).toBeGreaterThanOrEqual(await isCoarse(page) ? 44 : 32);
      expect(tb.x).toBeGreaterThanOrEqual(pb.x - 0.5);
      expect(tb.x + tb.width).toBeLessThanOrEqual(pb.x + pb.width + 0.5);
      for (const el of await panel.locator('div, span, button').all()) {
        const clipped = await el.evaluate((n) => (n.scrollWidth > n.clientWidth + 1 && getComputedStyle(n).display !== 'inline' ? n.outerHTML.slice(0, 200) : ''));
        expect(clipped, 'clipped element').toBe('');
      }
      expect(await noOverflow(page)).toBe(true);
    };
    await measure('collapsed');
    await toggle.click();
    for (const line of await page.locator('#adsieve-details > div').all()) {
      const lb = (await line.boundingBox())!;
      const pb = (await panel.boundingBox())!;
      expect(lb.x + lb.width).toBeLessThanOrEqual(pb.x + pb.width + 0.5);
    }
    await measure('expanded');
    if (SHOTS && scale === 125 && info.project.name === 'phone-390') await shoot(page, 'scale125-health', 390);
  });
}

const LONGEST_REASON = "the server's database is not answering";
const HEALTH_STATES = [
  ['reachable', sync({})],
  ['not-reachable', sync({ reachable: false, reachableDetail: LONGEST_REASON, outboxCount: 3 })],
  ['not-checked', sync({ reachable: null, checkedAt: null, lastSuccessAt: null, lastChanged: null, outboxCount: 0 })],
] as const;

test('the panel asks for a server check only while it is open', async ({ page }) => {
  const probes: string[] = [];
  page.on('request', (req) => {
    const url = new URL(req.url());
    if (url.pathname.endsWith('/system/status')) probes.push(url.search);
  });
  await mockApi(page, sync({}));
  await page.goto('settings');
  const panel = page.getByRole('button', { name: /system health/i });
  await panel.scrollIntoViewIfNeeded();
  if ((await panel.getAttribute('aria-expanded')) === 'true') await panel.click();
  await page.waitForTimeout(500);
  expect(probes.length).toBeGreaterThan(0);
  expect(probes.every((q) => q === '')).toBe(true);
  await panel.click();
  await expect.poll(() => probes.includes('?probe=1')).toBe(true);
});

test.describe('health row with the longest reason at 320 px', () => {
  test.use({ viewport: { width: 320, height: 900 }, hasTouch: true, isMobile: true });

  test('wraps inside the panel with no horizontal overflow', async ({ page }) => {
    await mockApi(page, sync({ reachable: false, reachableDetail: LONGEST_REASON, outboxCount: 3 }));
    await openPanel(page);
    await page.getByRole('button', { name: 'AdSieve details' }).click();
    const row = page.locator('#adsieve-details').locator('xpath=..');
    await expect(page.locator('#adsieve-details > div').first()).toContainText('Not reachable, checked');
    await expect(page.locator('#adsieve-details > div').first()).toContainText(LONGEST_REASON);
    // Polled so the caret's rotate transition has settled.
    await expect.poll(() => row.evaluate((el) => [el, ...Array.from(el.querySelectorAll('*'))]
      .filter((n) => n.scrollWidth > n.clientWidth + 1 && getComputedStyle(n).display !== 'inline')
      .map((n) => `${n.tagName} ${n.scrollWidth}>${n.clientWidth} ${n.outerHTML.slice(0, 120)}`))).toEqual([]);
    expect(await noOverflow(page)).toBe(true);
  });
});

const HEALTH_SHOTS: ReadonlyArray<readonly [number, number, boolean]> = [
  [320, 100, false], [390, 100, false], [768, 100, false], [1280, 100, false], [1440, 100, false], [712, 125, false],
  [390, 100, true], [1280, 100, true],
];
for (const [width, scale, dark] of HEALTH_SHOTS) {
  for (const [state, server] of HEALTH_STATES) {
    if (dark && state !== 'not-reachable') continue;
    test.describe(`health shot ${state} ${width} ${scale}${dark ? ' dark' : ''}`, () => {
      const phone = width < 768;
      test.use({ viewport: { width, height: 900 }, hasTouch: phone, isMobile: phone, colorScheme: dark ? 'dark' : 'light' });

      test('captures the expanded AdSieve row', async ({ page }, info) => {
        test.skip(!SHOTS || info.project.name !== 'desktop-1440', 'screenshots run once, on request');
        await setTextScale(page, scale);
        await page.addInitScript((t) => localStorage.setItem('theme', t), dark ? 'dark' : 'light');
        await mockApi(page, server);
        await openPanel(page);
        await page.getByRole('button', { name: 'AdSieve details' }).click();
        expect(await noOverflow(page)).toBe(true);
        await page.getByRole('button', { name: 'Podping details' }).evaluate((el) =>
          window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 140, behavior: 'instant' }));
        await page.waitForTimeout(250);
        await capture(page, `${state}${dark ? '-dark' : ''}-${width}-${scale}`, 'final/health-v2');
      });
    });
  }
}
