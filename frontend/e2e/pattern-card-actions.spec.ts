import { test, expect, type Page, type Route } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import path from 'node:path';
import { setTextScale } from './fixtures/text-scale';

// Screenshots are written only when MINUSPOD_SHOTS names a directory.
const SHOTS = process.env.MINUSPOD_SHOTS;
const WIDTHS = [600, 640, 700, 712, 740, 768, 820, 900, 1024, 1100];
const SHOT_WIDTHS = [600, 712, 768, 900];

const SYNC = {
  consent: 'contribute', consentPromptMoved: false, enabled: true, serverUrl: 'https://patterns.example.com', frequency: 'daily',
  nextSyncAt: '2999-01-01T00:00:00Z', lastRun: '2026-11-30T03:00:00Z', lastSuccessAt: '2026-11-30T03:00:00Z', lastChanged: 4, lastError: null,
  lastSummary: null, cursor: 5, categories: ['sponsor'], categoryBreakdown: { sponsor: 3 }, instanceIdSet: true,
  publicSubmitterId: 'ab'.repeat(32), cryptoReady: true, serverContract: null, writesPaused: null, running: false,
  communityPatternsMatchingEnabled: true, communitySnapshotsKeep: 3,
};
const pattern = (id: number, vote: 'up' | 'down' | null, isProtected: boolean) => ({
  id, scope: 'global', network_id: null, podcast_id: null, podcast_name: null, dai_platform: null,
  text_template: 'This episode is brought to you by Acme. Visit example.com/show for twenty percent off.',
  intro_variants: '[]', outro_variants: '[]', sponsor: 'Acme', confirmation_count: 5, false_positive_count: 0,
  last_matched_at: '2026-10-01T00:00:00Z', created_at: '2026-09-01T00:00:00Z', created_from_episode_id: null,
  is_active: true, can_split: false, disabled_at: null, disabled_reason: null, created_by: 'auto', source: 'community',
  community_id: `a1b2c3d4-0000-4000-8000-00000000000${id % 10}`, version: 1, category: 'sponsor', trust: 'active',
  community_vote: vote, adsieveEditState: 'unedited', protected_from_sync: isProtected ? 1 : 0,
});
const PATTERNS = [pattern(11, null, false), pattern(12, null, true), pattern(13, 'up', false), pattern(14, null, true)];

async function mockApi(page: Page) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown = {};
    if (p === '/auth/status') body = { passwordSet: true, authenticated: true };
    else if (p === '/settings/community-sync' || p === '/community-patterns/sync-status') body = SYNC;
    else if (p === '/patterns') body = { patterns: PATTERNS };
    else if (p === '/patterns/stats') {
      body = { total: 4, active: 4, inactive: 0, by_scope: { global: 4 }, no_sponsor: 0, never_matched: 0, stale_count: 0,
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

type Box = { x: number; y: number; width: number; height: number };
const overlaps = (a: Box, b: Box) =>
  a.x < b.x + b.width - 0.5 && b.x < a.x + a.width - 0.5 && a.y < b.y + b.height - 0.5 && b.y < a.y + a.height - 0.5;
const inside = (inner: Box, outer: Box) =>
  inner.x >= outer.x - 0.5 && inner.y >= outer.y - 0.5
  && inner.x + inner.width <= outer.x + outer.width + 0.5 && inner.y + inner.height <= outer.y + outer.height + 0.5;

// Card layout is shown below xl (1280 px); at xl the table replaces it, so measure its rows instead.
async function checkActions(page: Page, inset = 0) {
  await page.goto('patterns');
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  // A display cutout narrows the gutters the same way: it shrinks every card without changing the viewport.
  if (inset) await page.addStyleTag({ content: `:root, [data-side-cutout] { --safe-left: ${inset}px !important; --safe-right: ${inset}px !important; }` });
  await page.getByRole('button', { name: 'Upvote Acme' }).locator('visible=true').first().waitFor();
  const tableMode = await page.locator('table').first().isVisible();
  const rows = tableMode ? page.locator('tbody tr') : page.locator('[data-testid^="pattern-card-audio-"]').locator('xpath=ancestor::div[contains(@class,"row-span-9")][1]');
  const count = await rows.count();
  expect(count).toBe(4);
  for (let i = 0; i < count; i++) {
    const card = rows.nth(i);
    const cardBox = (await card.boundingBox())!;
    const protect = card.getByRole('button', { name: /^(Protect|Unprotect)/ });
    const up = card.getByRole('button', { name: 'Upvote Acme' });
    const down = card.getByRole('button', { name: 'Downvote Acme' });
    const boxes = [(await protect.boundingBox())!, (await up.boundingBox())!, (await down.boundingBox())!];
    if (process.env.MINUSPOD_LOG_BOXES) console.log(`BOX ${page.viewportSize()!.width} card=${cardBox.width.toFixed(1)} protect=${boxes[0].width.toFixed(1)}@${boxes[0].x.toFixed(1)} up=${boxes[1].width.toFixed(1)}x${boxes[1].height.toFixed(1)}@${boxes[1].x.toFixed(1)} down=${boxes[2].x.toFixed(1)}`);
    for (const b of boxes) expect(inside(b, cardBox), `button inside card ${i}: ${JSON.stringify([b, cardBox])}`).toBe(true);
    expect(overlaps(boxes[0], boxes[1]), `protect/up overlap in card ${i}: ${JSON.stringify(boxes)}`).toBe(false);
    expect(overlaps(boxes[0], boxes[2]), `protect/down overlap in card ${i}`).toBe(false);
    expect(overlaps(boxes[1], boxes[2]), `up/down overlap in card ${i}`).toBe(false);
    if (coarse) {
      for (const b of [boxes[1], boxes[2]]) {
        expect(b.width, `vote button width in card ${i}`).toBeGreaterThanOrEqual(44);
        expect(b.height, `vote button height in card ${i}`).toBeGreaterThanOrEqual(44);
      }
    }
    if (!tableMode) {
      const expectedName = PATTERNS[i].protected_from_sync ? 'Unprotect' : 'Protect from sync';
      expect(await protect.getAttribute('aria-label'), `accessible name of card ${i}`).toBe(expectedName);
      expect(await protect.getAttribute('title')).toBe(expectedName);
      const gap = await protect.evaluate((el) => parseFloat(getComputedStyle(el.closest('.flex-wrap')!).columnGap));
      const rowWidth = await protect.evaluate((el) => el.closest('.flex-wrap')!.getBoundingClientRect().width);
      const fits = boxes[0].width + gap + (boxes[2].x + boxes[2].width - boxes[1].x) <= rowWidth + 0.5;
      const mid = (b: Box) => b.y + b.height / 2;
      const oneLine = Math.abs(mid(boxes[0]) - mid(boxes[1])) <= 1 && Math.abs(mid(boxes[1]) - mid(boxes[2])) <= 1;
      if (!oneLine) console.log(`WRAP ${page.viewportSize()!.width} text=${await page.evaluate(() => Math.round(parseFloat(getComputedStyle(document.documentElement).fontSize) / 0.16))} card=${cardBox.width.toFixed(1)} row=${rowWidth.toFixed(1)} protect=${boxes[0].width.toFixed(1)} votes=${(boxes[2].x + boxes[2].width - boxes[1].x).toFixed(1)}`);
      expect(oneLine || !fits, `protect and the votes share a line in card ${i} when they fit`).toBe(true);
      // Unprotect must share the line wherever the short `Protect` label at the default padding would.
      const shortWidth = await protect.evaluate((el) => {
        const probe = document.createElement('span');
        probe.textContent = 'Protect';
        probe.style.cssText = 'position:absolute;visibility:hidden;white-space:nowrap';
        el.appendChild(probe);
        const w = probe.getBoundingClientRect().width;
        probe.remove();
        const cs = getComputedStyle(el);
        const defaultPad = parseFloat(getComputedStyle(document.documentElement).fontSize) * 1.5;
        return w + defaultPad + parseFloat(cs.borderLeftWidth) * 2;
      });
      const shortFits = shortWidth + gap + (boxes[2].x + boxes[2].width - boxes[1].x) <= rowWidth + 0.5;
      expect(oneLine || !shortFits, `Protect/Unprotect and the votes share a line in card ${i} when short Protect fits`).toBe(true);
      // Wrapped chips continue from the left edge, like text.
      for (const rowIndex of [0, 1]) {
        const lefts = await card.locator(`xpath=./div[${rowIndex + 1}]/*`).evaluateAll((els) =>
          els.map((el) => el.getBoundingClientRect()).filter((r) => r.width > 0)
            .map((r) => ({ top: Math.round(r.top + r.height / 2), left: r.left })));
        const lineStarts = new Map<number, number>();
        for (const c of lefts) {
          const key = [...lineStarts.keys()].find((t) => Math.abs(t - c.top) <= 6) ?? c.top;
          if (!lineStarts.has(key)) lineStarts.set(key, c.left);
        }
        const starts = [...lineStarts.values()];
        for (const x of starts) expect(Math.abs(x - starts[0]), `chip row ${rowIndex} line starts in card ${i}: ${JSON.stringify(starts)}`).toBeLessThanOrEqual(1);
      }
      for (const label of ['Confirmed:', 'False positives:', 'Created:', 'Last matched:']) {
        const item = card.getByText(label).first();
        const m = await item.evaluate((el) => ({ over: el.scrollWidth > el.clientWidth + 0.5, ellipsis: getComputedStyle(el).textOverflow === 'ellipsis' }));
        expect(m, `stats item "${label}" is shown whole in card ${i}`).toEqual({ over: false, ellipsis: false });
      }
      const problems = await card.evaluate((root) => {
        const r = root.getBoundingClientRect();
        const out: string[] = [];
        const hit = (a: DOMRect, b: DOMRect) => a.left < b.right - 0.5 && b.left < a.right - 0.5 && a.top < b.bottom - 0.5 && b.top < a.bottom - 0.5;
        for (const el of Array.from(root.querySelectorAll<HTMLElement>('*'))) {
          const b = el.getBoundingClientRect();
          if (b.width === 0 || b.height === 0) continue;
          if (b.left < r.left - 0.5 || b.right > r.right + 0.5) out.push(`outside card: ${el.outerHTML.slice(0, 160)} ${Math.round(b.right - r.right)}px`);
          if (!/truncate/.test(el.className) && el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).display !== 'inline') out.push(`clipped: ${el.tagName} ${el.textContent?.slice(0, 20)}`);
          const kids = Array.from(el.children).filter((k) => !k.matches('[aria-hidden="true"]') && getComputedStyle(k).position !== 'absolute');
          if (getComputedStyle(el).display.includes('flex')) {
            for (let a = 0; a < kids.length; a++) for (let c = a + 1; c < kids.length; c++) {
              if (hit(kids[a].getBoundingClientRect(), kids[c].getBoundingClientRect())) out.push(`overlap: ${kids[a].textContent?.slice(0, 15)} / ${kids[c].textContent?.slice(0, 15)}`);
            }
          }
        }
        return out;
      });
      expect(problems.length, `card ${i} layout: ${JSON.stringify(problems)}`).toBe(0);
    }
    const clipped = await protect.evaluate((el) => el.scrollWidth > el.clientWidth + 0.5);
    expect(clipped, `protect label clipped in card ${i}`).toBe(false);
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
}

test('the card actions do not overlap at the project width', async ({ page }) => {
  await mockApi(page);
  await checkActions(page);
});

test('an unvoted pattern shows neutral vote buttons and only a real vote fills one', async ({ page }) => {
  await mockApi(page);
  await page.goto('patterns');
  const up = page.getByRole('button', { name: 'Upvote Acme' }).locator('visible=true');
  await expect(up).toHaveCount(4);
  const pressed = await up.evaluateAll((els) => els.map((el) => el.getAttribute('aria-pressed')));
  expect(pressed).toEqual(['false', 'false', 'true', 'false']);
});

// Touch tablets: coarse pointer enlarges every button, so the row is tightest here; 125% and 150% model a larger browser text size.
const SCALES = [100, 125, 150];
for (const scale of SCALES) {
  for (const width of [600, 640, 700, 712, 740, 768, 820, 900, 1024]) {
    test.describe(`coarse-pointer card actions at ${width}, text ${scale}%`, () => {
      test.use({ viewport: { width, height: 900 }, hasTouch: true });
      test(`touch targets fit the row at ${width} px`, async ({ page }, info) => {
        test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
        await setTextScale(page, scale);
        await mockApi(page);
        await checkActions(page);
        expect(await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches)).toBe(true);
        if (SHOTS && scale === 125 && width === 712) await shootChips(page, '712-125');
        if (SHOTS && scale === 125 && [390, 640, 712, 768].includes(width)) await shootCards(page, `scale125-cards-${width}`);
        if (SHOTS && ((scale === 150 && width === 712) || (scale === 125 && width === 640))) {
          await shootCards(page, `oneline2-${width}-${scale}-both`);
          const cards = page.locator('[data-testid^="pattern-card-audio-"]').locator('xpath=ancestor::div[contains(@class,"row-span-9")][1]');
          await cards.nth(0).screenshot({ path: path.join(SHOTS, `oneline2-${width}-${scale}-protect.png`) });
          await cards.nth(1).screenshot({ path: path.join(SHOTS, `oneline2-${width}-${scale}-unprotect.png`) });
        }
      });
    });
  }
}

async function shootChips(page: Page, name: string) {
  mkdirSync(SHOTS!, { recursive: true });
  await page.locator('[data-testid^="pattern-card-audio-"]').first().evaluate((el) =>
    window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 330, behavior: 'instant' }));
  await page.waitForTimeout(250);
  await page.screenshot({ path: path.join(SHOTS!, `chips-${name}.png`), fullPage: false });
}

async function shootCards(page: Page, name: string) {
  mkdirSync(SHOTS!, { recursive: true });
  await page.locator('[data-testid^="pattern-card-audio-"]').first().evaluate((el) =>
    window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 260, behavior: 'instant' }));
  await page.waitForTimeout(250);
  await page.screenshot({ path: path.join(SHOTS!, `${name}.png`), fullPage: false });
}

// Phone projects keep their own viewport; the cards are one column there.
for (const scale of SCALES) {
  test(`card actions fit at the project width with text ${scale}%`, async ({ page }, info) => {
    await setTextScale(page, scale);
    await mockApi(page);
    await checkActions(page);
    if (SHOTS && scale === 125 && info.project.name === 'phone-390') await shootCards(page, 'scale125-cards-390');
    if (SHOTS && scale === 100 && info.project.name === 'phone-390') await shootChips(page, '390-100');
  });
}

for (const width of WIDTHS) {
  test.describe(`card actions at ${width}`, () => {
    test.use({ viewport: { width, height: 900 }, hasTouch: true });
    for (const inset of [0, 90, 130]) {
      test(`no overlap or clipping at ${width} px with ${inset} px side insets`, async ({ page }, info) => {
        test.skip(info.project.name !== 'desktop-1440', 'width is set by the describe, one project is enough');
        test.skip(inset === 130 && width < 700, 'a card under 190 px cannot hold the label on one line');
        await mockApi(page);
        await checkActions(page, inset);
        if (SHOTS && SHOT_WIDTHS.includes(width)) {
          mkdirSync(SHOTS, { recursive: true });
          await page.locator('[data-testid^="pattern-card-audio-"]').first().evaluate((el) =>
            window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 260, behavior: 'instant' }));
          await page.waitForTimeout(250);
          await page.screenshot({ path: path.join(SHOTS, `cards-${width}-inset${inset}.png`), fullPage: false });
        }
      });
    }
  });
}
