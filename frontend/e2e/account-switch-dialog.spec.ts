import { test, expect, type Page, type Route } from '@playwright/test';
import { readFileSync, mkdirSync } from 'node:fs';
import path from 'node:path';

// Screenshots are written only when MINUSPOD_SHOTS names a directory.
const SHOTS = process.env.MINUSPOD_SHOTS;
const OLD_URL = 'https://old.example/v1';
const NEW_URL = 'https://new.example/v1';

// Fills every required Settings key from its declared type so the real page renders.
function settingsFixture(): Record<string, unknown> {
  const src = readFileSync(path.resolve('src/api/types.ts'), 'utf8');
  const body = src.slice(src.indexOf('export interface Settings {')).split('\n}\n')[0];
  const fill: Record<string, unknown> = {
    SettingValue: { value: '', isDefault: true },
    SettingValueNumber: { value: 1, isDefault: true },
    SettingValueBoolean: { value: false, isDefault: true },
    SettingValueNumberOrNull: { value: null, isDefault: true },
    boolean: false, string: '', number: 1, 'string | null': null,
    WhisperBackend: 'local', LlmProvider: 'anthropic',
  };
  const out: Record<string, unknown> = {};
  for (const m of body.matchAll(/^ {2}(\w+): (.+?);/gm)) if (m[2] in fill) out[m[1]] = fill[m[2]];
  Object.assign(out, {
    segmentCategoryActions: { value: {}, isDefault: true },
    jitBlockedUserAgents: { value: [], isDefault: true },
    modelPricingOverrides: { value: {}, isDefault: true },
    llmProvider: { value: 'openai-compatible', isDefault: false },
    openaiBaseUrl: { value: OLD_URL, isDefault: false },
    defaults: {},
  });
  return out;
}

const runs = [
  { id: 'r1', slug: 'example-podcast', episodeId: 'a1b2c3d4e5f6', title: 'The Daily Tech Show, episode one', state: 'running' },
  { id: 'r2', slug: 'example-podcast', episodeId: 'f6e5d4c3b2a1', title: 'The Daily Tech Show, episode two', state: 'running' },
];

interface Seen { puts: Record<string, unknown>[]; affectedCalls: number }

async function mockApi(page: Page, affected: typeof runs, seen: Seen) {
  const settings = settingsFixture();
  await page.route('**/api/v1/**', async (route: Route) => {
    const req = route.request();
    const p = new URL(req.url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/auth/status') body = { passwordSet: true, authenticated: true };
    else if (p === '/settings' && req.method() === 'GET') body = settings;
    else if (p === '/settings/ad-detection' && req.method() === 'PUT') {
      seen.puts.push(req.postDataJSON());
      body = { message: 'Settings updated' };
    } else if (p === '/settings/providers') {
      const none = { configured: false, source: 'none' };
      body = {
        cryptoReady: true, anthropic: none, openai: { ...none, baseUrl: OLD_URL }, openrouter: none,
        ollama: { ...none, baseUrl: '' }, typesafe: none, 'systemone-compatible': { ...none, baseUrl: '' },
        whisper: { ...none, baseUrl: '', model: '' },
      };
    } else if (p === '/failover') {
      const target = { active: false, source: null, since: null, reason: null, configured: false, enabled: true };
      const probe = { reachable: null, status: null, detail: '', checkedAt: null, healthyStreak: 0, failedStreak: 0 };
      body = {
        targets: { 'llm-a': target, 'llm-b': target, transcriber: target },
        probes: {
          'llm-a': probe, 'llm-b': probe, 'llm-failover': probe, transcriber: probe, 'transcriber-failover': probe,
        },
        policy: { probeIntervalMinutes: 5, recoveryProbes: 3 },
        events: [],
      };
    } else if (p === '/settings/whisper-models') {
      body = { models: [] };
    } else if (p === '/settings/providers/primary/affected-runs') {
      seen.affectedCalls += 1;
      body = { slot: 'primary', accountId: 'abc', affectedRuns: { count: affected.length, runs: affected } };
    }
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

async function shoot(page: Page, state: string, project: string) {
  if (!SHOTS) return;
  mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: path.join(SHOTS, `account-switch-${state}-${project}.png`), fullPage: false });
}

async function openAiSection(page: Page) {
  await page.goto('settings');
  await page.getByRole('button', { name: /^AI and transcription/ }).locator('visible=true').click();
}

async function openAndEditEndpoint(page: Page) {
  await openAiSection(page);
  const url = page.locator('#openaiBaseUrl');
  await expect(url).toBeVisible({ timeout: 15_000 });
  await url.fill(NEW_URL);

}

async function noOverflow(page: Page, phone: boolean) {
  if (!phone) return;
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
}

test.describe('provider account switch dialog', () => {
  test('lists affected runs and sends Cancel with the save', async ({ page }, info) => {
    const phone = info.project.name.startsWith('phone');
    const seen: Seen = { puts: [], affectedCalls: 0 };
    await mockApi(page, runs, seen);
    await openAndEditEndpoint(page);

    const group = page.getByRole('radiogroup', { name: /old primary account/ });
    await expect(group).toBeVisible();
    await expect(page.getByText('2 runs are still bound to the current primary account')).toBeVisible();
    await group.evaluate((el) => window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 360, behavior: 'instant' }));
    await page.waitForTimeout(300);
    await noOverflow(page, phone);
    if (phone) {
      const box = (await page.getByRole('radio', { name: 'Cancel those runs' }).boundingBox())!;
      expect(box.height).toBeGreaterThanOrEqual(44);
    }
    await shoot(page, 'requeue-default', info.project.name);

    await page.getByRole('radio', { name: 'Cancel those runs' }).click();
    await shoot(page, 'cancel-chosen', info.project.name);
    await page.getByRole('button', { name: /^Save changes$/i }).first().click();
    await expect.poll(() => seen.puts.length).toBe(1);
    expect(seen.puts[0]).toMatchObject({ openaiBaseUrl: NEW_URL, affectedRunsAction: 'cancel' });
  });

  test('sends Requeue by default', async ({ page }) => {
    const seen: Seen = { puts: [], affectedCalls: 0 };
    await mockApi(page, runs, seen);
    await openAndEditEndpoint(page);
    await expect(page.getByRole('radiogroup', { name: /old primary account/ })).toBeVisible();
    await page.getByRole('button', { name: /^Save changes$/i }).first().click();
    await expect.poll(() => seen.puts.length).toBe(1);
    expect(seen.puts[0]).toMatchObject({ openaiBaseUrl: NEW_URL, affectedRunsAction: 'requeue' });
  });

  test('shows no dialog when the change moves no run', async ({ page }, info) => {
    const phone = info.project.name.startsWith('phone');
    const seen: Seen = { puts: [], affectedCalls: 0 };
    await mockApi(page, [], seen);
    await openAndEditEndpoint(page);
    await expect.poll(() => seen.affectedCalls).toBeGreaterThan(0);
    await page.waitForTimeout(300);
    await expect(page.getByRole('radiogroup', { name: /old primary account/ })).toHaveCount(0);
    await expect(page.getByText(/still bound to the current/)).toHaveCount(0);
    await noOverflow(page, phone);
    await shoot(page, 'no-runs', info.project.name);
  });

  test('switching the primary provider type asks nothing', async ({ page }, info) => {
    const phone = info.project.name.startsWith('phone');
    const seen: Seen = { puts: [], affectedCalls: 0 };
    await mockApi(page, runs, seen);
    await openAiSection(page);
    const select = page.locator('#llmProvider');
    await expect(select).toBeVisible({ timeout: 15_000 });
    await select.selectOption('anthropic');
    await page.waitForTimeout(500);
    expect(seen.affectedCalls).toBe(0);
    await expect(page.getByRole('radiogroup', { name: /old primary account/ })).toHaveCount(0);
    await noOverflow(page, phone);
    await shoot(page, 'provider-type-switch', info.project.name);
  });
});
