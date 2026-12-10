import { test, expect, type Page, type Route } from '@playwright/test';
import { settingsFixture } from './fixtures/settings-page';
import { shoot } from './fixtures/shots';
import { emailSettings, gpodderSettings, processingTimeouts, sharedStub, youtubeSettings } from './fixtures/stubs';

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
    else if (p === '/settings/processing-timeouts') body = processingTimeouts;
    else if (p === '/system/updates') body = { current: { version: '2.104.16' }, stable: null, edge: null, channel: 'stable', updateAvailable: false };
    else if (p === '/settings/youtube') body = youtubeSettings;
    else if (p === '/settings/gpodder') body = gpodderSettings;
    else if (p === '/settings/notifications/email') body = emailSettings;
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

async function checkReachInput(page: Page, shotName: string) {
  const input = page.getByRole('spinbutton', { name: 'Block reach (seconds)' });
  await input.scrollIntoViewIfNeeded();
  const top = await input.evaluate((el) => el.getBoundingClientRect().top);
  expect(top).toBeGreaterThan(0);
  expect(top).toBeLessThan(await page.evaluate(() => window.innerHeight));
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  const box = (await input.boundingBox())!;
  if (coarse) expect(box.height).toBeGreaterThanOrEqual(44);
  expect(await noOverflow(page)).toBe(true);
  await shoot(page, shotName);
}

test('the feed cue tuning override row saves block reach', async ({ page }, info) => {
  const patches: Record<string, unknown>[] = [];
  await mockApi(page, patches);
  await page.goto('feeds/example-podcast?section=settings');
  await page.getByRole('button', { name: /Cue tuning overrides/ }).click();
  const input = page.getByRole('spinbutton', { name: 'Block reach (seconds)' });
  await expect(input).toHaveValue('120');
  await expect(page.getByText(HELP, { exact: false }).first()).toBeVisible();
  await checkReachInput(page, `feed-${info.project.name}`);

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
  await checkReachInput(page, `global-${info.project.name}`);
});
