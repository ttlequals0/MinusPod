import { test, expect, type Page, type Route } from '@playwright/test';
import { settingsFixture } from './fixtures/settings-page';
import { SHOTS, shoot } from './fixtures/shots';
import { sharedStub } from './fixtures/stubs';

const WIDTHS = [320, 390, 768, 1440];

const pattern = {
  id: 1, sponsor: 'Acme', scope: 'podcast', networkId: null, podcastTitle: 'The Daily Tech Show', isActive: true,
  confirmationCount: 5, falsePositiveCount: 0, lastMatchedAt: '2026-10-01T00:00:00Z', createdAt: '2026-09-01T00:00:00Z',
};
const before = {
  textTemplate: 'and we are back after this. This episode is brought to you by Acme, visit acme dot com. Okay so anyway',
  sponsor: 'Acme', category: 'sponsor', introVariants: [], outroVariants: [], isActive: true, disabledReason: null,
};
const suggestion = (id: number, kind: string, payload: object, status: string, applied: object | null) => ({
  id, runId: 1, patternId: id, kind, status, confidence: 0.86, reasons: ['Trims the show banter around the ad.'],
  payload, before, applied, createdAt: '2026-10-05T04:00:00Z', reviewedAt: status === 'pending' ? null : '2026-10-05T04:05:00Z',
  pattern: { ...pattern, id },
});
const SUGGESTIONS = [
  suggestion(4, 'trim', { text: 'This episode is brought to you by Acme, visit acme dot com.' }, 'approved', { auto: true }),
  suggestion(3, 'split', { pieces: [
    { text: 'Brought to you by Acme.', sponsor: 'Acme', category: 'sponsor' },
    { text: 'Also by Widgetco.', sponsor: 'Widgetco', category: 'sponsor' },
  ] }, 'approved', { auto: true }),
  suggestion(2, 'trim', { text: 'Brought to you by Acme.' }, 'approved', { text: 'Brought to you by Acme.' }),
  suggestion(1, 'trim', { text: 'Brought to you by Acme.' }, 'pending', null),
];

const cleanupStatus = (autoApplyNew: boolean, enabled: boolean) => ({
  enabled, cron: '0 4 * * 0', batchSize: 25, unusedDays: 90, autoApplyNew, provider: '', model: '', modelMissing: false,
  inProgress: false, lastRun: null, lastError: null, lastSummary: null,
  pending: { total: 1, byKind: { trim: 1 } }, sponsorPending: { total: 0, byKind: {} },
});

async function mockApi(page: Page, autoApplyNew: boolean, enabled = true) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    const status = new URL(route.request().url()).searchParams.get('status');
    let body: unknown;
    if (p === '/settings') body = settingsFixture();
    else if (p === '/settings/whisper-models') body = { models: [] };
    else if (p === '/patterns/cleanup') body = cleanupStatus(autoApplyNew, enabled);
    else if (p === '/patterns/cleanup/suggestions') {
      body = { suggestions: SUGGESTIONS.filter((s) => s.status === (status ?? 'pending')) };
    } else if (p === '/models') body = { models: [] };
    body ??= sharedStub(p);
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

const box = async (loc: ReturnType<Page['locator']>) => {
  const b = await loc.boundingBox();
  return b && { w: Math.round(b.width * 10) / 10, h: Math.round(b.height * 10) / 10 };
};

for (const width of WIDTHS) {
  for (const scheme of ['light', 'dark'] as const) {
    test.describe(`auto-apply cleanup ${width} ${scheme}`, () => {
      const phone = width <= 768; // 768 is a tablet: coarse pointer, same 44 px floor
      test.use({ viewport: { width, height: 900 }, hasTouch: phone, isMobile: phone, colorScheme: scheme });
      test.beforeEach(({}, info) => {
        test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
      });

      const states = [
        { name: 'scheduleoff', enabled: false, on: true },
        { name: 'off', enabled: true, on: false },
        { name: 'on', enabled: true, on: true },
      ];
      for (const st of states) {
        test(`settings toggle ${st.name}`, async ({ page }) => {
          await mockApi(page, st.on, st.enabled);
          await page.addInitScript(() => localStorage.setItem('settings-section-pattern-cleanup', 'true'));
          await page.goto('settings#pattern-cleanup-section');
          const sw = page.getByRole('switch', { name: 'Fix new patterns automatically' });
          await sw.scrollIntoViewIfNeeded();
          await expect(sw).toHaveAttribute('aria-checked', String(st.on));
          await expect(sw).toHaveAttribute('aria-disabled', String(!st.enabled));
          await expect(page.locator('#pattern-cleanup-section').getByText('Experimental', { exact: true })).toHaveCount(0);
          await expect(page.getByLabel(/schedule \(cron\)/i)).toHaveCount(st.enabled ? 1 : 0);
          const b = await box(sw);
          if (phone) {
            expect(b!.w).toBeGreaterThanOrEqual(44);
            expect(b!.h).toBeGreaterThanOrEqual(44);
          }
          // The help text sits under the nested switch label, past the parent's indent.
          if (width >= 640) {
            const parentHelp = (await page.getByText(/^Only learned patterns/).boundingBox())!;
            const childHelp = (await page.getByText(/^Patterns learned while an episode/).boundingBox())!;
            expect(childHelp.x).toBeGreaterThan(parentHelp.x);
          }
          expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
          console.log(`toggle ${width} ${scheme} ${st.name}`, JSON.stringify(b), 'coarse', await page.evaluate(() => matchMedia('(pointer: coarse)').matches));
          await page.evaluate(() => window.scrollBy(0, -80));
          await shoot(page, `settings-${st.name}-${width}-${scheme}`, 'auto-apply');
        });
      }

      test('card sits in Detection and patterns, before Experiments', async ({ page }) => {
        test.skip(width !== 320 && width !== 1440, 'context captures at two widths');
        await mockApi(page, false);
        await page.goto('settings');
        await page.getByRole('button', { name: /^Detection/ }).or(page.getByRole('link', { name: /^Detection/ })).first().click();
        const card = page.locator('#pattern-cleanup-section');
        await card.waitFor();
        const y = (loc: ReturnType<Page['locator']>) => loc.evaluate((el) => el.getBoundingClientRect().top + window.scrollY);
        const group = page.getByRole('heading', { name: 'Detection and patterns' });
        const experiments = page.getByRole('heading', { name: 'Experiments' });
        expect(await y(group)).toBeLessThan(await y(card));
        expect(await y(card)).toBeLessThan(await y(experiments));
        await group.evaluate((el) => window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 90, behavior: 'instant' }));
        await shoot(page, `detection-top-${width}-${scheme}`, 'auto-apply');
        await card.evaluate((el) => window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 330, behavior: 'instant' }));
        await shoot(page, `detection-card-${width}-${scheme}`, 'auto-apply');
      });

      test('cleanup history badge', async ({ page }) => {
        await mockApi(page, true);
        await page.goto('patterns?tab=cleanup');
        await page.getByLabel('Status').selectOption('approved');
        const badges = page.getByText('Applied automatically');
        await expect(badges).toHaveCount(2);
        await expect(page.getByRole('button', { name: 'Undo' })).toHaveCount(3);
        await expect(page.getByTestId('cleanup-suggestion-2').getByText('Applied automatically')).toHaveCount(0);
        // Badge stays inside its card and the Undo row does not move below it.
        const card = page.getByTestId('cleanup-suggestion-4');
        const cb = (await card.boundingBox())!;
        const bb = (await badges.first().boundingBox())!;
        const ub = (await card.getByRole('button', { name: 'Undo' }).boundingBox())!;
        expect(bb.x + bb.width).toBeLessThanOrEqual(cb.x + cb.width);
        expect(ub.x + ub.width).toBeLessThanOrEqual(cb.x + cb.width);
        if (phone) expect(ub.height).toBeGreaterThanOrEqual(44);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
        console.log(`badge ${width} ${scheme}`, JSON.stringify({ badge: await box(badges.first()), undo: await box(card.getByRole('button', { name: 'Undo' })) }));
        await card.scrollIntoViewIfNeeded();
        await shoot(page, `history-${width}-${scheme}`, 'auto-apply');
      });
    });
  }
}
