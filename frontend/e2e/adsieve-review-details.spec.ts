import { test, expect, type Page, type Route } from '@playwright/test';
import { expectNoHorizontalScroll } from './fixtures/no-scroll';
import { shoot } from './fixtures/shots';
import { sharedStub } from './fixtures/stubs';

const SYNC = {
  consent: 'contribute', consentPromptMoved: false, enabled: true, serverUrl: 'https://patterns.example.com', frequency: 'daily',
  nextSyncAt: '2999-01-01T00:00:00Z', lastRun: '2026-11-30T03:00:00Z', lastSuccessAt: '2026-11-30T03:00:00Z', lastChanged: 4,
  lastError: null, lastSummary: null, cursor: 5, categories: ['sponsor'], categoryBreakdown: { sponsor: 3 }, instanceIdSet: true,
  publicSubmitterId: 'ab'.repeat(32), cryptoReady: true, serverContract: null, writesPaused: null, running: false,
  communityPatternsMatchingEnabled: true, communitySnapshotsKeep: 3,
};
const TEXT = 'This episode is brought to you by Acme. Go to acme.example slash show and use code SHOW at checkout today.';
const SYNCED_TEXT = 'This episode is brought to you by Acme. Go to acme.example slash show and use the code SHOW at checkout today, and support the show.';
const row = (over: Record<string, unknown>) => ({
  id: 101, audio: { state: 'none', available: false, matchCount: 0, meanSimilarity: null }, scope: 'global', network_id: null, podcast_id: null, podcast_name: null, dai_platform: null, text_template: TEXT,
  intro_variants: '[]', outro_variants: '[]', sponsor: 'Acme', confirmation_count: 5, false_positive_count: 0,
  last_matched_at: '2026-10-01T00:00:00Z', created_at: '2026-09-01T00:00:00Z', created_from_episode_id: null, is_active: true,
  can_split: false, disabled_at: null, disabled_reason: null, created_by: 'auto', source: 'local', category: 'sponsor', trust: 'active',
  ...over,
});
const LOCAL = row({});
const SYNCED = row({ id: 40, source: 'community', community_id: 'cid-example-1', text_template: SYNCED_TEXT, created_by: 'community' });
const PREVIEW = {
  ready: [101], ready_count: 1, warning_count: 0, rejected_count: 0, pattern_count: 1, omitted_count: 0,
  omitted_reasons: { disabled: 0, unused: 0, submitted: 0 }, warnings: [], rejected: [],
  tiers: [{ id: 101, allowed: ['all'], narrowest: 'all' }],
  submissions: [{ id: 101, tier: 'all', base: { sponsor: 'Acme', aliases: [] },
    body: { text_template: TEXT, sponsor: 'Acme', category: 'sponsor', source_language: 'en', tier: 'all' } }],
  dedupe: [{ id: 101, band: 'duplicate', communityId: 'cid-example-1', similarity: 0.973,
    matchPatternId: 40, matchSponsor: 'Acme', matchExcerpt: `${SYNCED_TEXT.slice(0, 117).replace(/\s+\S*$/, '')}...` }],
};
const SUGGESTION = {
  id: 9, runId: 5, patternId: 101, kind: 'trim', status: 'pending', confidence: 0.9, reasons: ['Cut the lead-in'],
  payload: { text: 'Go to acme.example slash show and use code SHOW at checkout today.' },
  before: { textTemplate: TEXT, sponsor: 'Acme' }, applied: null, createdAt: '2026-12-01T00:00:00Z', reviewedAt: null,
};
const DROPPED = [
  { side: 'intro', index: 0, reason: 'too_short' }, { side: 'outro', index: 1, reason: 'duplicate' },
  { side: 'outro', index: 2, reason: 'no_overlap' },
];

async function mockApi(page: Page, state: { suggestion: string; sent: boolean }) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/settings') body = { llmEnabled: true };
    else if (p === '/settings/community-sync' || p === '/community-patterns/sync-status') body = SYNC;
    else if (p === '/community-patterns/sync') body = { started: true };
    else if (p === '/patterns') body = { patterns: [LOCAL, SYNCED] };
    else if (p === '/patterns/40') body = SYNCED;
    else if (p === '/patterns/stats') {
      body = { total: 2, active: 2, inactive: 0, by_scope: { global: 2 }, no_sponsor: 0, never_matched: 0, stale_count: 0,
        high_false_positive_count: 0, stale_patterns: [], no_sponsor_patterns: [], high_false_positive_patterns: [] };
    } else if (p === '/patterns/40/audio') {
      body = { state: 'none', available: false, counts: { matches: 0, rejected: 0, outOfScope: 0 }, addSource: null };
    } else if (p === '/patterns/preview-export') body = PREVIEW;
    else if (p === '/patterns/cleanup/run') body = { runId: 5, batches: 1 };
    else if (p === '/patterns/cleanup') {
      body = { enabled: false, cron: '0 4 * * 0', batchSize: 25, unusedDays: 90, autoApplyNew: false, provider: '', model: '',
        modelMissing: false, lastRun: null, lastError: null, lastSummary: null, inProgress: false, selection: null,
        pending: { total: 0, byKind: {} }, sponsorPending: { total: 0, byKind: {} } };
    } else if (p === '/patterns/cleanup/suggestions') body = { suggestions: state.suggestion === 'pending' ? [SUGGESTION] : [] };
    else if (p === '/patterns/cleanup/suggestions/9/approve') { state.suggestion = 'approved'; body = { ...SUGGESTION, status: 'approved' }; }
    else if (p === '/patterns/cleanup/suggestions/9/undo') { state.suggestion = 'undone'; body = { ...SUGGESTION, status: 'undone' }; }
    else if (p === '/community-patterns/submit') { state.sent = true; body = { items: [{ id: 101, outboxId: 7, outcome: 'queued' }] }; }
    else if (p === '/community-patterns/outbox') {
      body = { items: [{ id: 7, kind: 'submit', patternId: 101, status: 'done', lastError: null, nextAttemptAt: null,
        result: { result: 'variant', dropped_variants: DROPPED } }] };
    }
    body ??= sharedStub(p) ?? {};
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

async function openReview(page: Page) {
  await page.goto('patterns');
  await page.getByRole('button', { name: /^Export/ }).locator('visible=true').first().click();
  const dialog = page.getByRole('dialog', { name: /^(Export patterns|Share to AdSieve)$/ });
  await dialog.getByRole('radio', { name: /Check readiness/ }).check({ force: true });
  await dialog.getByRole('button', { name: 'Check readiness' }).click();
  await dialog.getByRole('button', { name: 'Submit to AdSieve' }).click();
  await dialog.getByRole('region', { name: 'Pattern 101' }).waitFor({ timeout: 20_000 });
  return dialog;
}

const coarse = (page: Page) => page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);

test.describe('review step details', () => {
  test('a duplicate names the AdSieve pattern it matched', async ({ page }) => {
    await mockApi(page, { suggestion: 'pending', sent: false });
    const dialog = await openReview(page);
    const match = dialog.getByTestId('dedupe-match');
    await expect(match).toContainText('Matches Acme, 97% similar');
    await expect(match).toContainText('Go to acme.example slash show and use the code SHOW');
    const view = match.getByRole('button', { name: 'View pattern' });
    await expect(view).toBeVisible();
    if (await coarse(page)) expect((await view.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await expectNoHorizontalScroll(page);
    await shoot(page, `duplicate-named-${page.viewportSize()!.width}`, 'review-details');
    await view.click();
    await expect(page.getByRole('dialog').last()).toContainText('Acme');
  });

  test('dropped variants are listed in the result', async ({ page }) => {
    await mockApi(page, { suggestion: 'pending', sent: false });
    const dialog = await openReview(page);
    await dialog.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }).check();
    await dialog.getByRole('button', { name: 'Send 1 pattern' }).click();
    const dropped = dialog.getByTestId('dropped-variants');
    await expect(dropped).toContainText('3 variants not kept by AdSieve');
    await expect(dropped).toContainText('Intro variant 1: It is too short to match on.');
    await expect(dropped).toContainText('Outro variant 3: It shares no words with the pattern text.');
    await dropped.scrollIntoViewIfNeeded();
    await expectNoHorizontalScroll(page);
    await shoot(page, `dropped-variants-${page.viewportSize()!.width}`, 'review-details');
  });

  test('an approved cleanup suggestion can be undone and the check runs again', async ({ page }) => {
    const state = { suggestion: 'pending', sent: false };
    await mockApi(page, state);
    const dialog = await openReview(page);
    await dialog.getByRole('button', { name: /^(Review with cleanup first|Cleanup first)$/ }).click();
    const card = dialog.getByTestId('cleanup-suggestion-9');
    await card.getByRole('button', { name: 'Approve' }).click();
    const undo = card.getByRole('button', { name: 'Undo' });
    await expect(undo).toBeVisible();
    if (await coarse(page)) expect((await undo.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await expectNoHorizontalScroll(page);
    await shoot(page, `cleanup-undo-${page.viewportSize()!.width}`, 'review-details');
    await undo.click();
    await expect(card).toContainText('Undone');
    await expect(undo).toHaveCount(0);
    expect(state.suggestion).toBe('undone');
    await expect(dialog.getByRole('button', { name: /^(Check again with the new text|Check again)$/ })).toBeEnabled();
  });
});
