import { test, expect, type Page, type Route } from '@playwright/test';

const FUTURE = '2999-01-01T00:00:00Z';
const SYNC = {
  consent: 'contribute', consentPromptMoved: false, enabled: true, serverUrl: 'https://patterns.example.com', frequency: 'daily',
  nextSyncAt: FUTURE, lastRun: '2026-11-30T03:00:00Z', lastSuccessAt: '2026-11-30T03:00:00Z', lastChanged: 4, lastError: null,
  lastSummary: null, cursor: 5, categories: ['sponsor'], categoryBreakdown: { sponsor: 3 }, instanceIdSet: true,
  publicSubmitterId: 'ab'.repeat(32), cryptoReady: true, serverContract: null, writesPaused: null, running: false,
  communityPatternsMatchingEnabled: true, communitySnapshotsKeep: 3,
};
const pattern = (id: number, vote: 'up' | 'down' | null) => ({
  id, scope: 'global', network_id: null, podcast_id: null, podcast_name: null, dai_platform: null,
  text_template: 'This episode is brought to you by Acme. Visit example.com/show for twenty percent off.',
  intro_variants: '[]', outro_variants: '[]', sponsor: 'Acme', confirmation_count: 5, false_positive_count: 0,
  last_matched_at: '2026-10-01T00:00:00Z', created_at: '2026-09-01T00:00:00Z', created_from_episode_id: null,
  is_active: true, can_split: false, disabled_at: null, disabled_reason: null, created_by: 'auto', source: 'community',
  community_id: `a1b2c3d4-0000-4000-8000-00000000000${id % 10}`, version: 1, category: 'sponsor', trust: 'active',
  community_vote: vote, adsieveEditState: 'unedited',
});

async function mockApi(page: Page, sync: Record<string, unknown>) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown = {};
    if (p === '/auth/status') body = { passwordSet: true, authenticated: true };
    else if (p === '/settings/community-sync' || p === '/community-patterns/sync-status') body = sync;
    else if (p === '/patterns') body = { patterns: [pattern(11, null), pattern(12, 'up'), pattern(13, 'down')] };
    else if (p === '/patterns/stats') {
      body = { total: 3, active: 3, inactive: 0, by_scope: { global: 3 }, no_sponsor: 0, never_matched: 0, stale_count: 0,
        high_false_positive_count: 0, stale_patterns: [], no_sponsor_patterns: [], high_false_positive_patterns: [] };
    } else if (p === '/patterns/cleanup') body = { enabled: true, pending: { total: 0, byKind: {} }, sponsorPending: { total: 0, byKind: {} } };
    else if (p === '/patterns/cleanup/suggestions' || p === '/patterns/cleanup/sponsor-suggestions') body = { suggestions: [] };
    else if (p === '/platforms') body = { platforms: [] };
    else if (p === '/networks') body = { networks: [] };
    else if (p === '/sponsors') body = { sponsors: [] };
    else if (p === '/status') body = { currentJob: null, queueLength: 0, queuedEpisodes: [], feedRefreshes: [], lastUpdated: 1 };
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

const noSidewaysScroll = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

test('the consent prompt asks once, preselects nothing and fits the viewport', async ({ page }) => {
  await mockApi(page, { ...SYNC, consent: null });
  await page.goto('patterns');
  const dialog = page.getByRole('dialog', { name: 'Use AdSieve patterns?' });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole('radio', { checked: true })).toHaveCount(0);
  await expect(dialog.getByRole('button', { name: 'Save choice' })).toBeDisabled();
  expect(await noSidewaysScroll(page)).toBe(true);
  if (await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches)) {
    for (const radio of await dialog.getByRole('radio').all()) {
      expect((await radio.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    }
    expect((await dialog.getByRole('button', { name: 'Save choice' }).boundingBox())!.height).toBeGreaterThanOrEqual(44);
  }
});

test('the vote buttons show the operator vote and meet the touch target on coarse pointers', async ({ page }) => {
  await mockApi(page, SYNC);
  await page.goto('patterns');
  const up = page.getByRole('button', { name: 'Upvote Acme' }).locator('visible=true');
  await expect(up).toHaveCount(3);
  await expect(up.nth(1)).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByRole('button', { name: 'Downvote Acme' }).locator('visible=true').nth(2)).toHaveAttribute('aria-pressed', 'true');
  expect(await noSidewaysScroll(page)).toBe(true);
  if (await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches)) {
    for (const button of await up.all()) {
      const box = (await button.boundingBox())!;
      expect(box.width).toBeGreaterThanOrEqual(44);
      expect(box.height).toBeGreaterThanOrEqual(44);
    }
  }
});

test('votes are disabled with the reason when consent is not contribute', async ({ page }) => {
  await mockApi(page, { ...SYNC, consent: 'receive' });
  await page.goto('patterns');
  const up = page.getByRole('button', { name: 'Upvote Acme' }).locator('visible=true').first();
  await expect(up).toBeDisabled();
  await expect(up).toHaveAttribute('title', 'Voting needs Receive and contribute in Settings.');
});

test('the downvote asks for a reason and sends nothing until confirmed', async ({ page }) => {
  await mockApi(page, SYNC);
  let sent: unknown = null;
  await page.route('**/api/v1/patterns/*/vote', async (route) => {
    sent = route.request().postDataJSON();
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(pattern(11, 'down')) });
  });
  await page.goto('patterns');
  await page.getByRole('button', { name: 'Downvote Acme' }).locator('visible=true').first().click();
  const dialog = page.getByRole('dialog', { name: 'Downvote this pattern?' });
  await expect(dialog).toBeVisible();
  expect(sent).toBeNull();
  expect(await noSidewaysScroll(page)).toBe(true);
  await dialog.getByLabel('Reason').selectOption('not_an_ad');
  await dialog.getByRole('button', { name: 'Downvote' }).click();
  await expect.poll(() => sent).toEqual({ vote: 'down', reason: 'not_an_ad' });
});

test('the open pattern dialog keeps showing a downvote after the list drops the turned-off row', async ({ page }) => {
  await mockApi(page, SYNC);
  let downvoted = false;
  const voted = { ...pattern(11, 'down'), is_active: false, disabled_reason: 'downvoted' };
  const json = (route: Route, body: unknown) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  await page.route(/\/api\/v1\/patterns(\?|$)/, (route) =>
    json(route, { patterns: downvoted ? [pattern(12, 'up'), pattern(13, 'down')] : [pattern(11, null), pattern(12, 'up'), pattern(13, 'down')] }));
  await page.route('**/api/v1/patterns/11/audio', (route) =>
    json(route, { state: 'none', available: false, counts: { matches: 0, rejected: 0, outOfScope: 0 } }));
  await page.route('**/api/v1/patterns/11', (route) => json(route, downvoted ? voted : pattern(11, null)));
  await page.route('**/api/v1/patterns/11/vote', (route) => { downvoted = true; return json(route, voted); });
  await page.goto('patterns');
  await page.getByRole('button', { name: /View pattern 11:/ }).locator('visible=true').first().click();
  const detail = page.getByRole('dialog').first();
  await detail.getByRole('button', { name: 'Downvote' }).click();
  await page.getByRole('dialog', { name: 'Downvote this pattern?' }).getByRole('button', { name: 'Downvote' }).click();
  await expect(detail.getByText('You downvoted this pattern, so it stays off here.')).toBeVisible();
  await expect(detail.getByText('Inactive', { exact: true })).toBeVisible();
  await expect(detail.getByRole('button', { name: 'Downvote' })).toHaveAttribute('aria-pressed', 'true');
});
