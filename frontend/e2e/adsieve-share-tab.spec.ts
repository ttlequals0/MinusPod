import { test, expect, type Page, type Route } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import path from 'node:path';
import { setTextScale } from './fixtures/text-scale';

// Screenshots are written only when MINUSPOD_SHOTS names a directory.
const SHOTS = process.env.MINUSPOD_SHOTS;

type Scenario = 'ready' | 'warnings' | 'not-ready' | 'paused' | 'rate-limit' | 'submitted' | 'rejected';

const SYNC = (paused: boolean) => ({
  consent: 'contribute', consentPromptMoved: false, enabled: true, serverUrl: 'https://patterns.example.com', frequency: 'daily',
  nextSyncAt: '2999-01-01T00:00:00Z', lastRun: null, lastSuccessAt: null, lastChanged: null, lastError: null, lastSummary: null, cursor: 0,
  categories: ['sponsor'], categoryBreakdown: {}, instanceIdSet: true, publicSubmitterId: null, cryptoReady: true, serverContract: null,
  writesPaused: paused ? { reason: 'version', server: '2', pinned: '1' } : null, running: false,
  communityPatternsMatchingEnabled: true, communitySnapshotsKeep: 3,
});

const pattern = (scenario: Scenario) => ({
  id: 7, scope: 'global', network_id: null, podcast_id: null, podcast_name: null, dai_platform: null,
  text_template: 'This episode is brought to you by Acme. Visit example.com/show for twenty percent off your first order.',
  intro_variants: '[]', outro_variants: '[]', sponsor: 'Acme', confirmation_count: 5, false_positive_count: 0,
  last_matched_at: '2026-10-01T00:00:00Z', created_at: '2026-09-01T00:00:00Z', created_from_episode_id: null, is_active: true,
  can_split: false, disabled_at: null, disabled_reason: null, created_by: 'user', source: 'local', community_id: null, version: 1,
  category: 'sponsor', trust: 'active', community_vote: null, adsieveEditState: 'own', protected_from_sync: 0,
  community_submit_result: scenario === 'submitted' ? 'created' : scenario === 'rejected' ? 'rejected' : null,
  community_submitted_at: scenario === 'submitted' || scenario === 'rejected' ? '2026-11-20T15:30:00Z' : null,
});

const BODY = {
  text_template: 'This episode is brought to you by Acme. Visit example.com/show for twenty percent off your first order.',
  source_language: 'en', sponsor: 'Acme', category: 'sponsor', tier: 'network', network_id: 'example-network', submitted_app_version: '2.104.2',
};

function previewFor(scenario: Scenario) {
  const base = {
    ready: [7], warnings: [] as unknown[], tiers: [{ id: 7, allowed: ['all', 'network', 'show'], narrowest: 'show' }],
    submissions: [{ id: 7, tier: 'show', body: { ...BODY, tier: 'show', show_guid: 'a1b2c3d4-0000-4000-8000-000000000001' } }],
    dedupe: [{ id: 7, band: 'new', communityId: null, similarity: null }], rejected: [] as unknown[], omitted_count: 0,
    omitted_reasons: { disabled: 0, unused: 0, submitted: 0 }, ready_count: 1, warning_count: 0, rejected_count: 0, pattern_count: 1,
  };
  if (scenario === 'warnings') {
    return { ...base, warnings: [{ id: 7, sponsor: 'Acme', warnings: [{ code: 'short', message: 'The text is short, so it may match other ads.' }] }], warning_count: 1 };
  }
  if (scenario === 'not-ready') {
    return { ...base, ready: [], submissions: [], tiers: [], dedupe: [], ready_count: 0, rejected_count: 1,
      rejected: [{ id: 7, sponsor: 'Acme', reasons: ['The text names a URL that is not part of the sponsor read.', 'The text is too close to an existing pattern.'] }] };
  }
  return base;
}

async function mockApi(page: Page, scenario: Scenario) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const req = route.request();
    const p = new URL(req.url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown = {};
    if (p === '/auth/status') body = { passwordSet: true, authenticated: true };
    else if (p === '/settings/community-sync' || p === '/community-patterns/sync-status') body = SYNC(scenario === 'paused');
    else if (p === '/patterns') body = { patterns: [pattern(scenario)] };
    else if (p === '/patterns/7') body = pattern(scenario);
    else if (p === '/patterns/7/audio') body = { state: 'none', available: false, counts: { matches: 0, rejected: 0, outOfScope: 0 } };
    else if (p === '/patterns/preview-export') body = previewFor(scenario);
    else if (p === '/community-patterns/submit') body = { items: [{ id: 7, outboxId: 11, outcome: 'queued' }] };
    else if (p === '/community-patterns/outbox') {
      body = { items: [{ id: 11, kind: 'submit', patternId: 7, status: 'done', result: { result: 'created' }, lastError: null, nextAttemptAt: null }] };
    } else if (p === '/patterns/stats') {
      body = { total: 1, active: 1, inactive: 0, by_scope: { global: 1 }, no_sponsor: 0, never_matched: 0, stale_count: 0,
        high_false_positive_count: 0, stale_patterns: [], no_sponsor_patterns: [], high_false_positive_patterns: [] };
    } else if (p === '/patterns/cleanup') body = { enabled: true, pending: { total: 0, byKind: {} }, sponsorPending: { total: 0, byKind: {} } };
    else if (p === '/patterns/cleanup/suggestions' || p === '/patterns/cleanup/sponsor-suggestions') body = { suggestions: [] };
    else if (p === '/platforms') body = { platforms: [] };
    else if (p === '/networks') body = { networks: [] };
    else if (p === '/sponsors') body = { sponsors: [] };
    else if (p === '/status') body = { currentJob: null, queueLength: 0, queuedEpisodes: [], feedRefreshes: [], lastUpdated: 1 };
    else if (p === '/system/status') {
      body = { patternServer: scenario === 'rate-limit' ? { holdUntil: '2999-01-01T12:00:00Z', holdSince: '2999-01-01T11:00:00Z' } : null };
    }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

async function shoot(page: Page, name: string) {
  if (!SHOTS) return;
  mkdirSync(path.join(SHOTS, 'share-tab'), { recursive: true });
  await page.screenshot({ path: path.join(SHOTS, 'share-tab', `${name}.png`), fullPage: false });
}

async function openShare(page: Page) {
  await page.goto('patterns?id=7');
  const dialog = page.getByRole('dialog', { name: 'Pattern details' });
  await dialog.getByRole('tab', { name: 'Share' }).click();
  return dialog;
}

const CASES = [{ width: 320, scale: 100 }, { width: 390, scale: 100 }, { width: 712, scale: 125 }, { width: 768, scale: 100 },
  { width: 1280, scale: 100 }, { width: 1440, scale: 100 }];
const SCENARIOS: Scenario[] = ['ready', 'warnings', 'not-ready', 'paused', 'rate-limit', 'submitted', 'rejected'];

for (const { width, scale } of CASES) {
  test.describe(`Share tab at ${width} px, text ${scale}%`, () => {
    test.use({ viewport: { width, height: 900 }, hasTouch: width < 1280 });

    for (const scenario of SCENARIOS) {
      test(`${scenario} state fits and its controls are reachable`, async ({ page }, info) => {
        test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
        await setTextScale(page, scale);
        await mockApi(page, scenario);
        const dialog = await openShare(page);
        const panel = dialog.getByTestId('adsieve-share-panel');
        await expect(panel).toBeVisible();
        const send = dialog.getByRole('button', { name: 'Send to AdSieve' });
        if (scenario === 'submitted' || scenario === 'rejected') {
          await expect(dialog.getByText(scenario === 'submitted' ? 'Submitted' : 'Rejected by AdSieve', { exact: true })).toBeVisible();
          if (scenario === 'submitted') await expect(send).toHaveCount(0);
        } else if (scenario === 'not-ready') {
          await expect(dialog.getByText('Not ready')).toBeVisible();
          await expect(send).toHaveCount(0);
        } else {
          await expect(send).toBeVisible();
          if (scenario === 'paused' || scenario === 'rate-limit') await expect(send).toBeDisabled();
          else await expect(send).toBeEnabled();
          if (width < 1280) expect((await send.boundingBox())!.height).toBeGreaterThanOrEqual(44);
        }
        const box = (await dialog.locator('[role="tabpanel"]:visible').boundingBox())!;
        expect(box.x + box.width).toBeLessThanOrEqual(width + 0.5);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
        expect(await panel.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
        await shoot(page, `${scenario}-${width}-${scale}`);
        if (scenario === 'ready') {
          await dialog.getByTestId('adsieve-share-panel').getByRole('button', { name: 'Send to AdSieve' }).scrollIntoViewIfNeeded();
          await send.click();
          await expect(dialog.getByText('Published')).toBeVisible();
          await expect(send).toBeDisabled();
          await shoot(page, `sent-${width}-${scale}`);
        }
      });
    }

    test('unsaved edits disable Send and say why', async ({ page }, info) => {
      test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
      await setTextScale(page, scale);
      await mockApi(page, 'ready');
      await page.goto('patterns?id=7');
      const dialog = page.getByRole('dialog', { name: 'Pattern details' });
      await dialog.getByRole('button', { name: 'Edit' }).click();
      await dialog.getByLabel(/Sponsor/).first().fill('Acme Two');
      await dialog.getByRole('tab', { name: 'Share' }).click();
      await expect(dialog.getByText('Save your changes before sharing.')).toBeVisible();
      await expect(dialog.getByRole('button', { name: 'Send to AdSieve' })).toBeDisabled();
      await shoot(page, `unsaved-${width}-${scale}`);
    });
  });
}
