import { test, expect, type Locator, type Page, type Route } from '@playwright/test';
import { settingsFixture } from './fixtures/settings-page';
import { shoot } from './fixtures/shots';
import { noOverflow } from './fixtures/settings-section';
import { emailSettings, gpodderSettings, audiobookshelfSettings, processingTimeouts, sharedStub, youtubeSettings } from './fixtures/stubs';

// The Known ad patterns and Inserted ads override rows on the global Segment actions card and the feed's
// Segment actions section: every choice fits the row with no clipped or wrapped label, touch targets are
// 44 px on coarse pointers, and a pick saves the expected payload.

const feed = {
  slug: 'example-podcast',
  title: 'The Daily Tech Show',
  sourceUrl: 'https://example.com/feed.xml',
  feedUrl: 'https://example.com/modified.xml',
  feedType: 'subscribed',
  episodeCount: 3,
  processingMode: 'standard',
  segmentCategoryActions: { sponsor: 'mark' },
  segmentOverrideActions: null,
};

const settings = () => ({
  ...settingsFixture(),
  segmentCategoryActions: { value: { sponsor: 'keep', cross_promo: 'mark' }, isDefault: false },
  segmentOverrideActions: { value: { known_pattern: 'remove', inserted_ad: 'category' }, isDefault: false },
});

type Saved = { method: string; path: string; body: Record<string, unknown> };

async function mockApi(page: Page, saved: Saved[]) {
  const state: Record<string, unknown> = { ...feed };
  await page.route('**/api/v1/**', async (route: Route) => {
    const req = route.request();
    const p = new URL(req.url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown = sharedStub(p);
    if (req.method() === 'PATCH' || req.method() === 'PUT') {
      const data = req.postDataJSON();
      saved.push({ method: req.method(), path: p, body: data });
      if (p === '/feeds/example-podcast') Object.assign(state, data);
      body = p === '/feeds/example-podcast' ? state : {};
    } else if (p === '/feeds/example-podcast') body = state;
    else if (p.endsWith('/subscriber-keys')) body = { keys: [] };
    else if (p === '/feeds') body = { feeds: [state] };
    else if (p.endsWith('/episodes')) body = { episodes: [], total: 0 };
    else if (p === '/settings') body = settings();
    else if (p === '/settings/whisper-models') body = { models: [] };
    else if (p === '/settings/processing-timeouts') body = processingTimeouts;
    else if (p === '/system/updates') body = { current: { version: '2.105.5' }, stable: null, edge: null, channel: 'stable', updateAvailable: false };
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

async function expectRowFits(page: Page, group: Locator, label: string) {
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  const m = await group.evaluate((el) => {
    const parent = el.parentElement!.getBoundingClientRect();
    const radios = [...el.querySelectorAll('button')].map((b) => {
      const r = b.getBoundingClientRect();
      return { right: r.right, height: r.height, clipped: b.scrollWidth > b.clientWidth, wraps: b.getClientRects().length > 1 || r.height > 50 };
    });
    return { groupRight: el.getBoundingClientRect().right, parentRight: parent.right, radios };
  });
  expect(m.groupRight, `${label} inside its row`).toBeLessThanOrEqual(m.parentRight + 0.5);
  for (const r of m.radios) {
    expect(r.right, `${label} choice inside its row`).toBeLessThanOrEqual(m.parentRight + 0.5);
    expect(r.clipped, `${label} choice text clipped`).toBe(false);
    expect(r.wraps, `${label} choice wraps`).toBe(false);
    if (coarse) expect(r.height, `${label} touch target`).toBeGreaterThanOrEqual(44);
  }
}

test('global override rows fit and save one row at a time', async ({ page }, info) => {
  const saved: Saved[] = [];
  await mockApi(page, saved);
  await page.addInitScript(() => localStorage.setItem('settings-section-segment-actions', 'true'));
  await page.goto('settings');
  await page.getByRole('button', { name: /^Detection/ }).filter({ visible: true }).first().click();
  const known = page.getByRole('radiogroup', { name: 'Known ad patterns action' });
  const inserted = page.getByRole('radiogroup', { name: 'Inserted ads action' });
  await expect(known.getByRole('radio')).toHaveCount(5, { timeout: 15_000 });
  await expect(known.getByRole('radio', { name: 'Remove' })).toHaveAttribute('aria-checked', 'true');
  await expect(inserted.getByRole('radio', { name: 'Use category action' })).toHaveAttribute('aria-checked', 'true');

  await page.getByRole('heading', { name: 'Overrides', exact: true }).evaluate((el) =>
    window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 160, behavior: 'instant' }));
  await page.waitForTimeout(250);
  await expectRowFits(page, known, 'Known ad patterns');
  await expectRowFits(page, inserted, 'Inserted ads');
  expect(await noOverflow(page)).toBe(true);
  await shoot(page, `segment-overrides-global-${info.project.name}`);

  await known.getByRole('radio', { name: 'Mark' }).click();
  await expect.poll(() => saved.at(-1)).toMatchObject({
    method: 'PUT', path: '/settings/ad-detection', body: { segmentOverrideActions: { known_pattern: 'mark' } },
  });
  await inserted.getByRole('radio', { name: 'Remove' }).focus();
  await page.keyboard.press('ArrowRight');
  await expect.poll(() => saved.at(-1)).toMatchObject({
    body: { segmentOverrideActions: { inserted_ad: 'beep' } },
  });
});

test('feed override rows fit with Inherit and save the full per-feed map', async ({ page }, info) => {
  const saved: Saved[] = [];
  await mockApi(page, saved);
  await page.goto('feeds/example-podcast?section=settings');
  await page.getByRole('button', { name: /Segment actions/ }).click();
  const known = page.getByRole('radiogroup', { name: 'Known ad patterns action' });
  const inserted = page.getByRole('radiogroup', { name: 'Inserted ads action' });
  await expect(known.getByRole('radio')).toHaveCount(6);
  await expect(known.getByRole('radio', { name: 'Inherit global (Remove)' })).toHaveAttribute('aria-checked', 'true');

  await page.getByRole('heading', { name: 'Overrides', exact: true }).evaluate((el) =>
    window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 120, behavior: 'instant' }));
  await page.waitForTimeout(250);
  await expectRowFits(page, known, 'Known ad patterns');
  await expectRowFits(page, inserted, 'Inserted ads');
  expect(await noOverflow(page)).toBe(true);
  await shoot(page, `segment-overrides-feed-${info.project.name}`);

  await known.getByRole('radio', { name: 'Use category action' }).click();
  await expect.poll(() => saved.at(-1)).toMatchObject({
    method: 'PATCH', path: '/feeds/example-podcast', body: { segmentOverrideActions: { known_pattern: 'category' } },
  });
  await inserted.getByRole('radio', { name: 'Mark' }).click();
  await expect.poll(() => saved.at(-1)).toMatchObject({
    body: { segmentOverrideActions: { known_pattern: 'category', inserted_ad: 'mark' } },
  });
  await known.getByRole('radio', { name: /^Inherit/ }).click();
  await expect.poll(() => saved.at(-1)).toMatchObject({
    body: { segmentOverrideActions: { inserted_ad: 'mark' } },
  });
});
