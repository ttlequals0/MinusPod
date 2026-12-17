import { test, expect, type Page, type Route } from '@playwright/test';
import { settingsFixture } from './fixtures/settings-page';
import { shoot } from './fixtures/shots';
import { emailSettings, gpodderSettings, audiobookshelfSettings, processingTimeouts, sharedStub, youtubeSettings } from './fixtures/stubs';

const feed = {
  slug: 'example-podcast',
  title: 'The Daily Tech Show',
  sourceUrl: 'https://example.com/feed.xml',
  feedUrl: 'https://example.com/modified.xml',
  feedType: 'subscribed',
  episodeCount: 3,
  processingMode: 'standard',
  audioNormalizeOverride: null,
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
    else if (p.endsWith('/subscriber-keys')) body = { keys: [] };
    else if (p === '/feeds') body = { feeds: [state] };
    else if (p.endsWith('/episodes')) body = { episodes: [], total: 0 };
    else if (p === '/settings') body = { ...settingsFixture(), audioNormalizeEnabled: { value: true, isDefault: false } };
    else if (p === '/settings/whisper-models') body = { models: [] };
    else if (p === '/settings/processing-timeouts') body = processingTimeouts;
    else if (p === '/system/updates') body = { current: { version: '2.104.16' }, stable: null, edge: null, channel: 'stable', updateAvailable: false };
    else if (p === '/settings/youtube') body = youtubeSettings;
    else if (p === '/settings/gpodder') body = gpodderSettings;
    else if (p === '/settings/audiobookshelf') body = audiobookshelfSettings;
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

test('the feed audio leveling override shows the global value and saves each choice', async ({ page }, info) => {
  const patches: Record<string, unknown>[] = [];
  await mockApi(page, patches);
  await page.goto('feeds/example-podcast?section=settings');
  const select = page.getByLabel('Audio leveling', { exact: true });
  await select.scrollIntoViewIfNeeded();
  await expect(select.getByRole('option', { name: 'Use global (on)' })).toHaveCount(1);
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  const box = (await select.boundingBox())!;
  if (coarse) expect(box.height).toBeGreaterThanOrEqual(44);
  expect(await noOverflow(page)).toBe(true);
  await shoot(page, `feed-${info.project.name}`);

  await select.selectOption('off');
  await expect.poll(() => patches.at(-1)).toMatchObject({ audioNormalizeOverride: false });
  await select.selectOption('on');
  await expect.poll(() => patches.at(-1)).toMatchObject({ audioNormalizeOverride: true });
  await select.selectOption('');
  await expect.poll(() => patches.at(-1)).toMatchObject({ audioNormalizeOverride: null });
});
