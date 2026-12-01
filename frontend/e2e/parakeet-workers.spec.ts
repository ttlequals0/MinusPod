import { test, expect, type Page, type Route } from '@playwright/test';
import { mkdirSync, readFileSync } from 'node:fs';
import path from 'node:path';

// Screenshots are written only when MINUSPOD_SHOTS names a directory.
const SHOTS = process.env.MINUSPOD_SHOTS;

type State = { name: string; backend: string; parakeetApplies: boolean; gpuApplies: boolean; cuda: boolean };
const STATES: State[] = [
  { name: 'whisper-gpu', backend: 'local', parakeetApplies: false, gpuApplies: true, cuda: true },
  { name: 'parakeet-cpu', backend: 'parakeet', parakeetApplies: true, gpuApplies: false, cuda: false },
  { name: 'remote-api', backend: 'openai-api', parakeetApplies: false, gpuApplies: false, cuda: false },
];

// Fills every required Settings key from its declared type so the real page renders.
function settingsFixture(state: State): Record<string, unknown> {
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
    llmEnabled: true,
    whisperBackend: { value: state.backend, isDefault: false },
    whisperDevice: { value: state.cuda ? 'cuda' : 'cpu', isDefault: false },
    whisperDeviceCudaAvailable: state.cuda,
    gpuTranscribeMaxConcurrent: { value: 2, isDefault: false },
    gpuTranscribeMaxConcurrentApplies: state.gpuApplies,
    parakeetCpuWorkers: { value: 4, isDefault: false },
    parakeetCpuWorkersApplies: state.parakeetApplies,
    tailRetranscribeMinSeconds: { value: 10, isDefault: true },
    tailRetranscribeMaxSeconds: { value: 600, isDefault: true },
    skipSecondPass: { value: false, isDefault: true },
  });
  return out;
}

async function mockApi(page: Page, state: State) {
  const settings = settingsFixture(state);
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

async function openTranscription(page: Page) {
  await page.goto('settings');
  await page.getByRole('button', { name: /^AI and transcription/ }).locator('visible=true').click();
  const toggle = page.getByRole('button', { name: 'Transcription', exact: true });
  if ((await toggle.getAttribute('aria-expanded')) === 'false') await toggle.click();
  const section = page.locator('[data-search-key]').filter({ has: toggle });
  await section.first().waitFor();
  await page.waitForTimeout(400);
  return section.first();
}

const ids: Array<[string, string]> = [
  ['parakeetCpuWorkers', 'workers'],
  ['gpuTranscribeMaxConcurrent', 'gpu'],
  ['tailRetranscribeMinSeconds', 'tailmin'],
  ['tailRetranscribeMaxSeconds', 'tailmax'],
];

for (const state of STATES) {
  test(`transcription section, ${state.name}`, async ({ page }, info) => {
    const width = page.viewportSize()!.width;
    await mockApi(page, state);
    const section = await openTranscription(page);
    const local = state.backend !== 'openai-api';

    await expect(page.getByLabel('Parallel decode workers')).toHaveValue('4');
    await expect(page.getByLabel('Tail re-run minimum')).toHaveValue('10');
    await expect(page.getByLabel('Verification pass by default')).toBeVisible();
    await expect(page.getByText(/This has no effect on a GPU|This has no effect unless the backend is Parakeet/)).toHaveCount(state.parakeetApplies ? 0 : 1);
    await expect(page.getByLabel('Device')).toHaveCount(local ? 1 : 0);
    await expect(page.getByLabel('Concurrent GPU decodes')).toHaveCount(local ? 1 : 0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);

    for (const [id, tag] of ids) {
      const input = page.locator(`#${id}`);
      if (!(await input.count())) continue;
      const box = (await input.boundingBox())!;
      expect(box.x + box.width).toBeLessThanOrEqual(width);
      if (info.project.use.hasTouch) expect(box.height).toBeGreaterThanOrEqual(44);
      console.log(`BOX ${state.name} width=${width} ${tag}=${Math.round(box.width * 10) / 10}x${Math.round(box.height * 10) / 10}`);
    }
    if (local) {
      const box = (await page.locator('#whisperDevice').boundingBox())!;
      if (info.project.use.hasTouch) expect(box.height).toBeGreaterThanOrEqual(44);
      console.log(`BOX ${state.name} width=${width} device=${Math.round(box.width * 10) / 10}x${Math.round(box.height * 10) / 10}`);
    }

    if (SHOTS) {
      mkdirSync(SHOTS, { recursive: true });
      await section.screenshot({ path: path.join(SHOTS, `transcription-${state.name}-${width}.png`) });
    }
  });
}

test('global defaults no longer holds the verification pass control', async ({ page }) => {
  const width = page.viewportSize()!.width;
  await mockApi(page, STATES[0]);
  await page.goto('settings');
  await page.getByRole('button', { name: /^General/ }).locator('visible=true').click();
  const toggle = page.getByRole('button', { name: /^Global defaults/ });
  if ((await toggle.getAttribute('aria-expanded')) === 'false') await toggle.click();
  const section = page.locator('[data-search-key]').filter({ has: toggle }).first();
  await section.waitFor();
  await page.waitForTimeout(400);
  await expect(section.getByLabel('Verification pass by default')).toHaveCount(0);
  await expect(section.getByLabel('Cross-fetch differential default')).toBeVisible();
  if (SHOTS) {
    mkdirSync(SHOTS, { recursive: true });
    await section.screenshot({ path: path.join(SHOTS, `global-defaults-${width}.png`) });
  }
});
