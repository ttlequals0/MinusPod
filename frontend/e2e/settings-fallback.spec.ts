import { test, expect, type Page, type Route } from '@playwright/test';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { shoot } from './fixtures/shots';
import { settingsFixture } from './fixtures/settings-page';
import { expectNoHorizontalScroll } from './fixtures/no-scroll';

// Every StageTunables key as an unset entry, read from the declared type.
function stageTunables(): Record<string, unknown> {
  const src = readFileSync(path.resolve('src/api/types.ts'), 'utf8');
  const body = src.slice(src.indexOf('export interface StageTunables {')).split('\n}\n')[0];
  return Object.fromEntries([...body.matchAll(/^ {2}(\w+): StageTunableEntry/gm)].map((m) => [m[1], { value: null, isDefault: true, envOverride: null }]));
}

async function mockApi(page: Page, level: string, saved: unknown[]) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const req = route.request();
    const p = new URL(req.url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/auth/status') body = { passwordSet: true, authenticated: true };
    else if (p === '/settings/ad-detection' && req.method() === 'PUT') { saved.push(req.postDataJSON()); body = {}; }
    else if (p === '/settings') {
      body = {
        ...settingsFixture(), stageTunables: stageTunables(), stageTunableDefaults: Object.fromEntries(Object.keys(stageTunables()).map((k) => [k, null])),
        reasoningFallbackLevel: { value: level, isDefault: level === 'auto' },
        defaults: { reasoningFallbackLevel: 'auto', adDetectionParallelWindows: 4 },
        adDetectionParallelWindows: { value: 4, isDefault: true },
      };
    }
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

async function openSelect(page: Page) {
  await page.goto('settings');
  const group = page.getByRole('button', { name: /^AI and transcription/ }).locator('visible=true');
  await group.click();
  const heading = page.getByRole('button', { name: /LLM tunables/ }).first();
  await heading.waitFor({ timeout: 20_000 });
  if ((await heading.getAttribute('aria-expanded')) === 'false') await heading.click();
  const select = page.getByLabel('Reasoning fallback level');
  await select.scrollIntoViewIfNeeded();
  await page.waitForTimeout(600);
  await select.evaluate((el) => window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 140, behavior: 'instant' }));
  return select;
}

test('the select offers three options, marks the default and saves the change', async ({ page }) => {
  const saved: unknown[] = [];
  await mockApi(page, 'auto', saved);
  const select = await openSelect(page);
  await expect(select).toHaveValue('auto');
  expect(await select.locator('option').allTextContents()).toEqual(['Automatic', 'Low effort first', 'Reasoning off']);
  await expect(page.getByText(/Default: Automatic/)).toBeVisible();
  await select.selectOption('none');
  await page.getByRole('button', { name: 'Save LLM tunables' }).click();
  await expect.poll(() => saved).toEqual([{ reasoningFallbackLevel: 'none' }]);
  await expectNoHorizontalScroll(page);
  if (await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches)) {
    expect((await select.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  }
});

const WIDTHS = [320, 390, 466, 626, 768, 890, 1024, 1280, 1440];
const SETS = [...WIDTHS.map((width) => ({ width, scheme: 'light' as const })), { width: 390, scheme: 'dark' as const }, { width: 1440, scheme: 'dark' as const }];
for (const { width, scheme } of SETS) {
  test.describe(`settings fallback shot ${width} ${scheme}`, () => {
    test.use({ viewport: { width, height: 900 }, hasTouch: width <= 1024, isMobile: width <= 768, colorScheme: scheme });
    test('capture', async ({ page }, info) => {
      test.skip(!process.env.MINUSPOD_SHOTS || info.project.name !== 'desktop-1440', 'screenshot sweep: set MINUSPOD_SHOTS, one project');
      await mockApi(page, 'low', []);
      const select = await openSelect(page);
      await expectNoHorizontalScroll(page);
      const h = (await select.boundingBox())!.height;
      console.log(`MEASURE ${width} ${scheme} coarse=${await page.evaluate(() => matchMedia('(pointer: coarse)').matches)} select=${h}`);
      await shoot(page, `settings-fallback-${scheme === 'dark' ? `${width}-dark` : width}`);
    });
  });
}
