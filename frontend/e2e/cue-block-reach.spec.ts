import { test, expect, type Page, type Route } from '@playwright/test';
import { settingsFixture } from './fixtures/settings-page';
import { shoot } from './fixtures/shots';
import { sharedStub } from './fixtures/stubs';

const HELP = 'When an ad-break cue is followed by ads within this many seconds, the cut starts at the cue and gaps between those ads are cut too. 0 turns it off.';

const feed = {
  slug: 'example-podcast',
  title: 'The Daily Tech Show',
  sourceUrl: 'https://example.com/feed.xml',
  feedUrl: 'https://example.com/modified.xml',
  feedType: 'subscribed',
  episodeCount: 3,
  processingMode: 'standard',
  cueBlockReachOverride: 120,
};

async function mockApi(page: Page, patches: Record<string, unknown>[]) {
  const state: Record<string, unknown> = { ...feed };
  await page.route('**/api/v1/**', async (route: Route) => {
    const req = route.request();
    const p = new URL(req.url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown = sharedStub(p);
    if (p === '/feeds/example-podcast' && req.method() === 'PATCH') {
      const patch = req.postDataJSON();
      patches.push(patch);
      Object.assign(state, patch);
      body = state;
    } else if (p === '/feeds/example-podcast') body = state;
    else if (p === '/feeds/subscriber-keys' || p.endsWith('/subscriber-keys')) body = { keys: [] };
    else if (p === '/feeds') body = { feeds: [state] };
    else if (p.endsWith('/episodes')) body = { episodes: [], total: 0 };
    else if (p === '/settings') body = { ...settingsFixture(), audioCueDetectionEnabled: { value: true, isDefault: false } };
    else if (p === '/settings/whisper-models') body = { models: [] };
    else if (p === '/settings/processing-timeouts') body = { softTimeoutSeconds: 3600, hardTimeoutSeconds: 7200, defaults: { softTimeoutSeconds: 3600, hardTimeoutSeconds: 7200 }, limits: { softMin: 300, hardMax: 86400 } };
    else if (p === '/system/updates') body = { current: { version: '2.104.16' }, stable: null, edge: null, channel: 'stable', updateAvailable: false };
    else if (p === '/settings/youtube') body = {
      enabled: false, apiKeyConfigured: false, processDelayMinutes: 0, sbProbeAttempts: 6, sbProbeIntervalMinutes: 30,
      sbWatchIntervalHours: 12, sbWatchMaxDays: 7, llmFallback: true, ceilingLlmFallback: true, captionsAsTranscript: false,
      hidePrivate: true, transcribeFallback: false, proxyUrl: '', ytdlpExtraArgs: '',
      ytdlp: { autoUpdate: true, version: '2026.10.15', lastUpdateAt: null, lastCheckAt: null, lastError: null, runtimePath: '', bakedVersion: '2026.09.01' },
      cookies: { set: false, lines: 0, updatedAt: null },
      bounds: { processDelayMinutes: [0, 1440], sbProbeAttempts: [1, 48], sbProbeIntervalMinutes: [5, 720], sbWatchIntervalHours: [1, 168], sbWatchMaxDays: [1, 90] },
    };
    else if (p === '/settings/gpodder') body = {
      enabled: false, serverUrl: '', username: '', deviceId: 'minuspod', targetDevices: [], syncSubscribed: true, syncYoutube: true,
      syncLocal: false, syncRecents: false, replaceOriginals: false, settleSeconds: 30, fullCheckHours: 24, passwordConfigured: false,
      feedAuthEnabled: false, status: { state: 'off', blockedReason: null, lastSuccessAt: null, lastError: null, nextAttemptAt: null, pushed: {} },
      defaults: { enabled: false, serverUrl: '', username: '', deviceId: 'minuspod', targetDevices: [], syncSubscribed: true, syncYoutube: true, syncLocal: false, syncRecents: false, replaceOriginals: false, settleSeconds: 30, fullCheckHours: 24 },
    };
    else if (p === '/settings/notifications/email') body = {
      enabled: false, events: [], smtpHost: '', smtpPort: 587, smtpSecurity: 'starttls', smtpUsername: '',
      smtpPasswordConfigured: false, fromAddress: '', recipients: '',
    };
    else if (p === '/settings/update-check') body = { enabled: true, channel: 'stable' };
    else if (p === '/settings/webhooks') body = { webhooks: [] };
    else if (p === '/auth/tokens') body = { tokens: [] };
    else if (p.endsWith('/problems')) body = { count: 0, threshold: 3, problems: [] };
    else if (p.endsWith('/cue-templates')) body = [];
    body ??= {};
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

const noOverflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

async function centre(page: Page, name: string | RegExp) {
  const input = page.getByRole('spinbutton', { name });
  for (let i = 0; i < 4; i++) {
    await input.evaluate((el) => el.scrollIntoView({ block: 'center', behavior: 'instant' }));
    await page.waitForTimeout(400);
  }
  const top = await input.evaluate((el) => el.getBoundingClientRect().top);
  expect(top).toBeGreaterThan(0);
  expect(top).toBeLessThan(await page.evaluate(() => window.innerHeight));
}

test('the feed cue tuning override row saves block reach', async ({ page }, info) => {
  const patches: Record<string, unknown>[] = [];
  await mockApi(page, patches);
  await page.goto('feeds/example-podcast?section=settings');
  await page.getByRole('button', { name: /Cue tuning overrides/ }).click();
  const input = page.getByRole('spinbutton', { name: 'Block reach (seconds)' });
  await expect(input).toHaveValue('120');
  await expect(page.getByText(HELP, { exact: false }).first()).toBeVisible();
  await centre(page, 'Block reach (seconds)');
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  const box = (await input.boundingBox())!;
  console.log(`[${info.project.name}] block reach input ${box.width} x ${box.height} CSS px, coarse=${coarse}`);
  if (coarse) expect(box.height).toBeGreaterThanOrEqual(44);
  expect(await noOverflow(page)).toBe(true);
  await shoot(page, `feed-${info.project.name}`);

  await input.fill('0');
  await input.blur();
  await expect.poll(() => patches.at(-1)).toMatchObject({ cueBlockReachOverride: 0 });
  await input.fill('');
  await input.blur();
  await expect.poll(() => patches.at(-1)).toMatchObject({ cueBlockReachOverride: null });
});

test('the global audio cue section lists block reach under ad cutting', async ({ page }, info) => {
  await mockApi(page, []);
  await page.goto('settings');
  await page.getByRole('navigation', { name: 'Settings categories' }).getByRole('button', { name: /^Detection/ }).click();
  await page.getByRole('button', { name: /^Audio cue detection/ }).first().click();
  const input = page.getByRole('spinbutton', { name: 'Block reach (seconds)' });
  await expect(input).toBeVisible();
  await expect(page.getByText(HELP, { exact: true })).toBeVisible();
  await centre(page, 'Block reach (seconds)');
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  const box = (await input.boundingBox())!;
  console.log(`[${info.project.name}] global input ${box.width} x ${box.height} CSS px, coarse=${coarse}`);
  if (coarse) expect(box.height).toBeGreaterThanOrEqual(44);
  expect(await noOverflow(page)).toBe(true);
  await shoot(page, `global-${info.project.name}`);
});
