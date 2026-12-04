import { test, expect, type Page, type Route } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import path from 'node:path';
import { setTextScale } from './fixtures/text-scale';

// Screenshots are written only when MINUSPOD_SHOTS names a directory.
const SHOTS = process.env.MINUSPOD_SHOTS;

const sync = (consent: string | null) => ({
  consent, consentPromptMoved: false, enabled: consent === 'receive' || consent === 'contribute', serverUrl: 'https://patterns.example.com',
  frequency: 'daily', nextSyncAt: '2999-01-01T00:00:00Z', lastRun: null, lastSuccessAt: null, lastChanged: null, lastError: null,
  lastSummary: null, cursor: 0, categories: ['sponsor'], categoryBreakdown: {}, instanceIdSet: true, publicSubmitterId: null,
  cryptoReady: true, serverContract: null, writesPaused: null, running: false, communityPatternsMatchingEnabled: true, communitySnapshotsKeep: 3,
});
const local = (id: number) => ({
  id, scope: 'global', network_id: null, podcast_id: null, podcast_name: null, dai_platform: null,
  text_template: 'This episode is brought to you by Acme. Visit example.com/show for twenty percent off.',
  intro_variants: '[]', outro_variants: '[]', sponsor: 'Acme', confirmation_count: 5, false_positive_count: 0,
  last_matched_at: '2026-10-01T00:00:00Z', created_at: '2026-09-01T00:00:00Z', created_from_episode_id: null,
  is_active: true, can_split: false, disabled_at: null, disabled_reason: null, created_by: 'user', source: 'local',
  community_id: null, version: 1, category: 'sponsor', trust: 'active', community_vote: null, adsieveEditState: 'own', protected_from_sync: 0,
});

async function mockApi(page: Page, consent: string | null) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown = {};
    if (p === '/auth/status') body = { passwordSet: true, authenticated: true };
    else if (p === '/settings/community-sync' || p === '/community-patterns/sync-status') body = sync(consent);
    else if (p === '/patterns') body = { patterns: [local(1), local(2)] };
    else if (p === '/patterns/preview-export') {
      body = { ready: [1, 2], ready_count: 2, warning_count: 0, rejected_count: 0, pattern_count: 2, omitted_count: 0,
        omitted_reasons: { disabled: 0, unused: 0, submitted: 0 }, warnings: [], rejected: [],
        tiers: [1, 2].map((id) => ({ id, allowed: ['show'], narrowest: 'show' })), submissions: [], dedupe: [] };
    } else if (p === '/patterns/stats') {
      body = { total: 2, active: 2, inactive: 0, by_scope: { global: 2 }, no_sponsor: 0, never_matched: 0, stale_count: 0,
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

async function shoot(page: Page, name: string) {
  if (!SHOTS) return;
  mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: path.join(SHOTS, `${name}.png`), fullPage: false });
}

const CASES: { width: number; scale: number }[] = [
  { width: 320, scale: 100 }, { width: 390, scale: 100 }, { width: 712, scale: 125 }, { width: 768, scale: 100 },
  { width: 1280, scale: 100 }, { width: 1440, scale: 100 },
];

for (const { width, scale } of CASES) {
  test.describe(`Share with AdSieve at ${width} px, text ${scale}%`, () => {
    test.use({ viewport: { width, height: 900 }, hasTouch: width < 1280 });

    test('the header actions fit, targets are 44 px on touch and the dialogs open', async ({ page }, info) => {
      test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
      await setTextScale(page, scale);
      await mockApi(page, 'contribute');
      await page.goto('patterns');
      const share = page.getByRole('button', { name: 'Share with AdSieve' });
      await expect(share).toBeEnabled();
      const row = [page.getByRole('button', { name: 'Import' }), page.getByRole('button', { name: 'Export' }), share];
      const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
      for (const b of row) {
        const box = (await b.boundingBox())!;
        expect(box.x).toBeGreaterThanOrEqual(0);
        expect(box.x + box.width).toBeLessThanOrEqual(width + 0.5);
        if (coarse) expect(box.height).toBeGreaterThanOrEqual(44);
      }
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
      await shoot(page, `button/${width}-${scale}-header`);
      await share.click();
      const dialog = page.getByRole('dialog', { name: 'Export patterns' });
      await expect(dialog.getByRole('button', { name: 'Submit to AdSieve' })).toBeVisible();
      await expect(dialog.getByText('ready', { exact: false }).first()).toBeVisible();
      await shoot(page, `button/${width}-${scale}-contributing`);
    });

    // The not-chosen state is covered in vitest: with no choice the first-run prompt covers the page.
    for (const [consent, name] of [['receive', 'receive']] as const) {
      test(`explains the ${name} state`, async ({ page }, info) => {
        test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
        await setTextScale(page, scale);
        await mockApi(page, consent);
        await page.goto('patterns');
        await page.getByRole('button', { name: 'Share with AdSieve' }).click();
        const dialog = page.getByRole('dialog', { name: 'Share patterns with AdSieve' });
        await expect(dialog).toBeVisible();
        for (const b of [dialog.getByRole('button', { name: 'Cancel' }), dialog.getByRole('button', { name: 'Open AdSieve settings' })]) {
          const box = (await b.boundingBox())!;
          expect(box.x + box.width).toBeLessThanOrEqual(width + 0.5);
          expect(box.x).toBeGreaterThanOrEqual(0);
          if (width < 1280) expect(box.height).toBeGreaterThanOrEqual(44);
        }
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
        await shoot(page, `button/${width}-${scale}-${name}`);
      });
    }
  });
}
