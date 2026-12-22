import { test, expect, type Page, type Route } from '@playwright/test';
import { settingsFixture } from './fixtures/settings-page';
import { shoot } from './fixtures/shots';
import { processingTimeouts, sharedStub } from './fixtures/stubs';

const sv = (value: unknown) => ({ value, isDefault: false });

function settings(reviewer: boolean, provider = 'same_as_pass', model = 'same_as_pass') {
  return {
    ...settingsFixture(),
    llmEnabled: true,
    llmProvider: sv('anthropic'),
    claudeModel: sv('claude-sonnet-5-5'),
    verificationModel: sv('claude-sonnet-5-5'),
    chaptersModel: sv('claude-haiku-5'),
    detectionProvider: sv('primary'),
    verificationProvider: sv('same_as_detection'),
    chaptersProvider: sv('same_as_detection'),
    enableAdReview: sv(reviewer),
    reviewProvider: sv(provider),
    reviewModel: sv(model),
    reviewerNeedsLlm: false,
  };
}

const models = [
  { id: 'claude-opus-5', name: 'Claude Opus 5' },
  { id: 'claude-sonnet-5-5', name: 'Claude Sonnet 5.5' },
  { id: 'claude-haiku-5', name: 'Claude Haiku 5' },
];

interface MockExtras {
  overrides?: Record<string, unknown>;
  probeReply?: { status: number; body: unknown };
}

async function mockApi(page: Page, s: Record<string, unknown>, puts: Record<string, unknown>[] = [], extras: MockExtras = {}) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const req = route.request();
    const p = new URL(req.url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/settings/reviewer-audio/test' && req.method() === 'POST' && extras.probeReply) {
      return route.fulfill({ status: extras.probeReply.status, contentType: 'application/json', body: JSON.stringify(extras.probeReply.body) });
    }
    if (extras.overrides && p in extras.overrides) body = extras.overrides[p];
    else if (p === '/settings/ad-detection' && req.method() === 'PUT') {
      puts.push(req.postDataJSON());
      body = { message: 'ok' };
    } else if (p === '/settings') body = s;
    else if (p.startsWith('/settings/models')) body = { models, count: models.length };
    else if (p === '/settings/whisper-models') body = { models: [] };
    else if (p === '/settings/processing-timeouts') body = processingTimeouts;
    else if (p === '/settings/webhooks') body = { webhooks: [] };
    else if (p === '/auth/tokens') body = { tokens: [] };
    else if (p.endsWith('/problems')) body = { count: 0, threshold: 3, problems: [] };
    body ??= sharedStub(p);
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

const noOverflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

async function openAiModels(page: Page) {
  await page.goto('settings');
  await page.getByRole('navigation', { name: 'Settings categories' }).getByRole('button', { name: /^AI and transcription/ }).click();
  await expect(page.getByLabel('Ad reviewer provider')).toBeVisible();
}

async function checkTargets(page: Page, names: string[]) {
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  if (!coarse) return;
  for (const name of names) {
    const box = (await page.getByLabel(name).boundingBox())!;
    expect(box.height).toBeGreaterThanOrEqual(44);
  }
}

test('AI models lists the reviewer provider and model with the reviewer on', async ({ page }, info) => {
  await mockApi(page, settings(true, 'primary', 'claude-opus-5'));
  await openAiModels(page);
  const provider = page.getByLabel('Ad reviewer provider');
  const model = page.getByLabel('Ad reviewer model');
  await expect(provider).toHaveValue('primary');
  await expect(model).toHaveValue('claude-opus-5');
  await expect(provider).toBeEnabled();
  await expect(model).toBeEnabled();
  await expect(page.getByText('works best on a more capable one')).toBeVisible();
  await expect(page.getByTestId('review-stage-reason')).toHaveCount(0);
  await model.scrollIntoViewIfNeeded();
  await checkTargets(page, ['Ad reviewer provider', 'Ad reviewer model']);
  expect(await noOverflow(page)).toBe(true);
  await shoot(page, `ai-models-reviewer-on-${info.project.name}`);
});

test('AI models shows the reviewer controls disabled with a link when it is off', async ({ page }, info) => {
  await mockApi(page, settings(false));
  await openAiModels(page);
  await expect(page.getByLabel('Ad reviewer provider')).toBeDisabled();
  await expect(page.getByLabel('Ad reviewer model')).toBeDisabled();
  const reason = page.getByTestId('review-stage-reason');
  await expect(reason).toContainText('Ad reviewer is off');
  await reason.scrollIntoViewIfNeeded();
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  if (coarse) expect((await reason.getByRole('link').boundingBox())!.height).toBeGreaterThanOrEqual(44);
  expect(await noOverflow(page)).toBe(true);
  await shoot(page, `ai-models-reviewer-off-${info.project.name}`);
  await reason.getByRole('link', { name: 'Open Ad reviewer' }).click();
  await expect(page.getByLabel('Enable ad reviewer')).toBeVisible();
});

test('the Ad reviewer section shows a read-only Runs on line and saving from AI models persists', async ({ page }, info) => {
  const puts: Record<string, unknown>[] = [];
  await mockApi(page, settings(true), puts);
  await openAiModels(page);
  await page.getByLabel('Ad reviewer provider').selectOption('primary');
  await page.getByLabel('Ad reviewer model').selectOption('claude-opus-5');
  await page.getByRole('button', { name: 'Save changes' }).click();
  await expect.poll(() => puts.at(-1)).toMatchObject({ reviewProvider: 'primary', reviewModel: 'claude-opus-5' });

  await page.getByRole('navigation', { name: 'Settings categories' }).getByRole('button', { name: /^Detection/ }).click();
  const runsOn = page.getByTestId('ad-reviewer-runs-on');
  await expect(runsOn).toContainText('Runs on: Anthropic claude-opus-5');
  await expect(page.getByLabel('Review provider')).toHaveCount(0);
  await runsOn.scrollIntoViewIfNeeded();
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  if (coarse) expect((await runsOn.getByRole('link').boundingBox())!.height).toBeGreaterThanOrEqual(44);
  expect(await noOverflow(page)).toBe(true);
  await shoot(page, `ad-reviewer-runs-on-${info.project.name}`);
});

const probe = (state: string, over: Record<string, unknown> = {}) => ({
  state, checkedAt: new Date(Date.now() - 3_600_000).toISOString(), provider: 'openai', model: 'gpt-5', message: null, ...over,
});

const audioSettings = (p: unknown, enabled = true) => ({
  ...settings(true),
  reviewerAudioEnabled: sv(enabled),
  reviewerAudioPaddingSeconds: { value: 30, isDefault: true, min: 5, max: 60 },
  reviewerAudioProbe: p,
});

async function openDetection(page: Page) {
  await page.goto('settings');
  await page.getByRole('navigation', { name: 'Settings categories' }).getByRole('button', { name: /^Detection/ }).click();
  const toggle = page.getByRole('button', { name: /^Ad reviewer/ });
  if ((await toggle.getAttribute('aria-expanded')) === 'false') await toggle.click();
  const audio = page.getByTestId('ad-reviewer-audio');
  await audio.scrollIntoViewIfNeeded();
  await page.waitForTimeout(400);
  return audio;
}

async function expectAudioTargets(page: Page, audio: ReturnType<Page['getByTestId']>) {
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  const targets = [
    audio.getByRole('switch', { name: 'Send audio to the ad reviewer' }),
    audio.getByLabel('Audio padding'),
    audio.getByRole('button', { name: 'Test audio support' }),
    audio.getByRole('link', { name: 'What is sent to the LLM provider' }),
  ];
  for (const t of targets) {
    const box = (await t.boundingBox())!;
    console.log(`${test.info().project.name} audio control: ${box.width}x${box.height}px`);
    if (coarse) expect(box.height).toBeGreaterThanOrEqual(44);
  }
  expect(await noOverflow(page)).toBe(true);
}

for (const [state, message] of [['heard', null], ['rejected', 'The provider does not accept audio input.']] as const) {
  test(`the Ad reviewer audio controls show the ${state} probe`, async ({ page }, info) => {
    await mockApi(page, audioSettings(probe(state, { message })));
    const audio = await openDetection(page);
    await expect(audio.getByTestId('reviewer-audio-probe')).toHaveAttribute('data-state', state);
    if (message) await expect(audio.getByTestId('reviewer-audio-probe')).toContainText(message);
    await expect(audio.getByRole('switch', { name: 'Send audio to the ad reviewer' })).toHaveAttribute('aria-checked', 'true');
    await expect(audio.getByRole('link', { name: 'What is sent to the LLM provider' }))
      .toHaveAttribute('href', 'https://minuspod.app/docs/llm-providers/#what-is-sent-to-the-llm-provider');
    await expectAudioTargets(page, audio);
    await audio.evaluate((el) => el.scrollIntoView({ block: 'center' }));
    await page.waitForTimeout(300);
    await shoot(page, `reviewer-audio-${state}-${info.project.name}`);
  });
}

test('Test audio support runs the probe, and is disabled while the form has unsaved edits', async ({ page }) => {
  await mockApi(page, audioSettings(probe('untested', { checkedAt: null })), [], { probeReply: { status: 200, body: probe('heard') } });
  const audio = await openDetection(page);
  const test = audio.getByRole('button', { name: 'Test audio support' });
  await expect(audio.getByTestId('reviewer-audio-probe')).toHaveAttribute('data-state', 'untested');
  await audio.getByRole('switch', { name: 'Send audio to the ad reviewer' }).click();
  await expect(test).toBeDisabled();
  await audio.getByRole('switch', { name: 'Send audio to the ad reviewer' }).click();
  await expect(test).toBeEnabled();
  await test.click();
  await expect(audio.getByTestId('reviewer-audio-probe')).toHaveAttribute('data-state', 'heard');
});

test('a rate limited audio test shows a plain message', async ({ page }) => {
  await mockApi(page, audioSettings(probe('untested', { checkedAt: null })), [], {
    probeReply: { status: 429, body: { error: 'Rate limit exceeded', retry_after: 3600 } },
  });
  const audio = await openDetection(page);
  await audio.getByRole('button', { name: 'Test audio support' }).click();
  await expect(audio.getByTestId('reviewer-audio-test-error')).toHaveText('Too many audio tests. Try again in an hour.');
  expect(await noOverflow(page)).toBe(true);
});

test('the update banner shows the Download update link', async ({ page }, info) => {
  const overrides = {
    '/system/updates': {
      current: { version: '0.0.0-test' },
      stable: { version: '9.9.9', releaseDate: null, url: 'https://example.com/releases/9.9.9', notes: '' },
      edge: null, channel: 'stable', updateAvailable: true, macDownloadUrl: 'https://example.com/MinusPod-9.9.9.dmg',
    },
  };
  await mockApi(page, audioSettings(probe('heard')), [], { overrides });
  await page.goto('settings');
  const link = page.getByRole('link', { name: 'Download update' });
  await expect(link).toBeVisible();
  const box = (await link.boundingBox())!;
  console.log(`${info.project.name} Download update link: ${box.width}x${box.height}px`);
  expect(await noOverflow(page)).toBe(true);
  await shoot(page, `update-banner-${info.project.name}`);
});
