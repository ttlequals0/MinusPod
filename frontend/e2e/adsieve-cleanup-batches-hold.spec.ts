import { test, expect, type Page, type Route } from '@playwright/test';
import { shoot } from './fixtures/shots';
import { sharedStub } from './fixtures/stubs';

const WIDTHS = [320, 390, 768, 1440];
const HOLD_UNTIL = '2999-01-01T12:00:00Z';
const SYNC = {
  consent: 'contribute', consentPromptMoved: false, enabled: true, serverUrl: 'https://patterns.example.com', frequency: 'daily',
  nextSyncAt: '2999-01-01T00:00:00Z', lastRun: '2026-11-30T03:00:00Z', lastSuccessAt: '2026-11-30T03:00:00Z', lastChanged: 4,
  lastError: null, lastSummary: null, cursor: 5, categories: ['sponsor'], categoryBreakdown: { sponsor: 3 }, instanceIdSet: true,
  publicSubmitterId: 'ab'.repeat(32), cryptoReady: true, serverContract: null, writesPaused: null, running: false,
  communityPatternsMatchingEnabled: true, communitySnapshotsKeep: 3,
};
const SPONSORS = ['Acme', 'Widgetco', 'Example Co', 'Globex'];
const textFor = (n: number) => `This episode is brought to you by ${SPONSORS[n]}. Go to ${SPONSORS[n].toLowerCase().replace(' ', '')}.example slash show and use code SHOW at checkout today.`;
const pattern = (i: number) => ({
  id: 101 + i, scope: 'global', network_id: null, podcast_id: null, podcast_name: null, dai_platform: null, text_template: textFor(i),
  intro_variants: '[]', outro_variants: '[]', sponsor: SPONSORS[i], confirmation_count: 5, false_positive_count: 0,
  last_matched_at: '2026-10-01T00:00:00Z', created_at: '2026-09-01T00:00:00Z', created_from_episode_id: null, is_active: true,
  can_split: false, disabled_at: null, disabled_reason: null, created_by: 'auto', source: 'local', category: 'sponsor', trust: 'active',
});
const PREVIEW = {
  ready: [101, 102, 103, 104], ready_count: 4, warning_count: 0, rejected_count: 0, pattern_count: 4, omitted_count: 0,
  omitted_reasons: { disabled: 0, unused: 0, submitted: 0 }, warnings: [], rejected: [],
  tiers: [101, 102, 103, 104].map((id) => ({ id, allowed: ['all'], narrowest: 'all' })),
  submissions: [0, 1, 2, 3].map((i) => ({
    id: 101 + i, tier: 'all', base: { sponsor: SPONSORS[i], aliases: [] },
    body: { text_template: textFor(i), sponsor: SPONSORS[i], category: 'sponsor', source_language: 'en', tier: 'all' },
  })),
  dedupe: [101, 102, 103, 104].map((id) => ({ id, band: 'new', communityId: null, similarity: null })),
};
const selection = (over: Record<string, unknown> = {}) => ({
  state: 'running', reason: null, error: null, totalPatterns: 240, patternsDone: 73, totalBatches: 5, batchesDone: 1,
  currentBatch: 2, currentRunId: 6, runIds: [5, 6], startedAt: '2026-12-01T00:00:00Z', finishedAt: null, ...over,
});
const cleanupStatus = (over: Record<string, unknown>) => ({
  enabled: false, cron: '0 4 * * 0', batchSize: 25, unusedDays: 90, autoApplyNew: false, provider: '', model: '', modelMissing: false,
  lastRun: null, lastError: null, lastSummary: null, pending: { total: 0, byKind: {} }, sponsorPending: { total: 0, byKind: {} }, ...over,
});

interface Mock { cleanup?: Record<string, unknown>; hold?: boolean; held?: { count: number; until: string } | null }

async function mockApi(page: Page, mock: Mock) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/settings') body = { llmEnabled: true };
    else if (p === '/settings/community-sync' || p === '/community-patterns/sync-status') body = SYNC;
    else if (p === '/community-patterns/sync') body = { started: true };
    else if (p === '/system/status') {
      body = { status: 'ok', patternServer: mock.hold ? { holdUntil: HOLD_UNTIL, holdSince: '2026-12-01T00:00:00Z' } : null };
    } else if (p === '/patterns') body = { patterns: [0, 1, 2, 3].map(pattern) };
    else if (p === '/patterns/stats') {
      body = { total: 4, active: 4, inactive: 0, by_scope: { global: 4 }, no_sponsor: 0, never_matched: 0, stale_count: 0,
        high_false_positive_count: 0, stale_patterns: [], no_sponsor_patterns: [], high_false_positive_patterns: [] };
    } else if (p === '/patterns/preview-export') body = PREVIEW;
    else if (p === '/patterns/cleanup/run') body = { runId: 5, batches: 5 };
    else if (p === '/patterns/cleanup') body = cleanupStatus(mock.cleanup ?? { inProgress: false, selection: null });
    else if (p === '/community-patterns/submit') {
      body = {
        items: [
          { id: 101, outboxId: 11, outcome: 'queued' }, { id: 102, outboxId: 12, outcome: 'queued' },
          { id: 103, outboxId: null, outcome: 'refused', reasons: ['The text is too short to share.'] },
        ],
        held: mock.held ?? null,
      };
    } else if (p === '/community-patterns/outbox') {
      body = { items: [11, 12].map((id) => ({ id, kind: 'submit', patternId: id + 90, status: 'pending', result: null, lastError: 'rate_limited', nextAttemptAt: HOLD_UNTIL })) };
    }
    body ??= sharedStub(p) ?? {};
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

async function openReview(page: Page) {
  await page.goto('patterns');
  await page.getByRole('button', { name: /^Export/ }).locator('visible=true').first().click();
  const dialog = page.getByRole('dialog', { name: 'Export patterns' });
  await dialog.getByRole('radio', { name: /Check readiness/ }).check({ force: true });
  await dialog.getByRole('button', { name: 'Check readiness' }).click();
  await dialog.getByRole('button', { name: 'Submit to AdSieve' }).click();
  await dialog.getByRole('region', { name: 'Pattern 101' }).waitFor({ timeout: 20_000 });
  return dialog;
}

const noOverflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

for (const width of WIDTHS) {
  for (const scheme of ['light', 'dark'] as const) {
    test.describe(`cleanup batches and hold ${width} ${scheme}`, () => {
      const coarse = width <= 768;
      test.use({ viewport: { width, height: 900 }, hasTouch: coarse, isMobile: coarse, colorScheme: scheme });
      test.beforeEach(({}, info) => {
        test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
      });
      const shot = (page: Page, name: string) => shoot(page, `${name}-${width}-${scheme}`, 'batch-cleanup-hold-send');

      test('cleanup progress mid-selection', async ({ page }) => {
        await mockApi(page, { cleanup: { inProgress: true, selection: selection() } });
        // A selection already running when the step opens is picked up without a click, as after a reload.
        const dialog = await openReview(page);
        const line = dialog.getByText('Batch 2 of 5, 73 of 240 patterns');
        await expect(line).toBeVisible({ timeout: 20_000 });
        expect(await noOverflow(page)).toBe(true);
        await line.scrollIntoViewIfNeeded();
        await shot(page, 'cleanup-progress');
      });

      test('cleanup stopped with a reason', async ({ page }) => {
        await mockApi(page, { cleanup: { inProgress: false, selection: selection({ state: 'stopped', reason: 'lock_timeout', patternsDone: 100, batchesDone: 2 }) } });
        const dialog = await openReview(page);
        await dialog.getByRole('button', { name: /^(Review with cleanup first|Cleanup first)$/ }).click();
        const alert = dialog.getByText('Cleanup stopped. Another cleanup run was in the way. What was cleaned before is kept.');
        await expect(alert).toBeVisible({ timeout: 20_000 });
        expect(await noOverflow(page)).toBe(true);
        await alert.scrollIntoViewIfNeeded();
        await shot(page, 'cleanup-stopped');
      });

      test('Send is enabled during a hold and the result says it is queued', async ({ page }) => {
        await mockApi(page, { hold: true, held: { count: 2, until: HOLD_UNTIL } });
        const dialog = await openReview(page);
        const notice = dialog.getByText(/Patterns sent now wait in the send queue until the limit resets\./);
        await expect(notice).toBeVisible({ timeout: 20_000 });
        for (const box of await dialog.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }).all()) await box.check();
        const send = dialog.getByRole('button', { name: /^Send \d+ patterns?$/ });
        await expect(send).toBeEnabled();
        const retry = dialog.getByRole('button', { name: 'Retry now' });
        if (coarse) {
          for (const c of [send, retry]) {
            const box = (await c.boundingBox())!;
            console.log(`target ${width} ${await c.innerText()}`, box.width, box.height);
            expect(box.height).toBeGreaterThanOrEqual(44);
          }
        }
        await dialog.getByRole('region', { name: 'Pattern 101' }).scrollIntoViewIfNeeded();
        await page.evaluate(() => document.querySelector('[data-testid="adsieve-review-list"]')?.scrollTo(0, 0));
        await shot(page, 'send-enabled-during-hold');
        await send.click();
        await expect(dialog.getByText(/^2 patterns waiting in the send queue\. They go out after /)).toBeVisible({ timeout: 20_000 });
        await expect(retry).toBeVisible();
        await expect(dialog.getByText('The text is too short to share.')).toBeVisible();
        expect(await noOverflow(page)).toBe(true);
        await shot(page, 'queued-result');
      });
    });
  }
}
