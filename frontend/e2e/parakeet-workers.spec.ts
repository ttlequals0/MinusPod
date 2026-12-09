import { test, expect, type Locator, type Page, type Route } from '@playwright/test';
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
    whisperModel: { value: 'small', isDefault: true },
    whisperLanguage: { value: 'en', isDefault: true },
    whisperComputeType: { value: 'auto', isDefault: true },
    localModelIdleUnloadSeconds: { value: 1800, isDefault: true },
    whisperApiBaseUrl: { value: 'http://localhost:8765/v1', isDefault: false },
    whisperApiModel: { value: 'whisper-1', isDefault: true },
    whisperApiTimeoutSeconds: { value: 600, isDefault: true },
    whisperMaxAttempts: { value: 2, isDefault: true },
    transcribeMaxChunkSeconds: { value: 600, isDefault: true },
    transcribeConcurrentChunks: { value: 4, isDefault: true },
    transcribeChunkOverlapSeconds: { value: 30, isDefault: true },
    whisperPoolEnabled: { value: false, isDefault: true },
    whisperPoolMaxRequests: { value: 4, isDefault: true },
    whisperPoolMaxEpisodes: { value: 1, isDefault: true },
  });
  return out;
}

const WHISPER_MODELS = [
  { id: 'tiny', name: 'Tiny', vram: '~1GB', speed: '~1 min/60min', quality: 'Basic' },
  { id: 'base', name: 'Base', vram: '~1GB', speed: '~1.5 min/60min', quality: 'Good' },
  { id: 'small', name: 'Small (Default)', vram: '~2GB', speed: '~2-3 min/60min', quality: 'Better' },
  { id: 'medium', name: 'Medium', vram: '~4GB', speed: '~4-5 min/60min', quality: '~15% better than Small' },
  { id: 'large-v3', name: 'Large v3', vram: '~5-6GB', speed: '~6-8 min/60min', quality: '~25% better than Small' },
];

async function mockApi(page: Page, state: State) {
  const settings = settingsFixture(state);
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/auth/status') body = { passwordSet: true, authenticated: true };
    else if (p === '/settings') body = settings;
    else if (p === '/settings/whisper-models') body = { models: WHISPER_MODELS };
    else if (p === '/settings/processing-timeouts') body = { softTimeoutSeconds: 3600, hardTimeoutSeconds: 7200, defaults: { softTimeoutSeconds: 3600, hardTimeoutSeconds: 7200 }, limits: { softMin: 300, hardMax: 86400 } };
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

// Viewport-only captures: scroll the section into view, then step down one viewport (minus the fixed bars) at a time.
async function shootSeries(page: Page, section: Locator, name: string, width: number) {
  if (!SHOTS) return;
  mkdirSync(SHOTS, { recursive: true });
  const vh = page.viewportSize()!.height;
  const step = vh - 140;
  const top = await section.evaluate((el) => el.getBoundingClientRect().top + window.scrollY);
  const height = await section.evaluate((el) => el.getBoundingClientRect().height);
  let y = top - 90;
  for (let n = 1; y < top + height; n += 1) {
    await page.evaluate((to) => window.scrollTo({ top: to, behavior: 'instant' }), y);
    await page.waitForTimeout(200);
    await page.screenshot({ path: path.join(SHOTS, `${name}-${width}-${n}.png`), fullPage: false });
    y += step;
  }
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

const GPU_HINT = /no effect while transcription runs on the CPU/;
const PARAKEET_HINT = /no effect unless the backend is Parakeet running on CPU|no effect on a GPU/;

for (const state of STATES) {
  test(`transcription section, ${state.name}`, async ({ page }, info) => {
    const width = page.viewportSize()!.width;
    await mockApi(page, state);
    const section = await openTranscription(page);
    const local = state.backend !== 'openai-api';

    await expect(page.getByLabel('Parallel decode workers')).toHaveValue('4');
    await expect(page.getByLabel('Tail re-run minimum')).toHaveValue('10');
    await expect(page.getByLabel('Verification pass by default')).toBeVisible();
    await expect(page.getByText(PARAKEET_HINT)).toHaveCount(state.parakeetApplies ? 0 : 1);
    await expect(page.getByLabel('Device')).toHaveCount(local ? 1 : 0);
    await expect(page.getByLabel('Concurrent GPU decodes')).toHaveCount(local ? 1 : 0);
    if (local) await expect(page.getByText(GPU_HINT)).toHaveCount(state.gpuApplies ? 0 : 1);
    if (state.backend === 'local') {
      await expect(page.getByLabel('Whisper model')).toHaveValue('small');
      await expect(page.getByLabel('Unload idle model after (seconds)')).toHaveValue('1800');
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);

    // The CUDA option is disabled without a GPU and keyboard stepping never selects it.
    if (local) {
      const device = page.locator('#whisperDevice');
      const cuda = device.locator('option[value="cuda"]');
      expect(await cuda.evaluate((el) => (el as HTMLOptionElement).disabled)).toBe(!state.cuda);
      if (!state.cuda) {
        await device.focus();
        await expect(device).toBeFocused();
        await page.keyboard.press('ArrowDown');
        await page.keyboard.press('ArrowDown');
        await expect(device).not.toHaveValue('cuda');
      }
    }

    const boxes: string[] = [];
    for (const [id, tag] of [...ids, ['whisperDevice', 'device']] as Array<[string, string]>) {
      const box = await page.evaluate((sel) => {
        const el = document.querySelector(sel);
        if (!el) return null;
        const r = el.getBoundingClientRect();
        return { x: r.x, w: r.width, h: r.height };
      }, `#${id}`);
      if (!box) continue;
      expect(box.x + box.w).toBeLessThanOrEqual(width);
      if (info.project.use.hasTouch) expect(box.h).toBeGreaterThanOrEqual(44);
      boxes.push(`${tag}=${Math.round(box.w * 10) / 10}x${Math.round(box.h * 10) / 10}`);
    }
    console.log(`BOX ${state.name} width=${width} ${boxes.join(' ')}`);

    await shootSeries(page, section, `transcription-${state.name}`, width);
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
  await shootSeries(page, section, 'global-defaults', width);
});
