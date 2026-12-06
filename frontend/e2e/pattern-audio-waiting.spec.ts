import { test, expect, type Page, type Route } from '@playwright/test';
import { shoot } from './fixtures/shots';
import { sharedStub, patternStats } from './fixtures/stubs';
import { expectNoHorizontalScroll } from './fixtures/no-scroll';

const WIDTHS = [390, 1440];
const pattern = {
  id: 1, scope: 'global', network_id: null, podcast_id: null, podcast_name: null, dai_platform: null,
  text_template: 'This episode is brought to you by Acme. Visit acme dot com slash show for twenty percent off.',
  intro_variants: '[]', outro_variants: '[]', sponsor: 'Acme', confirmation_count: 5, false_positive_count: 0,
  last_matched_at: null, created_at: '2026-09-01T00:00:00Z', created_from_episode_id: null, is_active: true, can_split: false,
  disabled_at: null, disabled_reason: null, created_by: 'auto', source: 'local', category: 'sponsor', trust: 'trusted',
  cleanup_queued: true, audio: { state: 'none', available: false, matchCount: 0, meanSimilarity: null },
};
const AUDIO = {
  state: 'none', available: false, counts: { matches: 0, rejected: 0, outOfScope: 0 }, addSource: null, waitingForReview: true,
};
const suggestion = (status: string, applied: object | null) => ({
  id: 7, runId: 1, patternId: 1, kind: 'trim', status, confidence: 0.9, reasons: ['Trims the show banter around the ad.'],
  payload: { text: 'This episode is brought to you by Acme.' },
  before: { textTemplate: pattern.text_template, sponsor: 'Acme', category: 'sponsor', introVariants: [], outroVariants: [], isActive: true, disabledReason: null },
  applied, createdAt: '2026-10-05T04:00:00Z', reviewedAt: status === 'pending' ? null : '2026-10-05T04:05:00Z',
  pattern: { id: 1, sponsor: 'Acme', scope: 'global', networkId: null, podcastTitle: null, isActive: true, confirmationCount: 5, falsePositiveCount: 0, lastMatchedAt: null, createdAt: '2026-09-01T00:00:00Z' },
  ...(status === 'approved' ? { fingerprintStored: false, fingerprintSkippedReason: 'fingerprint_failed' } : {}),
});

async function mockApi(page: Page) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    const status = new URL(route.request().url()).searchParams.get('status') ?? 'pending';
    let body: unknown;
    if (p === '/patterns') body = { patterns: [pattern] };
    else if (p === '/patterns/stats') body = patternStats(1);
    else if (p === '/patterns/1/audio') body = AUDIO;
    else if (p === '/patterns/cleanup/suggestions') {
      body = { suggestions: status === 'approved' ? [suggestion('approved', { audioDisabled: true })] : status === 'pending' ? [suggestion('pending', null)] : [] };
    } else if (p === '/patterns/cleanup/suggestions/7/approve') body = suggestion('approved', { audioDisabled: true });
    else if (p === '/settings') body = { llmEnabled: true };
    body ??= sharedStub(p) ?? {};
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

for (const width of WIDTHS) {
  test.describe(`audio waiting and audio-off states ${width}`, () => {
    test.use({ viewport: { width, height: 900 }, hasTouch: width < 768, isMobile: width < 768 });
    test.beforeEach(({}, info) => {
      test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
    });

    test('the audio tab says the pattern waits for its review', async ({ page }) => {
      await mockApi(page);
      await page.goto('patterns');
      await page.getByRole('button', { name: /View pattern 1:/ }).locator('visible=true').first().click();
      const dialog = page.getByRole('dialog', { name: 'Pattern details' });
      await dialog.getByRole('tab', { name: 'Audio' }).click();
      const reason = dialog.getByText('Waiting for its automatic review. Add audio after Pattern Cleanup has reviewed this pattern.');
      await expect(reason).toBeVisible({ timeout: 20_000 });
      await expect(dialog.getByRole('button', { name: 'Add audio to pattern' })).toBeDisabled();
      await expectNoHorizontalScroll(page);
      await shoot(page, `audio-waiting-${width}`, 'queued-badge');
    });

    test('approving a trim whose rebuild failed says the old fingerprint is off, and the card keeps saying it', async ({ page }) => {
      await mockApi(page);
      await page.goto('patterns?tab=cleanup');
      await page.getByRole('button', { name: 'Approve', exact: true }).locator('visible=true').first().click();
      const note = page.getByRole('status').filter({ hasText: 'Undo turns it back on.' });
      await expect(note).toBeVisible({ timeout: 20_000 });
      await expect(note).toContainText("The pattern's audio was not updated. The old audio fingerprint is turned off, so the pattern still matches by its text.");
      await expectNoHorizontalScroll(page);
      await shoot(page, `cleanup-audio-off-notice-${width}`, 'queued-badge');
      await page.getByLabel('Status').selectOption('approved');
      const card = page.getByTestId('cleanup-suggestion-7');
      await expect(card.getByText('The old audio fingerprint is turned off, so the pattern still matches by its text. Undo turns it back on.')).toBeVisible();
      await expect(card.getByRole('button', { name: 'Undo' })).toBeVisible();
      await expectNoHorizontalScroll(page);
      await shoot(page, `cleanup-audio-off-card-${width}`, 'queued-badge');
    });
  });
}
