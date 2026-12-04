import { test, expect, type Page, type Route } from '@playwright/test';
import { setTextScale } from './fixtures/text-scale';
import { shoot } from './fixtures/shots';
import { expectSingleRow } from './fixtures/single-row';
import { sharedStub, syncStatus } from './fixtures/stubs';
import { tagVocabulary } from './fixtures/tag-vocabulary';

type Scenario = 'ready' | 'warnings' | 'tag-warning' | 'not-ready' | 'paused' | 'rate-limit' | 'submitted' | 'rejected' | 'fixable' | 'local-feed';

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
  source_language: 'en', sponsor: 'Acme', sponsor_aliases: ['Acme Inc', 'ACME'], category: 'sponsor', tier: 'network', network_id: 'example-network', submitted_app_version: '2.104.2',
};

function previewFor(scenario: Scenario, tags?: string[]) {
  const base = {
    ready: [7], warnings: [] as unknown[], tiers: [{ id: 7, allowed: ['all', 'network', 'show'], narrowest: 'show' }],
    submissions: [{ id: 7, tier: 'show', body: { ...BODY, network_id: undefined, tier: 'show', show_guid: 'a1b2c3d4-0000-4000-8000-000000000001' },
      base: { sponsor: 'Acme', aliases: ['Acme Inc', 'ACME'], tags: [] } }],
    dedupe: [{ id: 7, band: 'new', communityId: null, similarity: null }], rejected: [] as unknown[], omitted_count: 0,
    omitted_reasons: { disabled: 0, unused: 0, submitted: 0 }, ready_count: 1, warning_count: 0, rejected_count: 0, pattern_count: 1,
  };
  if (scenario === 'warnings') {
    return { ...base, warnings: [{ id: 7, sponsor: 'Acme', warnings: [{ code: 'short', message: 'The text is short, so it may match other ads.' }] }], warning_count: 1 };
  }
  if (scenario === 'tag-warning' && tags?.length) {
    const [sub] = base.submissions;
    return { ...base, submissions: [{ ...sub, body: { ...sub.body, sponsor_tags: tags } }] };
  }
  if (scenario === 'tag-warning') {
    return { ...base, warnings: [{ id: 7, sponsor: 'Acme', warnings: [{ code: 'missing_tag', message: 'add a tag' }] }], warning_count: 1 };
  }
  if (scenario === 'not-ready') {
    return { ...base, ready: [], submissions: [], tiers: [], dedupe: [], ready_count: 0, rejected_count: 1,
      rejected: [{ id: 7, sponsor: 'Acme', code: 'tier', reasons: ['The text names a URL that is not part of the sponsor read.', 'The text is too close to an existing pattern.'] }] };
  }
  if (scenario === 'local-feed') {
    return { ...base, ready: [], submissions: [], tiers: [], dedupe: [], ready_count: 0, rejected_count: 1,
      rejected: [{ id: 7, sponsor: 'Acme', code: 'local_feed', reasons: ['This pattern comes from a local feed, which is not shared.'] }] };
  }
  if (scenario === 'fixable' && !tags?.length) {
    return { ...base, ready: [], submissions: [], tiers: [], dedupe: [], ready_count: 0, rejected_count: 1,
      rejected: [{ id: 7, sponsor: 'Acme', code: 'invalid', reasons: ['The sponsor name is not in the text.'] }] };
  }
  return base;
}

async function mockApi(page: Page, scenario: Scenario) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const req = route.request();
    const p = new URL(req.url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown = {};
    if (p === '/settings/community-sync' || p === '/community-patterns/sync-status') body = syncStatus('contribute', { writesPaused: scenario === 'paused' ? { reason: 'version', server: '2', pinned: '1' } : null });
    else if (p === '/patterns') body = { patterns: [pattern(scenario)] };
    else if (p === '/patterns/7') body = pattern(scenario);
    else if (p === '/patterns/7/audio') body = { state: 'none', available: false, counts: { matches: 0, rejected: 0, outOfScope: 0 } };
    else if (p === '/patterns/preview-export') body = previewFor(scenario, req.postDataJSON()?.overrides?.[7]?.sponsor_tags);
    else if (p === '/tags/vocabulary') body = tagVocabulary();
    else if (p === '/community-patterns/submit') body = { items: [{ id: 7, outboxId: 11, outcome: 'queued' }] };
    else if (p === '/community-patterns/outbox') {
      body = { items: [{ id: 11, kind: 'submit', patternId: 7, status: 'done', result: { result: 'created' }, lastError: null, nextAttemptAt: null }] };
    } else if (p === '/system/status') {
      body = { patternServer: scenario === 'rate-limit' ? { holdUntil: '2999-01-01T12:00:00Z', holdSince: '2999-01-01T11:00:00Z' } : null };
    } else body = sharedStub(p, 1) ?? body;
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

async function openShare(page: Page) {
  await page.goto('patterns?id=7');
  const dialog = page.getByRole('dialog', { name: 'Pattern details' });
  await dialog.getByRole('tab', { name: 'Share' }).click();
  // The old tab's underline fades out; capture only after it has.
  const details = dialog.getByRole('tab', { name: 'Details' });
  await expect.poll(() => details.evaluate((el) => getComputedStyle(el).borderBottomColor)).toBe('rgba(0, 0, 0, 0)');
  return dialog;
}

const CASES = [{ width: 320, scale: 100 }, { width: 390, scale: 100 }, { width: 712, scale: 125 }, { width: 768, scale: 100 },
  { width: 1280, scale: 100 }, { width: 1440, scale: 100 }];
const SCENARIOS: Scenario[] = ['ready', 'warnings', 'tag-warning', 'not-ready', 'local-feed', 'paused', 'rate-limit', 'submitted', 'rejected'];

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
        const send = dialog.getByRole('button', { name: 'Share to AdSieve' });
        if (scenario === 'submitted' || scenario === 'rejected') {
          await expect(dialog.getByText(scenario === 'submitted' ? 'Submitted' : 'Rejected by AdSieve', { exact: true })).toBeVisible();
          if (scenario === 'submitted') {
            await expect(send).toHaveCount(0);
            await expect(dialog.getByText('Sent ', { exact: false })).toBeVisible();
          } else {
            const cleanup = dialog.getByRole('button', { name: /cleanup first/i });
            await expect(send).toBeVisible();
            await expect(send).toBeEnabled();
            await expectSingleRow([cleanup, send], { container: panel, label: 'Share tab actions after a rejection' });
          }
        } else if (scenario === 'not-ready' || scenario === 'local-feed') {
          await expect(dialog.getByText('Not ready')).toBeVisible();
          await expect(send).toHaveCount(0);
          await expect(dialog.getByRole('button', { name: 'Edit sponsor and tags' })).toHaveCount(0);
        } else {
          await expect(send).toBeVisible();
          await expect(send).toHaveText('Share');
          await expect(send).toHaveAttribute('title', 'Share to AdSieve');
          await expect(send.locator('svg')).toHaveCount(1);
          const cleanup = dialog.getByRole('button', { name: /cleanup first/i });
          await expect(cleanup).toBeVisible();
          await expectSingleRow([cleanup, send], { container: panel, label: 'Share tab actions' });
          if (scenario === 'paused' || scenario === 'rate-limit') await expect(send).toBeDisabled();
          else await expect(send).toBeEnabled();
          if (width < 1280) expect((await send.boundingBox())!.height).toBeGreaterThanOrEqual(44);
        }
        const footer = dialog.locator('button', { hasText: /^Close$/ });
        await expect(footer).toHaveCount(1);
        for (const name of ['Split', 'Delete', 'Edit']) await expect(dialog.getByRole('button', { name, exact: true })).toHaveCount(0);
        await expect(dialog.getByText('No reliable ad boundary found.')).toHaveCount(0);
        if (scenario === 'tag-warning') {
          await expect(dialog.getByText('add a tag')).toBeVisible();
          const help = dialog.getByText(/podcast genre .* or sponsor industry/);
          await expect(help).toBeVisible();
          expect(await help.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
          await expect(dialog.getByLabel('What will be sent').locator('dt', { hasText: 'Tags' })).toHaveCount(0);
        }
        if (scenario === 'ready' || scenario === 'warnings' || scenario === 'tag-warning') {
          const list = dialog.getByLabel('What will be sent');
          await expect(list.getByText('Sponsor', { exact: true }).last()).toBeVisible();
          await expect(list.locator('dt', { hasText: 'Tier' })).toBeVisible();
          await expect(list.locator('dt', { hasText: 'Show ID' })).toBeVisible();
        }
        const box = (await dialog.locator('[role="tabpanel"]:visible').boundingBox())!;
        expect(box.x + box.width).toBeLessThanOrEqual(width + 0.5);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
        expect(await panel.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
        await shoot(page, `${scenario}-${width}-${scale}`, 'share-tab-v5');
        if (scenario === 'local-feed') await shoot(page, `share-local-feed-${width}-${scale}`, 'pass5');
        if (scenario === 'ready') {
          await send.scrollIntoViewIfNeeded();
          await send.click();
          await expect(dialog.getByText('Published')).toBeVisible();
          await expect(send).toHaveCount(0);
          await expect(dialog.getByLabel('What was sent')).toBeVisible();
          await shoot(page, `sent-${width}-${scale}`, 'share-tab-v5');
        }
      });
    }

    test('the editor offers the tag list, re-checks a chosen tag and sends it', async ({ page }, info) => {
      test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
      await setTextScale(page, scale);
      await mockApi(page, 'tag-warning');
      const submits: unknown[] = [];
      await page.route('**/api/v1/community-patterns/submit', async (route) => {
        submits.push(route.request().postDataJSON());
        await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items: [{ id: 7, outboxId: 11, outcome: 'queued' }] }) });
      });
      const dialog = await openShare(page);
      const panel = dialog.getByTestId('adsieve-share-panel');
      const toggle = dialog.getByRole('button', { name: 'Edit sponsor and tags' });
      await expect(toggle).toBeVisible();
      await expectSingleRow([toggle], { container: panel, label: 'Edit toggle' });
      await toggle.click();
      await expect(dialog.getByLabel('Sponsor', { exact: true })).toHaveValue('Acme');
      await expect(dialog.getByLabel('Aliases')).toHaveValue('Acme Inc, ACME');
      const tags = dialog.getByRole('group', { name: 'Tags' });
      await expect(tags.getByRole('group', { name: 'Podcast genre' })).toBeVisible();
      await expect(tags.getByRole('group', { name: 'Sponsor industry' })).toBeVisible();
      await expect(tags.getByRole('button')).toHaveCount(49);
      const chip = tags.getByRole('button', { name: 'business', exact: true });
      await expect(chip).toHaveAttribute('aria-pressed', 'false');
      await expect(chip).toHaveAttribute('title', /Business/);
      await chip.click();
      await expect(chip).toHaveAttribute('aria-pressed', 'true');
      const list = dialog.getByLabel('What will be sent');
      await expect(list.locator('dt', { hasText: 'Tags' })).toBeVisible();
      await expect(dialog.getByText('add a tag')).toHaveCount(0);
      const close = dialog.getByRole('button', { name: 'Close edit' });
      const send = dialog.getByRole('button', { name: 'Share to AdSieve' });
      const cleanup = dialog.getByRole('button', { name: /cleanup first/i });
      await expectSingleRow([close], { container: panel, label: 'Editor toggle' });
      await expectSingleRow([cleanup, send], { container: panel, label: 'Share tab actions' });
      const editorBox = panel.locator('fieldset > div').first();
      const [section, editor] = [(await list.boundingBox())!, (await editorBox.boundingBox())!];
      expect(Math.abs(editor.x - section.x), `editor left edge ${editor.x} vs ${section.x}`).toBeLessThanOrEqual(1);
      expect(Math.abs(editor.x + editor.width - (section.x + section.width)), 'editor right edge').toBeLessThanOrEqual(1);
      if (width < 1280) {
        const heights = [(await close.boundingBox())!.height, (await send.boundingBox())!.height];
        for (const h of heights) expect(h).toBeGreaterThanOrEqual(44);
        const chipHeights = await tags.getByRole('button').evaluateAll((els) => els.map((el) => el.getBoundingClientRect().height));
        expect(Math.min(...chipHeights), 'chip height').toBeGreaterThanOrEqual(44);
      }
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
      expect(await panel.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
      await close.evaluate((el) => el.scrollIntoView({ block: 'start' }));
      await shoot(page, `tag-editor-${width}-${scale}`, 'share-tab-v5');
      await cleanup.scrollIntoViewIfNeeded();
      await shoot(page, `tag-editor-bottom-${width}-${scale}`, 'share-tab-v5');
      await expect(send).toBeEnabled();
      await send.click();
      await expect(dialog.getByText('Published')).toBeVisible();
      expect(submits).toEqual([{ items: [{ id: 7, tier: 'show', overrides: { sponsor_tags: ['business'] } }] }]);
    });

    test('a not-ready pattern is fixed through the editor', async ({ page }, info) => {
      test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
      await setTextScale(page, scale);
      await mockApi(page, 'fixable');
      const dialog = await openShare(page);
      const panel = dialog.getByTestId('adsieve-share-panel');
      await expect(dialog.getByText('Not ready')).toBeVisible();
      const toggle = dialog.getByRole('button', { name: 'Edit sponsor and tags' });
      await expect(toggle).toBeVisible();
      await expectSingleRow([toggle], { container: panel, label: 'Edit toggle on a not-ready pattern' });
      if (width < 1280) expect((await toggle.boundingBox())!.height).toBeGreaterThanOrEqual(44);
      await shoot(page, `share-not-ready-editable-${width}-${scale}`, 'pass5');
      await toggle.click();
      await expect(dialog.getByLabel('Sponsor', { exact: true })).toHaveValue('Acme');
      await dialog.getByRole('button', { name: 'Close edit' }).evaluate((el) => el.scrollIntoView({ block: 'start' }));
      await shoot(page, `share-not-ready-editor-open-${width}-${scale}`, 'pass5');
      await dialog.getByRole('group', { name: 'Tags' }).getByRole('button', { name: 'business', exact: true }).click();
      await expect(dialog.getByText('Ready', { exact: true })).toBeVisible();
      await expect(dialog.getByText('Not ready')).toHaveCount(0);
      await expect(dialog.getByRole('button', { name: 'Close edit' })).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    });

    test('switching to Share leaves exactly one tab selected', async ({ page }, info) => {
      test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
      await setTextScale(page, scale);
      await mockApi(page, 'local-feed');
      await page.goto('patterns?id=7');
      const dialog = page.getByRole('dialog', { name: 'Pattern details' });
      const tabs = dialog.getByRole('tab');
      const expectOneActive = async (name: string) => {
        await expect(dialog.getByRole('tab', { selected: true })).toHaveCount(1);
        await expect(dialog.getByRole('tab', { name, selected: true })).toHaveCount(1);
        const styled = await tabs.evaluateAll((els) => els.filter((el) => el.classList.contains('border-primary')).map((el) => el.textContent));
        expect(styled, 'tabs with the active underline style').toEqual([name]);
        // The underline fades over the colour transition; wait it out so a capture never shows both.
        await expect.poll(() => tabs.evaluateAll((els) => els.filter((el) => getComputedStyle(el).borderBottomColor !== 'rgba(0, 0, 0, 0)').map((el) => el.textContent)),
          { message: 'tabs drawing an underline' }).toEqual([name]);
      };
      await expectOneActive('Details');
      await dialog.getByRole('tab', { name: 'Share' }).click();
      await expectOneActive('Share');
      await page.mouse.move(0, 0);
      await shoot(page, `tabs-${width}-${scale}`, 'pass5');
      await dialog.getByRole('tab', { name: 'Share' }).press('Home');
      await expectOneActive('Details');
      await dialog.getByRole('tab', { name: 'Details' }).press('End');
      await expectOneActive('Share');
    });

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
      await expect(dialog.getByRole('button', { name: 'Share to AdSieve' })).toBeDisabled();
      await shoot(page, `unsaved-${width}-${scale}`, 'share-tab-v5');
    });
  });
}
