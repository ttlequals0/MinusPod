import { test, expect, type Page, type Route } from '@playwright/test';
import { mkdirSync, readFileSync } from 'node:fs';
import path from 'node:path';

// Screenshots are written only when MINUSPOD_SHOTS names a directory.
const SHOTS = process.env.MINUSPOD_SHOTS;

// Fills every required Settings key from its declared type so the real page renders.
function settingsFixture(applies: boolean): Record<string, unknown> {
  const src = readFileSync(path.resolve('src/api/types.ts'), 'utf8');
  const body = src.slice(src.indexOf('export interface Settings {')).split('\n}\n')[0];
  const fill: Record<string, unknown> = {
    SettingValue: { value: '', isDefault: true },
    SettingValueNumber: { value: 1, isDefault: true },
    SettingValueBoolean: { value: false, isDefault: true },
    SettingValueNumberOrNull: { value: null, isDefault: true },
    boolean: false,
    string: '',
    number: 1,
    'string | null': null,
    WhisperBackend: 'local',
    LlmProvider: 'anthropic',
  };
  const out: Record<string, unknown> = {};
  for (const m of body.matchAll(/^ {2}(\w+): (.+?);/gm)) if (m[2] in fill) out[m[1]] = fill[m[2]];
  Object.assign(out, {
    segmentCategoryActions: { value: {}, isDefault: true },
    jitBlockedUserAgents: { value: [], isDefault: true },
    modelPricingOverrides: { value: {}, isDefault: true },
    defaults: {},
    whisperBackend: { value: applies ? 'parakeet' : 'local', isDefault: false },
    parakeetCpuWorkers: { value: 4, isDefault: false },
    parakeetCpuWorkersApplies: applies,
  });
  return out;
}

async function mockApi(page: Page, applies: boolean) {
  const settings = settingsFixture(applies);
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/auth/status') body = { passwordSet: true, authenticated: true };
    else if (p === '/settings') body = settings;
    else if (p === '/settings/whisper-models') body = { models: [] };
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

async function openControl(page: Page) {
  await page.goto('settings');
  await page.getByRole('button', { name: /^AI and transcription/ }).locator('visible=true').click();
  const section = page.getByRole('button', { name: 'Transcription', exact: true });
  if ((await section.getAttribute('aria-expanded')) === 'false') await section.click();
  const input = page.getByLabel('Parallel decode workers');
  await input.evaluate((el) => {
    window.scrollBy({ top: el.getBoundingClientRect().top - window.innerHeight * 0.35, behavior: 'instant' });
  });
  await page.waitForTimeout(250);
  return input;
}

for (const applies of [true, false]) {
  test(`parallel decode workers control, applies=${applies}`, async ({ page }, info) => {
    const width = page.viewportSize()!.width;
    await mockApi(page, applies);
    const input = await openControl(page);
    await expect(input).toHaveValue('4');
    const hint = page.getByText(/This has no effect/);
    await expect(hint).toHaveCount(applies ? 0 : 1);

    const box = (await input.boundingBox())!;
    expect(box.x + box.width).toBeLessThanOrEqual(width);
    if (info.project.use.hasTouch) expect(box.height).toBeGreaterThanOrEqual(44);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    console.log(`BOX applies=${applies} width=${width} input=${Math.round(box.width * 10) / 10}x${Math.round(box.height * 10) / 10}`);

    if (SHOTS) {
      mkdirSync(SHOTS, { recursive: true });
      await page.screenshot({ path: path.join(SHOTS, `parakeet-workers-${applies ? 'applies' : 'hint'}-${width}.png`), fullPage: false });
    }
  });
}
