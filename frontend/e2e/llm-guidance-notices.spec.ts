import { test, expect, type Locator, type Page, type Route } from '@playwright/test';
import { settingsFixture } from './fixtures/settings-page';
import { shoot } from './fixtures/shots';
import { processingTimeouts, sharedStub } from './fixtures/stubs';

const SLUG = 'example-podcast';
const EPISODE_ID = 'a1b2c3d4e5f6';

const feed = {
  slug: SLUG, title: 'The Daily Tech Show', sourceUrl: 'https://example.com/feed.xml',
  feedUrl: `https://example.com/feeds/${SLUG}`, feedType: 'subscribed', episodeCount: 1, processedCount: 1,
};

const episode = {
  id: EPISODE_ID, title: 'Episode one', published: '2026-12-01T00:00:00Z', status: 'completed',
  processedAt: '2026-12-01T01:00:00Z', description: 'Example episode.', duration: 1800, originalDuration: 1800,
  newDuration: 1800, timeSaved: 0, adMarkers: [], rejectedAdMarkers: [], pendingReviewMarkers: [], keptMarkers: [],
  corrections: [], transcript: 'WEBVTT\n\n00:00.000 --> 00:05.000\nHello and welcome.', transcriptAvailable: true,
  hasOriginalAudio: false,
};

const health = {
  status: 'ok', version: '2.104.18', uptime: 100, feeds: { total: 1 }, episodes: { total: 1, byStatus: {} },
  storage: { usedMb: 1, fileCount: 1 },
  settings: { retentionDays: 30, whisperModel: 'small', whisperDevice: 'cpu', baseUrl: '' },
  transcriber: { available: true, backend: 'local', device: 'cpu', lastOutcome: null },
};

function settings(llm: boolean, reviewer: boolean) {
  return {
    ...settingsFixture(),
    llmEnabled: llm,
    llmProvider: { value: llm ? 'anthropic' : 'none', isDefault: false },
    enableAdReview: { value: reviewer, isDefault: !reviewer },
  };
}

async function mockApi(page: Page, s: Record<string, unknown>) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/settings') body = s;
    else if (p === '/settings/whisper-models') body = { models: [] };
    else if (p === '/settings/processing-timeouts') body = processingTimeouts;
    else if (p === '/settings/webhooks') body = { webhooks: [] };
    else if (p === '/auth/tokens') body = { tokens: [] };
    else if (p === '/system/status') {
      const configured = s.llmEnabled === true;
      const enabled = (s.enableAdReview as { value: boolean }).value;
      body = {
        ...health,
        llm: {
          configured, provider: configured ? 'anthropic' : null, model: null, breaker: null, lastCall: null,
          reviewer: { enabled, canRun: configured, recommended: configured && !enabled },
        },
      };
    }
    else if (p.endsWith('/problems')) body = { count: 0, threshold: 3, problems: [] };
    else if (p === '/feeds') body = { feeds: [feed], lastRefreshCompletedAt: null };
    else if (p === `/feeds/${SLUG}`) body = feed;
    else if (p === `/feeds/${SLUG}/episodes/${EPISODE_ID}`) body = episode;
    body ??= sharedStub(p);
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

const noOverflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

async function checkNotice(page: Page, notice: Locator, name: string) {
  await notice.scrollIntoViewIfNeeded();
  await expect(notice).toBeVisible();
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  if (coarse) {
    const box = (await notice.getByRole('link').boundingBox())!;
    expect(box.height).toBeGreaterThanOrEqual(44);
  }
  expect(await noOverflow(page)).toBe(true);
  await shoot(page, name);
}

test('settings explain what running without an LLM means', async ({ page }, info) => {
  await mockApi(page, settings(false, false));
  await page.goto('settings');
  await page.getByRole('button', { name: /^AI and transcription/ }).click();
  const notice = page.getByTestId('no-llm-notice');
  await expect(notice).toContainText('No LLM: only ads MinusPod already knows are cut');
  await expect(notice.getByRole('link')).toHaveAttribute('href', /#running-without-an-llm$/);
  await checkNotice(page, notice, `no-llm-settings-${info.project.name}`);
  await expect(page.getByTestId('ad-reviewer-recommended')).toHaveCount(0);
});

test('a zero-ads episode without an LLM says why', async ({ page }, info) => {
  await mockApi(page, settings(false, false));
  await page.goto(`feeds/${SLUG}/episodes/${EPISODE_ID}`);
  const note = page.getByTestId('no-llm-zero-ads');
  await expect(note).toContainText('No known pattern matched');
  await checkNotice(page, note, `no-llm-episode-${info.project.name}`);
});

test('a zero-ads episode with an LLM shows no note', async ({ page }) => {
  await mockApi(page, settings(true, false));
  await page.goto(`feeds/${SLUG}/episodes/${EPISODE_ID}`);
  await expect(page.getByText('No ads detected')).toBeVisible();
  await expect(page.getByTestId('no-llm-zero-ads')).toHaveCount(0);
});

test('settings recommend the ad reviewer when an LLM is set and it is off', async ({ page }, info) => {
  await mockApi(page, settings(true, false));
  await page.goto('settings');
  await page.getByRole('button', { name: /^Detection/ }).click();
  await expect(page.getByTestId('no-llm-notice')).toHaveCount(0);
  await page.getByRole('button', { name: /^Ad reviewer/ }).first().click();
  const notice = page.getByTestId('ad-reviewer-recommended');
  await expect(notice).toContainText('Turn on the ad reviewer');
  await checkNotice(page, notice, `reviewer-recommended-${info.project.name}`);

  const panel = page.getByRole('button', { name: /system health/i });
  await panel.scrollIntoViewIfNeeded();
  await panel.click();
  await expect(page.getByText('Ad reviewer: off. Turning it on is recommended.')).toBeVisible();
  expect(await noOverflow(page)).toBe(true);
  await shoot(page, `reviewer-health-row-${info.project.name}`);
});

test('the reviewer recommendation is hidden once the reviewer is on', async ({ page }) => {
  await mockApi(page, settings(true, true));
  await page.goto('settings');
  await page.getByRole('button', { name: /^Detection/ }).click();
  await page.getByRole('button', { name: /^Ad reviewer/ }).first().click();
  await expect(page.getByLabel('Enable ad reviewer')).toBeVisible();
  await expect(page.getByTestId('ad-reviewer-recommended')).toHaveCount(0);
});
