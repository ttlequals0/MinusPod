import { test, expect, type Locator, type Page, type Route } from '@playwright/test';
import { settingsFixture } from './fixtures/settings-page';
import { setTextScale } from './fixtures/text-scale';
import { shoot as capture } from './fixtures/shots';
import { sharedStub, syncStatus } from './fixtures/stubs';
import { expectSingleRow, wrappedGroups } from './fixtures/single-row';
import { tagVocabulary } from './fixtures/tag-vocabulary';

const TEXT = 'This episode is brought to you by Acme. Visit example.com/show for twenty percent off your first order.';

const pattern = (id: number, over: Record<string, unknown> = {}) => ({
  id, scope: 'global', network_id: null, podcast_id: null, podcast_name: null, dai_platform: null, text_template: TEXT,
  intro_variants: '[]', outro_variants: '[]', sponsor: 'Acme', confirmation_count: 5, false_positive_count: 0,
  last_matched_at: '2026-10-01T00:00:00Z', created_at: '2026-09-01T00:00:00Z', created_from_episode_id: null, is_active: true,
  can_split: true, disabled_at: null, disabled_reason: null, created_by: 'user', source: 'local', community_id: null, version: 1,
  category: 'sponsor', trust: 'active', community_vote: null, adsieveEditState: 'own', protected_from_sync: 0, ...over,
});
const adsieve = (id: number, isProtected: boolean) => pattern(id, {
  created_by: 'auto', source: 'community', community_id: `a1b2c3d4-0000-4000-8000-00000000000${id % 10}`, adsieveEditState: 'unedited',
  protected_from_sync: isProtected ? 1 : 0, can_split: false,
});
const PATTERNS = [pattern(1), pattern(2), adsieve(11, false), adsieve(12, true)];
const PREVIEW = {
  ready: [1, 2], ready_count: 2, warning_count: 0, rejected_count: 0, pattern_count: 2, omitted_count: 0,
  omitted_reasons: { disabled: 0, unused: 0, submitted: 0 }, warnings: [], rejected: [],
  tiers: [1, 2].map((id) => ({ id, allowed: ['all', 'network', 'show'], narrowest: 'show' })),
  submissions: [1, 2].map((id) => ({ id, tier: 'show', body: { text_template: TEXT, sponsor: 'Acme', category: 'sponsor', source_language: 'en', tier: 'show', show_guid: 'a1b2c3d4-0000-4000-8000-000000000001' }, base: { sponsor: 'Acme', aliases: [], tags: [] } })),
  dedupe: [1, 2].map((id) => ({ id, band: 'new', communityId: null, similarity: null })),
};

interface Mock { consent: string | null; paused?: boolean; rateLimit?: boolean; whatsNew?: boolean; settingsPage?: boolean }

async function mockApi(page: Page, { consent, paused = false, rateLimit = false, whatsNew = false, settingsPage = false }: Mock) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const req = route.request();
    const p = new URL(req.url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/settings/community-sync' || p === '/community-patterns/sync-status') {
      body = { ...syncStatus(consent), writesPaused: paused ? { reason: 'version', server: '2', pinned: '1' } : null };
    } else if (p === '/settings') body = { ...settingsFixture(), whatsNewOnUpgrade: { value: true, isDefault: true } };
    else if (p === '/health') body = whatsNew ? { version: '2.104.2' } : {};
    else if (p === '/settings/community-sync/instance-id') body = { instanceId: 'cd'.repeat(32) };
    else if (p === '/community-patterns/snapshots') {
      body = { snapshots: [{ id: 1, takenAt: '2026-11-30T03:00:00Z', patternCount: 1840, cursor: 'm-5' }, { id: 2, takenAt: '2026-11-29T03:00:00Z', patternCount: 1822, cursor: null }] };
    } else if (p === '/patterns') body = { patterns: PATTERNS };
    else if (/^\/patterns\/\d+$/.test(p)) body = PATTERNS.find((x) => `/patterns/${x.id}` === p) ?? PATTERNS[0];
    else if (/\/audio$/.test(p)) body = { state: 'none', available: false, counts: { matches: 0, rejected: 0, outOfScope: 0 } };
    else if (p === '/patterns/stats') {
      body = { total: 4, active: 4, inactive: 0, by_scope: { global: 4 }, no_sponsor: 0, never_matched: 0, stale_count: 0,
        high_false_positive_count: 0, stale_patterns: [], no_sponsor_patterns: [], high_false_positive_patterns: [] };
    } else if (p === '/patterns/preview-export') body = PREVIEW;
    else if (p === '/community-patterns/sync') body = { started: true };
    else if (p === '/community-patterns/submit') body = { items: [{ id: 1, outboxId: 7, outcome: 'queued' }, { id: 2, outboxId: 8, outcome: 'queued' }] };
    else if (p === '/community-patterns/outbox') {
      body = { items: [7, 8].map((id) => ({ id, kind: 'submit', patternId: id - 6, status: 'done', result: { result: 'created' }, lastError: null, nextAttemptAt: null })) };
    } else if (p === '/tags/vocabulary') body = tagVocabulary();
    else if (p === '/system/status') {
      body = { status: 'ok', version: '2.104.2', uptime: 100, feeds: { total: 1 }, episodes: { total: 1, byStatus: {} }, storage: { usedMb: 1, fileCount: 1 },
        settings: { retentionDays: 30, whisperModel: 'small', whisperDevice: 'cpu', baseUrl: '' },
        podping: { listenerEnabled: true, allNodesDown: false, degradedSince: null, nodes: [], check: null },
        patternServer: { mode: 'contribute', reachable: true, checkedAt: '2026-12-03T19:19:00Z', lastSuccessAt: '2026-12-03T19:19:00Z', lastChanged: 193,
          holdUntil: rateLimit ? '2999-01-01T12:00:00Z' : null, holdSince: null, outboxCount: 1, contractCompatible: null, writesPaused: paused } };
    } else if (p === '/changelog') {
      body = { current: '2.104.2', sections: [{ version: '2.104.2', date: '2026-12-03', body: '- A Share button on the Patterns page opens the AdSieve submit flow directly.\n- AdSieve statistics on the Stats page.' }] };
    } else if (p === '/settings/processing-timeouts') {
      body = { softTimeoutSeconds: 3600, hardTimeoutSeconds: 7200, defaults: { softTimeoutSeconds: 3600, hardTimeoutSeconds: 7200 }, limits: { softMin: 300, hardMax: 86400 } };
    } else if (p === '/settings/whisper-models') body = { models: [] };
    else if (p === '/settings/webhooks') body = { webhooks: [] };
    else if (p === '/auth/tokens') body = { tokens: [] };
    else if (p.endsWith('/problems')) body = { count: 0, threshold: 3, problems: [] };
    else body = sharedStub(p, 4);
    // The Settings page needs real shapes, so unmocked routes fail there instead of returning an empty object.
    if (body === undefined && settingsPage) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body ?? {}) });
  });
}

const shoot = (page: Page, name: string) => capture(page, name, 'polish');

const noSideways = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

// Logs wrapped button groups on the open screen and fails on any, so a new screen cannot ship a second line.
async function expectNoWrappedGroups(root: Locator, screen: string) {
  const wrapped = await wrappedGroups(root);
  expect(wrapped, `wrapped button groups on ${screen}`).toEqual([]);
}

const PHONE = (w: number) => w < 640;
const CASES = [
  { width: 320, scale: 100 }, { width: 390, scale: 100 }, { width: 390, scale: 125 }, { width: 640, scale: 100 }, { width: 712, scale: 100 },
  { width: 712, scale: 125 }, { width: 768, scale: 100 }, { width: 1280, scale: 100 }, { width: 1440, scale: 100 },
];

test.describe('expectSingleRow under a layout shift', () => {
  test.use({ viewport: { width: 320, height: 900 }, hasTouch: true });
  test.beforeEach(async ({}, info) => {
    test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
  });

  // A late web font swap re-wraps the centred dialog; reading the buttons one await at a time then saw them at different offsets.
  test('reads both buttons from one frame while the dialog keeps resizing', async ({ page }) => {
    await mockApi(page, { consent: 'contribute' });
    await page.goto('patterns');
    await page.getByRole('button', { name: 'Downvote Acme' }).locator('visible=true').first().click();
    const dialog = page.getByRole('dialog', { name: 'Downvote this pattern?' });
    await expect(dialog).toBeVisible();
    await page.evaluate(() => {
      let big = false;
      const tick = () => { big = !big; document.documentElement.style.fontSize = big ? '140%' : '100%'; (window as unknown as { flap: number }).flap = requestAnimationFrame(tick); };
      tick();
    });
    for (let i = 0; i < 5; i++) {
      await expectSingleRow([dialog.getByRole('button', { name: 'Cancel' }), dialog.getByRole('button', { name: 'Downvote', exact: true })], { label: 'resizing dialog' });
    }
    await page.evaluate(() => { cancelAnimationFrame((window as unknown as { flap: number }).flap); document.documentElement.style.fontSize = '140%'; });
    await shoot(page, 'downvote-wide-320');
  });
});

for (const { width, scale } of CASES) {
  test.describe(`AdSieve button rows at ${width} px, text ${scale}%`, () => {
    test.use({ viewport: { width, height: 900 }, hasTouch: width < 1280 });
    test.beforeEach(async ({}, info) => {
      test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
    });

    test('the Patterns header keeps Import, Export and Share on one line', async ({ page }) => {
      await setTextScale(page, scale);
      await mockApi(page, { consent: 'contribute' });
      await page.goto('patterns');
      const share = page.getByRole('button', { name: 'Share to AdSieve' });
      await expect(share).toBeEnabled();
      const row = share.locator('..');
      await expectSingleRow([page.getByRole('button', { name: 'Import' }), page.getByRole('button', { name: 'Export' }), share],
        { container: row, minFill: PHONE(width) ? 0.97 : undefined, label: 'Patterns header actions' });
      if (process.env.MINUSPOD_LOG_BOXES) {
        const widths = await Promise.all([page.getByRole('button', { name: 'Import' }), page.getByRole('button', { name: 'Export' }), share].map(async (b) => (await b.boundingBox())!.width.toFixed(1)));
        console.log(`HEADER ${width}-${scale} widths=${widths.join(',')} row=${(await row.boundingBox())!.width.toFixed(1)}`);
      }
      expect(await share.innerText()).toBe('Share');
      expect(await share.locator('svg').evaluate((el) => [...el.querySelectorAll('[fill], [stroke]')].concat(el)
        .flatMap((n) => [n.getAttribute('fill'), n.getAttribute('stroke')]).filter((v) => v && v !== 'none' && v !== 'currentColor'))).toEqual([]);
      expect(await noSideways(page)).toBe(true);
      await shoot(page, `patterns-header-${width}-${scale}`);
    });

    test('the card actions stay on one line', async ({ page }) => {
      await setTextScale(page, scale);
      await mockApi(page, { consent: 'contribute' });
      await page.goto('patterns');
      test.skip(width >= 1280, 'the table replaces the cards');
      const card = page.getByRole('button', { name: /^View pattern 11:/ }).locator('visible=true').first().locator('xpath=ancestor::div[contains(@class,"row-span-9")][1]');
      await card.scrollIntoViewIfNeeded();
      await expectSingleRow([card.getByRole('button', { name: /^Protect/ }), card.getByRole('button', { name: 'Upvote Acme' }), card.getByRole('button', { name: 'Downvote Acme' })],
        { label: 'card actions' });
      await shoot(page, `card-${width}-${scale}`);
    });

    test('Unprotect keeps the normal padding wherever it fits with the votes', async ({ page }) => {
      await setTextScale(page, scale);
      await mockApi(page, { consent: 'contribute' });
      await page.goto('patterns');
      test.skip(width >= 1280, 'the table replaces the cards');
      const card = page.getByRole('button', { name: /^View pattern 12:/ }).locator('visible=true').first().locator('xpath=ancestor::div[contains(@class,"row-span-9")][1]');
      await card.scrollIntoViewIfNeeded();
      const unprotect = card.getByRole('button', { name: 'Unprotect' });
      const m = await unprotect.evaluate((el) => {
        const row = el.closest('.flex-wrap')!;
        const probe = document.createElement('span');
        probe.textContent = 'Unprotect';
        probe.style.cssText = 'position:absolute;visibility:hidden;white-space:nowrap';
        el.appendChild(probe);
        const text = probe.getBoundingClientRect().width;
        probe.remove();
        const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
        const votes = Array.from(row.querySelectorAll('button')).filter((b) => b !== el).map((b) => b.getBoundingClientRect());
        const votesWidth = Math.max(...votes.map((v) => v.right)) - Math.min(...votes.map((v) => v.left));
        return { text, rem, pad: parseFloat(getComputedStyle(el).paddingLeft), row: row.getBoundingClientRect().width, votesWidth, gap: parseFloat(getComputedStyle(row).columnGap) };
      });
      const normal = m.rem * 0.75;
      if (m.row >= m.text + 2 * normal + m.gap + m.votesWidth + 0.5) expect(m.pad, `padding with a ${m.row.toFixed(0)} px row`).toBeCloseTo(normal, 1);
    });

    test('the consent prompt buttons stay on one line', async ({ page }) => {
      await setTextScale(page, scale);
      await mockApi(page, { consent: null });
      await page.goto('patterns');
      const dialog = page.getByRole('dialog', { name: 'Use AdSieve patterns?' });
      await expect(dialog).toBeVisible();
      await dialog.getByRole('radio').first().check({ force: true });
      await expectSingleRow([dialog.getByRole('link', { name: 'How AdSieve works' }), dialog.getByRole('button', { name: 'Save choice' })], { label: 'consent prompt buttons' });
      await shoot(page, `consent-${width}-${scale}`);
    });

    test('the Share tab pairs cleanup and Share on one line', async ({ page }) => {
      await setTextScale(page, scale);
      await mockApi(page, { consent: 'contribute' });
      await page.goto('patterns?id=1');
      const dialog = page.getByRole('dialog', { name: 'Pattern details' });
      await dialog.getByRole('tab', { name: 'Share' }).click();
      const send = dialog.getByRole('button', { name: 'Share to AdSieve' });
      await expect(send).toBeEnabled();
      await send.scrollIntoViewIfNeeded();
      const cleanup = dialog.getByRole('button', { name: 'Review with cleanup first' });
      await expectSingleRow([cleanup, send], { container: send.locator('xpath=ancestor::div[contains(@class,"@container")][1]'), minFill: PHONE(width) ? 0.97 : undefined, label: 'Share tab actions' });
      await shoot(page, `share-tab-${width}-${scale}`);
      await expectNoWrappedGroups(dialog.getByTestId('adsieve-share-panel'), 'share tab');
    });

    test('the receive-only explanation keeps its buttons on one line', async ({ page }) => {
      await setTextScale(page, scale);
      await mockApi(page, { consent: 'receive' });
      await page.goto('patterns');
      await page.getByRole('button', { name: 'Share to AdSieve' }).click();
      const dialog = page.getByRole('dialog', { name: 'Share to AdSieve' });
      await expectSingleRow([dialog.getByRole('button', { name: 'Cancel' }), dialog.getByRole('button', { name: 'Open AdSieve settings' })], { label: 'receive-only buttons' });
      await shoot(page, `receive-only-${width}-${scale}`);
    });

    test('Share to AdSieve runs the readiness check and the review shows write holds', async ({ page }) => {
      await setTextScale(page, scale);
      await mockApi(page, { consent: 'contribute', paused: true });
      await page.goto('patterns');
      await page.getByRole('button', { name: 'Share to AdSieve' }).click();
      const dialog = page.getByRole('dialog', { name: 'Export patterns' });
      await expect(dialog.getByText('2', { exact: true }).first()).toBeVisible();
      await expect(dialog.getByRole('button', { name: 'Submit to AdSieve' })).toBeVisible();
      await expectSingleRow([dialog.getByRole('button', { name: 'Back' }), dialog.getByRole('button', { name: 'Close', exact: true }), dialog.getByRole('button', { name: 'Submit to AdSieve' })], { label: 'readiness footer' });
      await shoot(page, `bulk-readiness-${width}-${scale}`);
      await dialog.getByRole('button', { name: 'Submit to AdSieve' }).click();
      await expect(dialog.getByText(/Submitting and voting are paused/)).toBeVisible({ timeout: 20_000 });
      await expect(dialog.getByRole('button', { name: /^Send/ })).toBeDisabled();
      await shoot(page, `bulk-review-${width}-${scale}`);
    });

    test('the review step explains the missing tag warning and its editor keeps one line', async ({ page }) => {
      test.skip(![390, 1280].includes(width) || scale !== 100, 'two widths are enough for the review step');
      await setTextScale(page, scale);
      await mockApi(page, { consent: 'contribute' });
      await page.route('**/api/v1/patterns/preview-export', async (route) => {
        const tags: string[] | undefined = route.request().postDataJSON()?.overrides?.[1]?.sponsor_tags;
        const submissions = PREVIEW.submissions.map((sub) => (sub.id === 1 && tags ? { ...sub, body: { ...sub.body, sponsor_tags: tags } } : sub));
        const warnings = tags ? [] : [{ id: 1, sponsor: 'Acme', warnings: [{ code: 'missing_tag', message: 'add a tag' }] }];
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ...PREVIEW, submissions, warnings, warning_count: warnings.length }) });
      });
      await page.goto('patterns');
      await page.getByRole('button', { name: 'Share to AdSieve' }).click();
      const dialog = page.getByRole('dialog', { name: 'Export patterns' });
      await dialog.getByRole('button', { name: 'Submit to AdSieve' }).click();
      const card = dialog.getByLabel('Pattern 1');
      await expect(card.getByText('add a tag')).toBeVisible();
      await expect(card.getByText(/podcast genre .* or sponsor industry/)).toBeVisible();
      await capture(page, `tag-warning-${width}-${scale}`, 'bulk-v5');
      await card.getByRole('button', { name: 'Edit sponsor and tags' }).click();
      await expect(card.getByLabel('Sponsor', { exact: true })).toHaveValue('Acme');
      const chip = card.getByRole('group', { name: 'Tags' }).getByRole('button', { name: 'business', exact: true });
      await chip.click();
      await expect(chip).toHaveAttribute('aria-pressed', 'true');
      await expect(card.getByText('add a tag')).toHaveCount(0);
      await expectSingleRow([dialog.getByRole('button', { name: 'Back' }), dialog.getByRole('button', { name: /^Send/ })], { label: 'review footer' });
      await expectNoWrappedGroups(dialog.getByTestId('adsieve-review-list'), 'review step');
      expect(await noSideways(page)).toBe(true);
      await card.getByRole('button', { name: 'Close edit' }).evaluate((el) => el.scrollIntoView({ block: 'start' }));
      await capture(page, `tag-editor-${width}-${scale}`, 'bulk-v5');
    });

    test('Settings AdSieve card and its dialogs keep button groups on one line', async ({ page }) => {
      await setTextScale(page, scale);
      await mockApi(page, { consent: 'contribute', settingsPage: true });
      await page.goto('settings#adsieve');
      const toggle = page.getByRole('button', { name: /^AdSieve \(Beta\)/ });
      if ((await toggle.getAttribute('aria-expanded')) === 'false') await toggle.click();
      const url = page.getByLabel('Server URL');
      await expect(url).toBeVisible();
      await url.scrollIntoViewIfNeeded();
      await url.fill('https://patterns.example.org');
      await expectSingleRow([url, page.getByRole('button', { name: 'Save URL' })], { label: 'server URL and Save' });
      await shoot(page, `settings-url-${width}-${scale}`);
      await expectNoWrappedGroups(page.locator('#adsieve'), 'settings AdSieve card');
      await page.getByRole('button', { name: 'Save URL' }).click();
      const confirm = page.getByRole('dialog', { name: 'Change the AdSieve server?' });
      await expect(confirm).toBeVisible();
      await expectSingleRow([confirm.getByRole('button', { name: 'Cancel' }), confirm.getByRole('button', { name: 'Change server' })], { label: 'server change confirmation' });
      await shoot(page, `settings-confirm-${width}-${scale}`);
    });

    test('the rest of the Settings card keeps its controls on one line', async ({ page }) => {
      await setTextScale(page, scale);
      await mockApi(page, { consent: 'contribute', settingsPage: true });
      await page.goto('settings#adsieve');
      const toggle = page.getByRole('button', { name: /^AdSieve \(Beta\)/ });
      if ((await toggle.getAttribute('aria-expanded')) === 'false') await toggle.click();
      const card = page.locator('#adsieve');
      const saveCategories = card.getByRole('button', { name: 'Save categories' });
      await saveCategories.scrollIntoViewIfNeeded();
      await card.getByRole('checkbox').first().click();
      await shoot(page, `settings-sync-${width}-${scale}`);
      await expectNoWrappedGroups(card, 'settings sync and categories');
      await card.getByRole('button', { name: 'Show', exact: true }).click();
      const hide = card.getByRole('button', { name: 'Hide', exact: true });
      await hide.scrollIntoViewIfNeeded();
      await expectNoWrappedGroups(card, 'settings instance ID');
      await shoot(page, `settings-id-${width}-${scale}`);
      await card.getByRole('button', { name: /^Restore the snapshot/ }).first().click();
      const restore = page.getByRole('dialog', { name: 'Restore this snapshot?' });
      await expectSingleRow([restore.getByRole('button', { name: 'Cancel' }), restore.getByRole('button', { name: 'Restore', exact: true })], { label: 'restore confirmation' });
      await shoot(page, `settings-restore-${width}-${scale}`);
      await restore.getByRole('button', { name: 'Cancel' }).click();
      await card.getByRole('button', { name: 'Remove all AdSieve patterns' }).click();
      const removeAll = card.getByRole('button', { name: 'Remove all patterns' });
      await removeAll.scrollIntoViewIfNeeded();
      await expectSingleRow([removeAll, card.getByRole('button', { name: 'Cancel' })], { label: 'remove all confirmation' });
      await shoot(page, `settings-remove-${width}-${scale}`);
      await expectNoWrappedGroups(card, 'settings AdSieve card');
    });

    test('the export dialog steps keep their buttons on one line', async ({ page }) => {
      await setTextScale(page, scale);
      await mockApi(page, { consent: 'contribute' });
      await page.goto('patterns');
      await page.getByRole('button', { name: 'Export', exact: true }).click();
      const dialog = page.getByRole('dialog', { name: 'Export patterns' });
      await dialog.getByRole('radio', { name: /Check readiness/ }).check({ force: true });
      await expectSingleRow([dialog.getByRole('button', { name: 'Cancel' }), dialog.getByRole('button', { name: 'Check readiness', exact: true })], { label: 'export select footer' });
      await shoot(page, `export-select-${width}-${scale}`);
      await dialog.getByRole('button', { name: 'Check readiness', exact: true }).click();
      await dialog.getByRole('button', { name: 'Submit to AdSieve' }).click();
      const send = dialog.getByRole('button', { name: /^Send/ });
      await expect(send).toBeVisible({ timeout: 20_000 });
      await expectSingleRow([dialog.getByRole('button', { name: 'Back' }), send], { label: 'review footer' });
      await expectNoWrappedGroups(dialog, 'export review step');
      await shoot(page, `export-review-${width}-${scale}`);
    });

    test('the downvote dialog keeps its buttons on one line', async ({ page }) => {
      await setTextScale(page, scale);
      await mockApi(page, { consent: 'contribute' });
      await page.goto('patterns');
      await page.getByRole('button', { name: 'Downvote Acme' }).locator('visible=true').first().click();
      const dialog = page.getByRole('dialog', { name: 'Downvote this pattern?' });
      await expectSingleRow([dialog.getByRole('button', { name: 'Cancel' }), dialog.getByRole('button', { name: 'Downvote', exact: true })], { label: 'downvote dialog buttons' });
      await shoot(page, `downvote-${width}-${scale}`);
    });

    test('System health and Stats keep their rows tidy', async ({ page }) => {
      await setTextScale(page, scale);
      await mockApi(page, { consent: 'contribute', settingsPage: true });
      await page.goto('settings');
      const panel = page.getByRole('button', { name: /system health/i });
      await panel.scrollIntoViewIfNeeded();
      if ((await panel.getAttribute('aria-expanded')) !== 'true') await panel.click();
      const details = page.getByRole('button', { name: 'AdSieve details' });
      await details.click();
      await details.scrollIntoViewIfNeeded();
      await expectNoWrappedGroups(page.locator('#adsieve-details').locator('..'), 'system health AdSieve row');
      await shoot(page, `health-${width}-${scale}`);
    });

    test('What is new keeps its footer on one line', async ({ page }) => {
      await setTextScale(page, scale);
      await mockApi(page, { consent: 'contribute', whatsNew: true });
      await page.goto('patterns');
      const dialog = page.getByRole('dialog', { name: /What's new/ });
      await expect(dialog).toBeVisible();
      await expectSingleRow([dialog.getByRole('link', { name: 'Release notes' }), dialog.getByRole('button', { name: 'Close', exact: true })], { label: 'what is new footer' });
      await shoot(page, `whats-new-${width}-${scale}`);
    });
  });
}
