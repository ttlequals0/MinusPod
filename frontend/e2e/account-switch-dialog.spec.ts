import { test, expect, type Page, type Route } from '@playwright/test';
import { readFileSync, mkdirSync } from 'node:fs';
import path from 'node:path';
import { ACCOUNT_PREFLIGHT_DEBOUNCE_MS } from '../src/pages/settings/accountSwitch';
import { sharedStub, processingTimeouts, settingsPageStubs, audiobookshelfSettings, emptyWav } from './fixtures/stubs';

// Screenshots are written only when MINUSPOD_SHOTS names a directory.
const SHOTS = process.env.MINUSPOD_SHOTS;
const OLD_URL = 'https://old.example/v1';
const NEW_URL = 'https://new.example/v1';
const SECONDARY_OLD = 'https://secondary-old.example/v1';
const SECONDARY_NEW = 'https://secondary-new.example/v1';
// Shaped like the API's AffectedRuns schema (a pytest validates this file against openapi.yaml).
const affected = JSON.parse(readFileSync(path.resolve('e2e/fixtures/affected-runs.json'), 'utf8'));
const secondaryRun = { ...affected.runs[0], runId: 'run-s1', slot: 'secondary', provider: 'ollama' };
const WIDTHS = [320, 390, 466, 626, 768, 890, 1024, 1280, 1440];

// Fills every required Settings key from its declared type so the real page renders.
function settingsFixture(secondary: boolean, primaryType: string): Record<string, unknown> {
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
    llmEnabled: true,
    llmProvider: { value: primaryType, isDefault: false },
    openaiBaseUrl: { value: OLD_URL, isDefault: false },
    defaults: {},
  });
  if (secondary) {
    Object.assign(out, {
      secondaryProviderEnabled: { value: true, isDefault: false },
      secondaryProvider: { value: 'ollama', isDefault: false },
      secondaryProviderBaseUrl: { value: SECONDARY_OLD, isDefault: false },
    });
  }
  return out;
}

let failedCalls: string[] = [];
test.beforeEach(() => { failedCalls = []; });
test.afterEach(() => { expect(failedCalls, 'every /api/v1 call the page makes needs a mock').toEqual([]); });

// Calls the Settings page makes that this spec does not assert on.
const pageStubs: Record<string, unknown> = {
  ...settingsPageStubs,
  '/settings/audiobookshelf': audiobookshelfSettings,
  '/settings/processing-timeouts': processingTimeouts,
  '/settings/webhooks': { webhooks: [] },
  '/auth/tokens': { tokens: [] },
  '/feeds': { feeds: [], lastRefreshCompletedAt: null },
  '/feeds/subscriber-keys': { keys: [] },
  '/feeds/problems': { count: 0, threshold: 3, problems: [] },
  '/settings/models': { models: [], count: 0 },
};

interface Seen { puts: Record<string, unknown>[]; preflights: URL[] }
type Answer = { count: number; runs: unknown[] } | 'error';

async function mockApi(page: Page, answers: Partial<Record<'primary' | 'secondary', Answer>>, opts: { secondary?: boolean; primaryType?: string } = {}) {
  const seen: Seen = { puts: [], preflights: [] };
  const settings = settingsFixture(!!opts.secondary, opts.primaryType ?? 'openai-compatible');
  // The 'error' answer 404s on purpose.
  page.on('response', (r) => {
    if (r.url().includes('/api/v1/') && r.status() >= 400 && !r.url().includes('/affected-runs')) {
      failedCalls.push(`${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`);
    }
  });
  await page.route('**/api/v1/**', async (route: Route) => {
    const req = route.request();
    const url = new URL(req.url());
    const p = url.pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/auth/status') body = { passwordSet: true, authenticated: true };
    else if (p === '/settings' && req.method() === 'GET') body = settings;
    else if (p === '/settings/ad-detection' && req.method() === 'PUT') {
      const payload = req.postDataJSON() as Record<string, unknown>;
      seen.puts.push(payload);
      for (const [key, value] of Object.entries(payload)) {
        if (typeof value === 'string') settings[key] = { value, isDefault: false };
      }
      const cancelIds = (payload.affectedRunsCancelIds as string[] | undefined) ?? [];
      const stranded = (['primary', 'secondary'] as const).flatMap((slot) => {
        const answer = answers[slot];
        return answer && answer !== 'error' ? answer.runs : [];
      }) as Array<Record<string, unknown>>;
      const runs = stranded.map((run) => ({
        ...run,
        action: payload.affectedRunsAction === 'cancel' && cancelIds.includes(run.runId as string) ? 'cancel' : 'requeue',
      }));
      const cancelled = runs.filter((run) => run.action === 'cancel').length;
      body = stranded.length === 0
        ? { message: 'Settings updated' }
        : {
          message: 'Settings updated',
          accountChanged: true,
          affectedRuns: {
            count: stranded.length,
            action: payload.affectedRunsAction ?? 'requeue',
            runs,
            cancelled,
            requeued: runs.length - cancelled,
          },
        };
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
    } else if (p.startsWith('/settings/providers/') && p.endsWith('/affected-runs')) {
      seen.preflights.push(url);
      const slot = p.split('/')[3] as 'primary' | 'secondary';
      const answer = answers[slot] ?? { count: 0, runs: [] };
      if (answer === 'error') return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not found"}' });
      body = { slot, accountId: 'abc', affectedRuns: answer };
    }
    // WebKit holds the page load event on an unanswered <audio> request, so the player's file needs a real body.
    if (p === '/settings/replacement-audio/file') return route.fulfill({ status: 200, contentType: 'audio/wav', body: emptyWav });
    body ??= p.startsWith('/settings/models') ? pageStubs['/settings/models'] : pageStubs[p] ?? sharedStub(p);
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
  return seen;
}

async function shoot(page: Page, state: string, width: number) {
  if (!SHOTS) return;
  mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: path.join(SHOTS, `account-switch-${state}-${width}.png`), fullPage: false });
}

async function openAiSection(page: Page) {
  await page.goto('settings');
  await page.getByRole('button', { name: /^AI and transcription/ }).locator('visible=true').click();
}

async function scrollTo(page: Page, selector: string) {
  await page.locator(selector).first().evaluate((el) => {
    const top = el.getBoundingClientRect().top + window.scrollY - window.innerHeight * 0.3;
    window.scrollTo({ top, behavior: 'instant' });
  });
  await page.waitForTimeout(250);
}

const group = (page: Page) => page.getByRole('radiogroup', { name: /old Provider A account/ });
const save = (page: Page) => page.getByRole('button', { name: /^Save changes$/i }).first();

async function noOverflow(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
}

async function coarseTargets(page: Page, names: Array<string | RegExp>) {
  for (const name of names) {
    const box = (await page.getByRole('radio', { name }).boundingBox())!;
    expect(box.height, `${name} height`).toBeGreaterThanOrEqual(44);
    expect(box.width, `${name} width`).toBeGreaterThanOrEqual(44);
  }
}

test.describe('provider account switch dialog', () => {
  test('lists the runs, measures its targets and sends Cancel for the primary slot', async ({ page }, info) => {
    const coarse = !!info.project.use.hasTouch;
    const seen = await mockApi(page, { primary: affected });
    await openAiSection(page);
    await page.locator('#openaiBaseUrl').fill(NEW_URL);

    await expect(group(page)).toBeVisible();
    await expect(page.getByText('2 jobs are still bound to the current Provider A account')).toBeVisible();
    await expect(page.getByText('The Daily Tech Show: Episode 12')).toBeVisible();
    await expect(page.getByText('running, OpenAI Compatible')).toBeVisible();
    await expect(page.getByText('running, Ollama')).toBeVisible();
    expect(seen.preflights.at(-1)!.searchParams.get('openaiBaseUrl')).toBe(NEW_URL);
    await noOverflow(page);
    if (coarse) await coarseTargets(page, ['Requeue jobs', 'Cancel jobs']);
    // Nothing in the dialog is clipped: every row's text fits its box.
    const clipped = await page.locator('li:has-text("running,")').evaluateAll(
      (els) => els.filter((el) => el.scrollWidth > el.clientWidth).length);
    expect(clipped).toBe(0);

    const shown = await page.locator('li:has-text("running,")').count();
    await page.getByRole('radio', { name: 'Cancel jobs' }).click();
    await save(page).click();
    await expect.poll(() => seen.puts.length).toBe(1);
    // The ids sent are exactly the rows the dialog showed.
    expect(shown).toBe(affected.runs.length);
    expect(seen.puts[0]).toMatchObject({ openaiBaseUrl: NEW_URL, affectedRunsAction: 'cancel' });
    expect((seen.puts[0].affectedRunsCancelIds as string[]).sort()).toEqual(affected.runs.map((r: { runId: string }) => r.runId).sort());
    expect(seen.puts[0]).not.toHaveProperty('affectedRunsSlots');
    await expect(page.getByRole('status').filter({ hasText: 'Saved. 2 jobs cancelled.' })).toBeVisible();
    if (coarse) {
      const box = (await page.getByRole('button', { name: 'Dismiss' }).boundingBox())!;
      expect(box.height).toBeGreaterThanOrEqual(44);
      expect(box.width).toBeGreaterThanOrEqual(44);
    }
  });

  test('sends no choice when the operator leaves the default Requeue', async ({ page }) => {
    const seen = await mockApi(page, { primary: affected });
    await openAiSection(page);
    await page.locator('#openaiBaseUrl').fill(NEW_URL);
    await expect(group(page)).toBeVisible();
    await save(page).click();
    await expect.poll(() => seen.puts.length).toBe(1);
    expect(seen.puts[0]).toMatchObject({ openaiBaseUrl: NEW_URL });
    expect(seen.puts[0]).not.toHaveProperty('affectedRunsAction');
    expect(seen.puts[0]).not.toHaveProperty('affectedRunsCancelIds');
    await expect(page.getByRole('status').filter({ hasText: 'Saved. 2 jobs requeued.' })).toBeVisible();
  });

  test('shows no dialog and sends no choice when the change moves no run', async ({ page }) => {
    const seen = await mockApi(page, { primary: { count: 0, runs: [] } });
    await openAiSection(page);
    await page.locator('#openaiBaseUrl').fill(NEW_URL);
    await expect.poll(() => seen.preflights.length).toBeGreaterThan(0);
    await page.waitForTimeout(300);
    await expect(group(page)).toHaveCount(0);
    await noOverflow(page);
    await save(page).click();
    await expect.poll(() => seen.puts.length).toBe(1);
    expect(seen.puts[0]).not.toHaveProperty('affectedRunsAction');
    expect(seen.puts[0]).not.toHaveProperty('affectedRunsCancelIds');
  });

  test('a Cancel chosen earlier is neither sent nor preselected later', async ({ page }) => {
    const answers: Parameters<typeof mockApi>[1] = { primary: affected };
    const seen = await mockApi(page, answers);
    await openAiSection(page);
    const url = page.locator('#openaiBaseUrl');
    await url.fill(NEW_URL);
    await page.getByRole('radio', { name: 'Cancel jobs' }).click();
    await url.fill(OLD_URL);
    await expect(group(page)).toHaveCount(0);

    // A later change shows the dialog again: Requeue is selected, not the old Cancel.
    await url.fill('https://third.example/v1');
    await expect(group(page)).toBeVisible();
    await expect(page.getByRole('radio', { name: 'Requeue jobs' })).toHaveAttribute('aria-checked', 'true');

    // And a later change with no runs sends no cancel even though Cancel was picked once.
    await page.getByRole('radio', { name: 'Cancel jobs' }).click();
    answers.primary = { count: 0, runs: [] };
    await url.fill('https://fourth.example/v1');
    await expect(group(page)).toHaveCount(0);
    await save(page).click();
    await expect.poll(() => seen.puts.length).toBe(1);
    expect(seen.puts[0]).not.toHaveProperty('affectedRunsAction');
  });

  test('with two slots, Cancel reaches only the slot whose dialog showed it', async ({ page }) => {
    const seen = await mockApi(page, { primary: affected, secondary: 'error' }, { secondary: true });
    await openAiSection(page);
    await page.locator('#openaiBaseUrl').fill(NEW_URL);
    await page.locator('#secondaryProviderBaseUrl').fill(SECONDARY_NEW);
    await expect(group(page)).toBeVisible();
    await expect(page.getByText(/Could not list the jobs on the current account/)).toBeVisible();
    await page.getByRole('radio', { name: 'Cancel jobs' }).click();
    await save(page).click();
    await expect.poll(() => seen.puts.length).toBe(1);
    expect(seen.puts[0]).toMatchObject({
      affectedRunsAction: 'cancel', openaiBaseUrl: NEW_URL, secondaryProviderBaseUrl: SECONDARY_NEW,
    });
    expect((seen.puts[0].affectedRunsCancelIds as string[]).sort()).toEqual(['run-a1b2c3', 'run-d4e5f6']);
    expect(seen.preflights.some((u) => u.pathname.includes('/secondary/')
      && u.searchParams.get('secondaryProviderBaseUrl') === SECONDARY_NEW)).toBe(true);
  });

  test('an edit made as Settings mounts is never checked against an empty value', async ({ page }) => {
    const seen = await mockApi(page, { primary: affected, secondary: { count: 1, runs: [secondaryRun] } }, { secondary: true });
    // Hold the Settings chunk until the settings response has arrived, so the page mounts with settings already cached.
    const settingsLoaded = page.waitForResponse((r) => new URL(r.url()).pathname.endsWith('/api/v1/settings'));
    let chunkHeld = false;
    await page.route('**/src/pages/Settings.tsx*', async (route) => {
      chunkHeld = true;
      await settingsLoaded;
      await route.continue();
    });
    // Keep the preflight debounce open until released, so the edit lands inside the window after mount.
    // It keys on the debounce constant, which no other code scheduled during Settings mount uses.
    await page.addInitScript((ms) => {
      const w = window as unknown as { __releaseDebounce: () => void };
      const held = new Map<number, () => void>();
      const nativeSet = window.setTimeout.bind(window);
      const nativeClear = window.clearTimeout.bind(window);
      let open = false;
      let next = 1e9;
      window.setTimeout = ((fn: () => void, delay?: number, ...args: unknown[]) => {
        if (open || delay !== ms) return nativeSet(fn, delay, ...args);
        held.set(++next, () => fn(...args as []));
        return next;
      }) as typeof window.setTimeout;
      window.clearTimeout = ((id?: number) => {
        if (id !== undefined && held.delete(id)) return;
        nativeClear(id);
      }) as typeof window.clearTimeout;
      w.__releaseDebounce = () => {
        open = true;
        [...held.values()].forEach((fire) => fire());
        held.clear();
      };
    }, ACCOUNT_PREFLIGHT_DEBOUNCE_MS);
    await openAiSection(page);
    await page.locator('#openaiBaseUrl').fill(NEW_URL);
    await page.locator('#secondaryProviderBaseUrl').fill(SECONDARY_NEW);
    await page.evaluate(() => (window as unknown as { __releaseDebounce: () => void }).__releaseDebounce());
    await expect.poll(() => seen.preflights.some((u) => u.pathname.includes('/secondary/')
      && u.searchParams.get('secondaryProviderBaseUrl') === SECONDARY_NEW)).toBe(true);
    await expect.poll(() => seen.preflights.some((u) => u.pathname.includes('/primary/')
      && u.searchParams.get('openaiBaseUrl') === NEW_URL)).toBe(true);
    for (const u of seen.preflights) {
      const typed = u.pathname.includes('/secondary/') ? 'secondaryProviderBaseUrl' : 'openaiBaseUrl';
      expect(u.searchParams.get(typed), u.search).toBe(typed === 'openaiBaseUrl' ? NEW_URL : SECONDARY_NEW);
      expect(u.searchParams.has('secondaryProvider'), u.search).toBe(false);
    }
    expect(chunkHeld, 'the Settings chunk route never matched').toBe(true);
  });

  test('each slot follows its own choice', async ({ page }) => {
    const seen = await mockApi(page, { primary: affected, secondary: { count: 1, runs: [secondaryRun] } }, { secondary: true });
    await openAiSection(page);
    await page.locator('#openaiBaseUrl').fill(NEW_URL);
    await page.locator('#secondaryProviderBaseUrl').fill(SECONDARY_NEW);
    await expect(page.getByRole('radiogroup', { name: /old Provider B account/ })).toBeVisible();
    await page.getByRole('radiogroup', { name: /old Provider B account/ }).getByRole('radio', { name: 'Cancel jobs' }).click();
    await save(page).click();
    await expect.poll(() => seen.puts.length).toBe(1);
    expect(seen.puts[0]).toMatchObject({ affectedRunsAction: 'cancel', affectedRunsCancelIds: ['run-s1'] });
  });

  test('asks the server about an endpoint edit even when the saved type does not read it', async ({ page }) => {
    const seen = await mockApi(page, { primary: affected }, { primaryType: 'anthropic' });
    await openAiSection(page);
    await page.getByLabel('Provider', { exact: true }).first().selectOption('openai-compatible');
    await page.locator('#openaiBaseUrl').fill(NEW_URL);
    await expect(group(page)).toBeVisible();
    expect(seen.preflights.at(-1)!.searchParams.get('openaiBaseUrl')).toBe(NEW_URL);
    await page.getByRole('radio', { name: 'Cancel jobs' }).click();
    await save(page).click();
    await expect.poll(() => seen.puts.length).toBe(1);
    expect(seen.puts[0]).toMatchObject({ affectedRunsAction: 'cancel' });
  });

  test('does not ask on every keystroke', async ({ page }) => {
    const start = new Date('2026-01-01T00:00:00Z');
    await page.clock.install({ time: start });
    const seen = await mockApi(page, { primary: affected });
    await openAiSection(page);
    await page.clock.pauseAt(new Date(start.getTime() + 3_600_000));
    // Two real MessageChannel hops let React's scheduler commit pending updates; requests reach the route
    // handler in order, so the settled sentinel means any request they triggered was counted.
    const flush = () => page.evaluate(async () => {
      for (let i = 0; i < 2; i++) await new Promise<void>((done) => { const c = new MessageChannel(); c.port1.onmessage = () => done(); c.port2.postMessage(0); });
      return fetch('/api/v1/auth/status').then((r) => r.status);
    });
    await flush();
    const before = seen.preflights.length;

    const typed = 'https://typed.example/v1';
    const url = page.locator('#openaiBaseUrl');
    await url.fill('');
    await url.pressSequentially(typed);
    await page.clock.runFor(ACCOUNT_PREFLIGHT_DEBOUNCE_MS - 1);
    await flush();
    expect(seen.preflights.length).toBe(before);

    await page.clock.runFor(1);
    await expect.poll(() => seen.preflights.length).toBe(before + 1);
    await flush();
    expect(seen.preflights.length).toBe(before + 1);
    expect(seen.preflights.at(-1)!.searchParams.get('openaiBaseUrl')).toBe(typed);
    await page.clock.runFor(50); // flushes react-query's faked setTimeout so the answer renders
    await expect(group(page)).toBeVisible();
  });

  test('switching the primary provider type asks nothing', async ({ page }) => {
    const seen = await mockApi(page, { primary: affected });
    await openAiSection(page);
    await page.locator('#llmProvider').selectOption('anthropic');
    await page.waitForTimeout(400);
    expect(seen.preflights).toHaveLength(0);
    await expect(group(page)).toHaveCount(0);
    await save(page).click();
    await expect.poll(() => seen.puts.length).toBe(1);
    expect(seen.puts[0]).not.toHaveProperty('affectedRunsAction');
  });
});

for (const width of WIDTHS) {
  test.describe(`account switch screenshots at ${width}`, () => {
    const touch = width <= 890;
    test.use({ viewport: { width, height: 900 }, hasTouch: touch, isMobile: width < 768 });

    test('dialog, cancel, saved note and no-runs states', async ({ page }, info) => {
      test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
      const answers: Parameters<typeof mockApi>[1] = { primary: affected };
      await mockApi(page, answers);
      await openAiSection(page);
      await page.locator('#openaiBaseUrl').fill(NEW_URL);
      await expect(group(page)).toBeVisible();
      await scrollTo(page, '[role="radiogroup"][aria-label*="old Provider A"]');
      await noOverflow(page);
      if (touch) await coarseTargets(page, ['Requeue jobs', 'Cancel jobs']);
      await shoot(page, 'dialog', width);

      await page.getByRole('radio', { name: 'Cancel jobs' }).click();
      await shoot(page, 'cancel-chosen', width);

      await save(page).click();
      await expect(page.getByRole('status').filter({ hasText: 'Saved. 2 jobs cancelled.' })).toBeVisible();
      await expect(group(page)).toHaveCount(0);
      await scrollTo(page, '[role="status"]:has-text("Saved.")');
      await noOverflow(page);
      await shoot(page, 'saved-note', width);

      answers.primary = { count: 0, runs: [] };
      await page.locator('#openaiBaseUrl').fill('https://third.example/v1');
      await expect(group(page)).toHaveCount(0);
      await page.waitForTimeout(300);
      await scrollTo(page, '#openaiBaseUrl');
      await noOverflow(page);
      await shoot(page, 'no-runs', width);
    });
  });
}
