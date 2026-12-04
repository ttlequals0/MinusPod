import { test, expect, type Page, type Route } from '@playwright/test';

const SYNC = {
  consent: 'contribute', consentPromptMoved: false, enabled: true, serverUrl: 'https://patterns.example.com', frequency: 'daily',
  nextSyncAt: '2999-01-01T00:00:00Z', lastRun: '2026-11-30T03:00:00Z', lastSuccessAt: '2026-11-30T03:00:00Z', lastChanged: 4,
  lastError: null, lastSummary: null, cursor: 5, categories: ['sponsor'], categoryBreakdown: { sponsor: 3 }, instanceIdSet: true,
  publicSubmitterId: 'ab'.repeat(32), cryptoReady: true, serverContract: null, writesPaused: null, running: false,
  communityPatternsMatchingEnabled: true, communitySnapshotsKeep: 3,
};
const TEXT = 'This episode is brought to you by Acme. Go to acme.example slash show and use code SHOW at checkout today.';
const pattern = {
  id: 101, scope: 'global', network_id: null, podcast_id: null, podcast_name: null, dai_platform: null, text_template: TEXT,
  intro_variants: '[]', outro_variants: '[]', sponsor: 'Acme', confirmation_count: 5, false_positive_count: 0,
  last_matched_at: '2026-10-01T00:00:00Z', created_at: '2026-09-01T00:00:00Z', created_from_episode_id: null, is_active: true,
  can_split: false, disabled_at: null, disabled_reason: null, created_by: 'auto', source: 'local', category: 'sponsor', trust: 'active',
};
const PREVIEW = {
  ready: [101], ready_count: 1, warning_count: 0, rejected_count: 0, pattern_count: 1, omitted_count: 0,
  omitted_reasons: { disabled: 0, unused: 0, submitted: 0 }, warnings: [], rejected: [],
  tiers: [{ id: 101, allowed: ['all'], narrowest: 'all' }],
  submissions: [{ id: 101, tier: 'all', body: { text_template: TEXT, sponsor: 'Acme', category: 'sponsor', source_language: 'en', tier: 'all', sponsor_tags: ['business'] }, base: { sponsor: 'Acme', aliases: [], tags: ['business'] } }],
  dedupe: [{ id: 101, band: 'new', communityId: null, similarity: null }],
};

async function mockApi(page: Page, submitted: unknown[]) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown = {};
    if (p === '/auth/status') body = { passwordSet: true, authenticated: true };
    else if (p === '/settings/community-sync' || p === '/community-patterns/sync-status') body = SYNC;
    else if (p === '/community-patterns/sync') body = { started: true };
    else if (p === '/patterns') body = { patterns: [pattern] };
    else if (p === '/patterns/stats') {
      body = { total: 1, active: 1, inactive: 0, by_scope: { global: 1 }, no_sponsor: 0, never_matched: 0, stale_count: 0,
        high_false_positive_count: 0, stale_patterns: [], no_sponsor_patterns: [], high_false_positive_patterns: [] };
    } else if (p === '/patterns/preview-export') body = PREVIEW;
    else if (p === '/community-patterns/submit') {
      submitted.push(route.request().postDataJSON());
      body = { items: [{ id: 101, outboxId: 7, outcome: 'queued' }] };
    } else if (p === '/community-patterns/outbox') {
      body = { items: [{ id: 7, kind: 'submit', patternId: 101, status: 'done', result: { result: 'created' }, lastError: null, nextAttemptAt: null }] };
    } else if (p === '/patterns/cleanup') body = { enabled: true, pending: { total: 0, byKind: {} }, sponsorPending: { total: 0, byKind: {} } };
    else if (p === '/patterns/cleanup/suggestions' || p === '/patterns/cleanup/sponsor-suggestions') body = { suggestions: [] };
    else if (p === '/platforms') body = { platforms: [] };
    else if (p === '/networks') body = { networks: [] };
    else if (p === '/sponsors') body = { sponsors: [] };
    else if (p === '/tags/vocabulary') body = { all_tags: ['business'], tags: [] };
    else if (p === '/status') body = { currentJob: null, queueLength: 0, queuedEpisodes: [], feedRefreshes: [], lastUpdated: 1 };
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

test('the review step shows what will be sent, sends nothing until confirmed, then shows the result', async ({ page }) => {
  const submitted: unknown[] = [];
  await mockApi(page, submitted);
  await page.goto('patterns');
  await page.getByRole('button', { name: /^Export/ }).locator('visible=true').first().click();
  const dialog = page.getByRole('dialog', { name: 'Export patterns' });
  await dialog.getByRole('radio', { name: /Check readiness/ }).check({ force: true });
  await dialog.getByRole('button', { name: 'Check readiness' }).click();
  await dialog.getByRole('button', { name: 'Submit to AdSieve' }).click();
  const card = dialog.getByRole('region', { name: 'Pattern 101' });
  await expect(card).toBeVisible({ timeout: 10_000 });
  await expect(card).toContainText(TEXT);
  await expect(card).toContainText('Language');
  expect(submitted).toEqual([]);
  const send = dialog.getByRole('button', { name: /^Send( \d+ patterns?)?$/ });
  await expect(send).toBeDisabled();
  await expect(send).toHaveText('Send');
  await card.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }).check();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  if (await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches)) {
    for (const control of [send, card.getByRole('checkbox'), dialog.getByRole('button', { name: 'Back' })]) {
      const box = (await control.boundingBox())!;
      expect(box.height).toBeGreaterThanOrEqual(44);
    }
  }
  await send.click();
  await expect(dialog.getByText('Published')).toBeVisible();
  expect(submitted).toEqual([{ items: [{ id: 101, tier: 'all' }] }]);
});
