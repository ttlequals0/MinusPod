import { test, expect, type Page, type Route } from '@playwright/test';
import { shoot } from './fixtures/shots';
import { sharedStub } from './fixtures/stubs';

const WIDTHS = [320, 390, 768, 1440];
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
// Patterns 0 and 1 may use the show tier; 2 and 3 only the all tier.
const allowed = (i: number) => (i < 2 ? ['show', 'all'] : ['all']);

function previewFor(tiers: Record<string, string>) {
  const ids = [0, 1, 2, 3].map((i) => 101 + i);
  const tier = (id: number) => tiers[String(id)] ?? 'all';
  return {
    ready: ids, ready_count: 4, warning_count: 0, rejected_count: 0, pattern_count: 4, omitted_count: 0,
    omitted_reasons: { disabled: 0, unused: 0, submitted: 0 }, warnings: [], rejected: [],
    tiers: ids.map((id, i) => ({ id, allowed: allowed(i), narrowest: 'all' })),
    submissions: ids.map((id, i) => ({
      id, tier: tier(id), base: { sponsor: SPONSORS[i], aliases: [] },
      body: { text_template: textFor(i), sponsor: SPONSORS[i], category: 'sponsor', source_language: 'en', tier: tier(id) },
    })),
    dedupe: ids.map((id) => ({ id, band: 'new', communityId: null, similarity: null })),
  };
}

async function mockApi(page: Page) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/settings/community-sync' || p === '/community-patterns/sync-status') body = SYNC;
    else if (p === '/community-patterns/sync') body = { started: true };
    else if (p === '/patterns') body = { patterns: [0, 1, 2, 3].map(pattern) };
    else if (p === '/patterns/stats') {
      body = { total: 4, active: 4, inactive: 0, by_scope: { global: 4 }, no_sponsor: 0, never_matched: 0, stale_count: 0,
        high_false_positive_count: 0, stale_patterns: [], no_sponsor_patterns: [], high_false_positive_patterns: [] };
    } else if (p === '/patterns/preview-export') {
      body = previewFor((route.request().postDataJSON()?.tiers ?? {}) as Record<string, string>);
    }
    body ??= sharedStub(p) ?? {};
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

for (const width of WIDTHS) {
  for (const scheme of ['light', 'dark'] as const) {
    test.describe(`bulk tier keeps selection ${width} ${scheme}`, () => {
      const coarse = width <= 768;
      test.use({ viewport: { width, height: 900 }, hasTouch: coarse, isMobile: coarse, colorScheme: scheme });
      test.beforeEach(({}, info) => {
        test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
      });

      test('selected patterns stay selected after Apply', async ({ page }) => {
        await mockApi(page);
        await page.goto('patterns');
        await page.getByRole('button', { name: /^Export/ }).locator('visible=true').first().click();
        const dialog = page.getByRole('dialog', { name: 'Export patterns' });
        await dialog.getByRole('radio', { name: /Check readiness/ }).check({ force: true });
        await dialog.getByRole('button', { name: 'Check readiness' }).click();
        await dialog.getByRole('button', { name: 'Submit to AdSieve' }).click();
        await dialog.getByRole('region', { name: 'Pattern 101' }).waitFor({ timeout: 10_000 });
        const bar = dialog.getByRole('group', { name: 'Bulk actions' });
        await bar.getByRole('button', { name: 'Select all' }).click();
        await expect(bar.getByLabel('4 of 4 selected')).toBeVisible();
        await bar.getByRole('combobox', { name: 'Share all at' }).selectOption('show');
        await bar.getByRole('button', { name: 'Apply' }).click();
        await expect(bar.getByRole('status')).toContainText('Changed 2 patterns. 2 cannot use that tier.');
        // The re-check lands after its debounce; selection must survive it.
        await expect(dialog.getByRole('region', { name: 'Pattern 101' }).getByText('Show', { exact: true }).first()).toBeVisible();
        await page.waitForTimeout(900);
        await expect(bar.getByLabel('4 of 4 selected')).toBeVisible();
        for (const box of await dialog.getByRole('checkbox', { name: 'Send this pattern to AdSieve' }).all()) await expect(box).toBeChecked();
        await expect(bar.getByRole('combobox', { name: 'Share all at' })).toBeFocused();
        await bar.scrollIntoViewIfNeeded();
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
        await shoot(page, `review-after-apply-${width}-${scheme}`, 'bulk-keep-selection');
        if (coarse) {
          for (const c of [bar.getByRole('button', { name: 'Apply' }), bar.getByRole('button', { name: 'Clear selection' })]) {
            expect((await c.boundingBox())!.height).toBeGreaterThanOrEqual(44);
          }
        }
        await bar.getByRole('button', { name: 'Clear selection' }).click();
        await expect(bar.getByLabel('0 of 4 selected')).toBeVisible();
      });
    });
  }
}
