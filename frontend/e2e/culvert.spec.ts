import { appendFileSync } from 'node:fs';
import path from 'node:path';
import { test, expect, type Locator, type Page, type Route } from '@playwright/test';
import { settingsFixture } from './fixtures/settings-page';
import { culvertOff, mockSetupApi, baseState } from './fixtures/setup-api';
import { expectNoHorizontalScroll } from './fixtures/no-scroll';
import { SHOTS, shoot } from './fixtures/shots';
import { sharedStub, processingTimeouts, gpodderSettings, systemStatus } from './fixtures/stubs';

const SLUG = 'example-podcast';
const ANCHOR = 'culvert';
const SECTION = '[data-search-key="settings-section-culvert-(feed-relay)"]';
const REMOTE = 'https://culvert.example.com/r/0123456789abcdef/a1b2c3d4e5f60718?key=example';

type Json = Record<string, unknown>;

const status = (over: Json = {}) => ({ ...culvertOff.status, ...over });
const culvert = (over: Json = {}, st: Json = {}) => ({ ...culvertOff, ...over, status: status(st) });
const connectedBody = (state: string, st: Json = {}) => culvert(
  { enabled: true, active: true, identityExists: true, identityState: 'ok' },
  { state, lastConnectedAt: '2026-12-01T10:00:00Z', idleExpiryDays: 30, ...st },
);

const feed = (remote: boolean) => ({
  slug: SLUG, title: 'The Daily Tech Show', sourceUrl: 'https://example.com/rss', feedUrl: `https://your-server:8000/feeds/${SLUG}?key=example`,
  remoteFeedUrl: remote ? REMOTE : null, feedType: 'subscribed', description: 'A placeholder show.', episodeCount: 12, processedCount: 8,
  statusCounts: { discovered: 4, pending: 0, processing: 0, completed: 8, failed: 0, permanently_failed: 0, deferred: 0 },
  lastRefreshed: '2026-12-01T10:00:00Z', nextRefreshAt: '2026-12-01T11:00:00Z', refreshIntervalSeconds: 3600, refreshIntervalReason: 'default',
  lastPodpingAt: null, podpingCoverage: null, createdAt: '2026-10-01T10:00:00Z', lastEpisodeDate: '2026-11-30T10:00:00Z',
});

interface Mock {
  culvert?: Json;
  gpodder?: Json;
  settings?: Json;
  remoteFeed?: boolean;
  system?: Json;
  put?: (route: Route) => Promise<void> | void;
  preview?: Json;
}

async function mockApi(page: Page, opts: Mock = {}) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    const method = route.request().method();
    let body: unknown;
    if (p === '/settings/culvert' && method === 'PUT') return opts.put?.(route);
    if (p === '/settings/culvert/server-url' && opts.put) return opts.put(route);
    if (p === '/system/config-import/preview' && method === 'POST') body = opts.preview;
    else if (p === '/settings') body = { ...settingsFixture(), ...opts.settings };
    else if (p === '/settings/culvert') body = opts.culvert ?? culvertOff;
    else if (p === '/settings/gpodder') body = opts.gpodder ?? gpodderSettings;
    else if (p === '/settings/whisper-models') body = { models: [] };
    else if (p === '/settings/processing-timeouts') body = processingTimeouts;
    else if (p === '/settings/webhooks') body = { webhooks: [] };
    else if (p === '/auth/tokens') body = { tokens: [] };
    else if (p === '/feeds') body = { feeds: [feed(opts.remoteFeed === true)], lastRefreshCompletedAt: null, total: 1, totalPages: 1, page: 1, limit: 100 };
    else if (p === `/feeds/${SLUG}`) body = feed(opts.remoteFeed === true);
    else if (p === `/feeds/${SLUG}/episodes`) body = { episodes: [], total: 0, limit: 50, offset: 0 };
    else if (p === '/feeds/problems' || p.endsWith('/problems')) body = { count: 0, threshold: 3, problems: [] };
    if (p === '/system/status' && opts.system) body = { ...systemStatus, transcriber: { available: true, backend: 'local', device: 'cpu', lastOutcome: null }, ...opts.system };
    body ??= sharedStub(p);
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

// Settings deep link; the anchor activates the right category panel.
async function openSettings(page: Page, anchor: string, section: string, ready: (s: Locator) => Locator, alsoOpen: string[] = []) {
  await page.addInitScript((keys) => keys.forEach((key) => localStorage.setItem(key, 'true')), [`settings-section-${anchor}`, ...alsoOpen]);
  await page.goto(`settings#${anchor}`);
  const loc = page.locator(section);
  await expect(ready(loc)).toBeVisible({ timeout: 15_000 });
  await loc.scrollIntoViewIfNeeded();
  await page.waitForTimeout(400);
  return loc;
}

const openCulvert = (page: Page) => openSettings(page, ANCHOR, SECTION, (s) => s.getByRole('switch', { name: 'Use Culvert' }));

// Viewport capture with the target scrolled near the top.
async function capture(page: Page, name: string, target: Locator) {
  const width = page.viewportSize()!.width;
  await target.evaluate((el) => window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 80, behavior: 'instant' }));
  await page.waitForTimeout(250);
  await shoot(page, `${name}-${width}`, 'culvert-ui');
}

// Every control is at least 44 px tall on a coarse pointer; sizes are written beside the screenshots.
async function measure(page: Page, scope: Locator, label: string) {
  const coarse = Boolean(test.info().project.use.hasTouch);
  const failures: string[] = [];
  for (const el of await scope.locator('button:visible, [role=switch]:visible, input:visible, select:visible, a:visible').all()) {
    const box = await el.boundingBox();
    if (!box) continue;
    const name = (await el.getAttribute('aria-label')) || (await el.innerText().catch(() => '')).trim() || (await el.getAttribute('id')) || 'control';
    if (SHOTS) appendFileSync(path.join(SHOTS, 'culvert-measurements.txt'), `${test.info().project.name} ${label} | ${name.replace(/\s+/g, ' ')} | ${box.width.toFixed(1)} x ${box.height.toFixed(1)}\n`);
    const inline = (await el.evaluate((n) => n.tagName === 'A' && !n.classList.contains('touch-target') && n.closest('p, li') !== null));
    if (coarse && !inline && box.height < 43.5 && (await el.getAttribute('aria-expanded')) === null) failures.push(`${name}: ${box.height}px`);
  }
  expect(failures).toEqual([]);
  await expectNoHorizontalScroll(page);
}

const STATES: [string, Json][] = [
  ['connected', connectedBody('connected')],
  ['connecting', connectedBody('connecting')],
  ['reconnecting', connectedBody('reconnecting', { lastError: 'connect_OSError' })],
  ['offline', connectedBody('offline', { lastError: 'connect_TimeoutError' })],
  ['limited', connectedBody('limited', { lastError: 'limited' })],
  ['address-lost', connectedBody('address_lost', { lastError: 'expired' })],
  ['secret-rejected', connectedBody('secret_rejected', { lastError: 'secret_rejected' })],
  ['in-use-elsewhere', connectedBody('in_use_elsewhere', { lastError: 'replaced' })],
  ['version-not-supported', connectedBody('version_not_supported', { lastError: 'protocol' })],
];

for (const [name, body] of STATES) {
  test(`section state ${name}`, async ({ page }) => {
    await mockApi(page, { culvert: body });
    const section = await openCulvert(page);
    await expect(section.getByRole('status', { name: 'Culvert connection' })).toBeVisible();
    await measure(page, section, `state-${name}`);
    await capture(page, `state-${name}`, section);
  });
}

test('section state rotation outcome and pending rotation', async ({ page }) => {
  await mockApi(page, { culvert: connectedBody('connected', { rotationPending: true, rotation: { status: 'done', outcome: 'unknown', reason: 'timeout', requestedAt: '2026-12-01T10:00:00Z', finishedAt: '2026-12-01T10:00:15Z' } }) });
  const section = await openCulvert(page);
  await expect(section.getByText(/The relay may already hold the new secret/)).toBeVisible();
  await measure(page, section, 'state-rotation');
  await capture(page, 'state-rotation', section.getByRole('button', { name: 'Reset address' }));
});

test('disabled with a stored address shows the expiry', async ({ page }) => {
  await mockApi(page, { culvert: culvert({ identityExists: true, identityState: 'ok' }, { expiresAt: '2027-01-15T10:00:00Z', lastConnectedAt: '2026-12-16T10:00:00Z', idleExpiryDays: 30 }) });
  const section = await openCulvert(page);
  await expect(section.getByTestId('culvert-expiry')).toContainText('The relay keeps your address until');
  await measure(page, section, 'disabled-expiry');
  await capture(page, 'disabled-expiry', section);
});

test('secret encryption not set up', async ({ page }) => {
  await mockApi(page, { culvert: culvert({ cryptoReady: false }) });
  const section = await openCulvert(page);
  await expect(section.getByText(/Culvert needs secret encryption/)).toBeVisible();
  await expect(section.getByRole('switch', { name: 'Use Culvert' })).toHaveAttribute('aria-disabled', 'true');
  await measure(page, section, 'no-encryption');
  await capture(page, 'no-encryption', section);
});

test('enable prompt', async ({ page }) => {
  await mockApi(page, { culvert: culvert({ feedAuthEnabled: false }) });
  const section = await openCulvert(page);
  await section.getByRole('switch', { name: 'Use Culvert' }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByText(/Authenticated feeds will be turned on/)).toBeVisible();
  await expect(dialog.getByRole('link', { name: 'acceptable use policy' })).toBeVisible();
  await expect(dialog.getByText(/The official relay keeps no copy/)).toBeVisible();
  await measure(page, dialog, 'enable-prompt');
  await shoot(page, `enable-prompt-${page.viewportSize()!.width}`, 'culvert-ui');
});

test('enable prompt for a relay run by someone else', async ({ page }) => {
  await mockApi(page, { culvert: culvert({ feedAuthEnabled: false, serverUrl: 'https://relay.example.org' }) });
  const section = await openCulvert(page);
  await section.getByRole('switch', { name: 'Use Culvert' }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByText(/This relay is run by someone else, and its operator decides what it keeps\./)).toBeVisible();
  await expect(dialog.getByText(/official relay/)).toHaveCount(0);
  await measure(page, dialog, 'enable-prompt-other-relay');
  await shoot(page, `enable-prompt-other-relay-${page.viewportSize()!.width}`, 'culvert-ui');
});

test('reset warning and relay server change warning', async ({ page }) => {
  await mockApi(page, {
    culvert: connectedBody('secret_rejected', { lastError: 'secret_rejected' }),
    put: (route) => route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ error: 'A different relay server needs a new address.', code: 'reset_required' }) }),
  });
  const section = await openCulvert(page);
  await section.getByRole('button', { name: 'Reset address' }).first().click();
  const reset = page.getByRole('dialog');
  await expect(reset.getByText(/Every remote feed URL changes/)).toBeVisible();
  await measure(page, reset, 'reset-warning');
  await shoot(page, `reset-warning-${page.viewportSize()!.width}`, 'culvert-ui');
  await reset.getByRole('button', { name: 'Cancel' }).click();
  const input = section.getByLabel('Relay server');
  await input.fill('https://relay.example.org');
  await section.getByRole('button', { name: 'Save server' }).click();
  const change = page.getByRole('dialog');
  await expect(change.getByText(/A different relay server needs a new address/)).toBeVisible();
  await measure(page, change, 'server-change-warning');
  await shoot(page, `server-change-warning-${page.viewportSize()!.width}`, 'culvert-ui');
});

const SYSTEM = '[data-search-key="settings-section-system-status"]';
const openSystemStatus = async (page: Page) => {
  const section = await openSettings(page, 'system-status', SYSTEM, (s) => s.getByRole('button', { name: 'System health' }));
  await section.getByRole('button', { name: 'System health' }).click();
  return section;
};

const SYSTEM_STATES: [string, Json, string][] = [
  ['connected', connectedBody('connected'), 'Connected'],
  ['offline', connectedBody('offline', { lastError: 'connect_TimeoutError' }), 'Offline'],
  ['secret-rejected', connectedBody('secret_rejected', { lastError: 'secret_rejected' }), 'Secret rejected'],
];

for (const [name, body, label] of SYSTEM_STATES) {
  test(`system status shows Culvert ${name}`, async ({ page }) => {
    await mockApi(page, { culvert: body, system: { culvert: { enabled: true, status: body.status } } });
    const section = await openSystemStatus(page);
    await expect(section.getByText('Culvert', { exact: true })).toBeVisible();
    await expect(section.getByText(label, { exact: true })).toBeVisible();
    await measure(page, section, `sysstatus-${name}`);
    await capture(page, `sysstatus-${name}`, section.getByRole('button', { name: 'System health' }));
  });
}

const llmStatus = (over: Json = {}) => ({
  configured: true, provider: 'anthropic', model: 'claude-sonnet-5', breaker: { state: 'closed', retryAfterSeconds: null },
  lastCall: { at: new Date(Date.now() - 2 * 3600_000).toISOString(), outcome: 'success', provider: 'anthropic', model: 'claude-sonnet-5', errorClass: null },
  reviewer: { enabled: true, canRun: true, recommended: false }, ...over,
});

const LLM_STATES: [string, Json, RegExp, string | null][] = [
  ['healthy', llmStatus(), /last call succeeded 2h ago/, 'Ad reviewer: on'],
  ['breaker-open', llmStatus({ breaker: { state: 'open', retryAfterSeconds: 45 } }), /circuit breaker open, retry in 45s/, 'Ad reviewer: on'],
  ['last-call-failed', llmStatus({ lastCall: { at: new Date(Date.now() - 300_000).toISOString(), outcome: 'failure', provider: 'anthropic', model: 'claude-sonnet-5', errorClass: 'RateLimitError' } }), /last call failed 5m ago \(RateLimitError\)/, 'Ad reviewer: on'],
  ['reviewer-recommended', llmStatus({ reviewer: { enabled: false, canRun: true, recommended: true } }), /last call succeeded 2h ago/, 'Ad reviewer: off. Turning it on is recommended.'],
];

for (const [name, llm, text, reviewer] of LLM_STATES) {
  test(`system status LLM provider row ${name}`, async ({ page }) => {
    await mockApi(page, { system: { llm } });
    const section = await openSystemStatus(page);
    await expect(section.getByText('LLM provider', { exact: true })).toBeVisible();
    await expect(section.getByText(text)).toBeVisible();
    if (reviewer) await expect(section.getByText(reviewer, { exact: true })).toBeVisible();
    await measure(page, section, `llm-status-${name}`);
    await capture(page, `llm-status-${name}`, section.getByRole('button', { name: 'System health' }));
  });
}

test('system status shows nothing about Culvert while it is off', async ({ page }) => {
  await mockApi(page, { system: { culvert: { enabled: false, status: culvertOff.status } } });
  const section = await openSystemStatus(page);
  await expect(section.getByText('Transcriber')).toBeVisible();
  await expect(section.getByText('Culvert')).toHaveCount(0);
  await capture(page, 'sysstatus-off', section.getByRole('button', { name: 'System health' }));
});

test('relay server reset is enabled for a custom server', async ({ page }) => {
  await mockApi(page, { culvert: { ...connectedBody('connected'), serverUrl: 'https://relay.example.com' } });
  const section = await openCulvert(page);
  const reset = section.getByRole('button', { name: 'Reset to default' });
  await expect(reset).toBeEnabled();
  await measure(page, section, 'server-reset-custom');
  const box = (await reset.boundingBox())!;
  if (SHOTS) appendFileSync(path.join(SHOTS, 'culvert-measurements.txt'), `${test.info().project.name} server-reset | Reset to default | ${box.width.toFixed(1)} x ${box.height.toFixed(1)}\n`);
  await capture(page, 'server-reset-custom', section.getByLabel('Relay server'));
});

test('relay server reset is disabled for the default server', async ({ page }) => {
  await mockApi(page, { culvert: connectedBody('connected') });
  const section = await openCulvert(page);
  await expect(section.getByRole('button', { name: 'Reset to default' })).toBeDisabled();
  await measure(page, section, 'server-reset-default');
  await capture(page, 'server-reset-default', section.getByLabel('Relay server'));
});

test('relay server reset warning', async ({ page }) => {
  let sent: unknown;
  await mockApi(page, {
    culvert: { ...connectedBody('connected'), serverUrl: 'https://relay.example.com' },
    put: (route) => {
      sent = route.request().postDataJSON();
      return route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ error: 'A different relay server needs a new address.', code: 'reset_required' }) });
    },
  });
  const section = await openCulvert(page);
  await section.getByRole('button', { name: 'Reset to default' }).click();
  const dialog = page.getByRole('dialog', { name: 'Reset the relay server to the default?' });
  await expect(dialog.getByText(/default relay server needs a new address/)).toBeVisible();
  expect(sent).toEqual({ serverUrl: 'https://culvert.example.com', confirm: false });
  await measure(page, dialog, 'server-reset-warning');
  await shoot(page, `server-reset-warning-${page.viewportSize()!.width}`, 'culvert-ui');
});

test('feed card copy button is a plain button without a remote address and a menu with one', async ({ page }) => {
  await mockApi(page, { remoteFeed: false });
  await page.goto('');
  const plain = page.getByRole('button', { name: 'Copy URL' }).first();
  await expect(plain).toBeVisible({ timeout: 15_000 });
  await expect(plain).not.toHaveAttribute('aria-haspopup', 'menu');
  await shoot(page, `copy-plain-${page.viewportSize()!.width}`, 'culvert-ui');

  const remote = await page.context().newPage();
  await mockApi(remote, { remoteFeed: true });
  await remote.setViewportSize(page.viewportSize()!);
  await remote.goto('');
  const menu = remote.getByRole('button', { name: /Copy URL/ }).first();
  await expect(menu).toHaveAttribute('aria-haspopup', 'menu', { timeout: 15_000 });
  await menu.click();
  await expect(remote.getByRole('menuitem', { name: /Copy local feed/ })).toBeVisible();
  await expect(remote.getByRole('menuitem', { name: /Copy remote feed/ })).toBeVisible();
  const items = await remote.getByRole('menuitem').all();
  if (test.info().project.use.hasTouch) for (const item of items) expect((await item.boundingBox())!.height).toBeGreaterThanOrEqual(43.5);
  for (const item of items) {
    const box = (await item.boundingBox())!;
    if (SHOTS) appendFileSync(path.join(SHOTS, 'culvert-measurements.txt'), `${test.info().project.name} copy-menu | ${(await item.innerText()).split('\n')[0]} | ${box.width.toFixed(1)} x ${box.height.toFixed(1)}\n`);
  }
  const trigger = (await menu.boundingBox())!;
  if (SHOTS) appendFileSync(path.join(SHOTS, 'culvert-measurements.txt'), `${test.info().project.name} copy-trigger | Copy URL menu | ${trigger.width.toFixed(1)} x ${trigger.height.toFixed(1)}\n`);
  if (test.info().project.use.hasTouch) {
    expect(trigger.height).toBeGreaterThanOrEqual(43.5);
    expect(trigger.width).toBeGreaterThanOrEqual(43.5);
  }
  await expectNoHorizontalScroll(remote);
  await shoot(remote, `copy-dropdown-${remote.viewportSize()!.width}`, 'culvert-ui');
});

test.describe('QR code for the remote feed', () => {
  const sizes = async (page: Page, label: string, ...boxes: [string, Locator][]) => {
    const coarse = Boolean(test.info().project.use.hasTouch);
    for (const [name, el] of boxes) {
      const box = (await el.boundingBox())!;
      if (SHOTS) appendFileSync(path.join(SHOTS, 'culvert-measurements.txt'), `${test.info().project.name} ${label} | ${name} | ${box.width.toFixed(1)} x ${box.height.toFixed(1)}\n`);
      if (coarse) {
        expect(box.height, `${name} height`).toBeGreaterThanOrEqual(43.5);
        expect(box.width, `${name} width`).toBeGreaterThanOrEqual(43.5);
      }
    }
    await expectNoHorizontalScroll(page);
  };

  test('no QR control without a remote address', async ({ page }) => {
    await mockApi(page, { remoteFeed: false });
    await page.goto('');
    await expect(page.getByRole('button', { name: 'Copy URL' }).first()).toBeVisible({ timeout: 15_000 });
    await expect(page.getByRole('button', { name: /QR code/ })).toHaveCount(0);
  });

  test('feed card button, platform choice and a code for each platform in both themes', async ({ page }) => {
    const width = page.viewportSize()!.width;
    const requests: string[] = [];
    page.on('request', (r) => requests.push(r.url()));
    await mockApi(page, { remoteFeed: true });
    await page.goto('');
    const trigger = page.getByRole('button', { name: 'Show QR code for the remote feed' }).first();
    await expect(trigger).toBeVisible({ timeout: 15_000 });
    await sizes(page, 'qr-button', ['QR button', trigger]);
    await shoot(page, `qr-card-${width}`, 'culvert-ui');

    await trigger.click();
    const dialog = page.getByRole('dialog', { name: 'Add to your phone' });
    const ios = dialog.getByRole('button', { name: 'iPhone or iPad' });
    const android = dialog.getByRole('button', { name: 'Android' });
    await sizes(page, 'qr-choice', ['iPhone or iPad', ios], ['Android', android]);
    await shoot(page, `qr-choice-${width}`, 'culvert-ui');

    const before = requests.length;
    await ios.click();
    for (const [label, other] of [['ios', 'Android'], ['android', 'iPhone or iPad']] as const) {
      const code = dialog.getByRole('img', { name: /QR code to add The Daily Tech Show/ });
      await expect(code).toBeVisible();
      await expect(dialog.getByText(/Scan with your phone's camera/)).toBeVisible();
      await expect(dialog.getByText(/Follow a Show by URL/)).toHaveCount(label === 'ios' ? 1 : 0);
      const helper = dialog.getByText('The code and link contain the feed key. Share them only with people who may listen.');
      await expect(helper).toBeVisible();
      const view = page.viewportSize()!;
      for (const el of [code, helper, dialog.getByRole('button', { name: 'Copy link' }), dialog.getByRole('button', { name: `Switch to ${other}` })]) {
        const b = (await el.boundingBox())!;
        expect(b.x).toBeGreaterThanOrEqual(0);
        expect(b.x + b.width).toBeLessThanOrEqual(view.width);
        expect(b.y + b.height).toBeLessThanOrEqual(view.height);
      }
      if (label === 'ios') await shoot(page, `qr-dialog-${width}`);
      const box = (await code.boundingBox())!;
      expect(box.width).toBeLessThanOrEqual(width);
      expect(Math.abs(box.width - box.height)).toBeLessThan(1);
      await expect(code.locator('path').first()).toHaveAttribute('fill', '#ffffff');
      await sizes(page, `qr-${label}`, ['Switch', dialog.getByRole('button', { name: `Switch to ${other}` })], ['Copy link', dialog.getByRole('button', { name: 'Copy link' })]);
      await shoot(page, `qr-${label}-light-${width}`, 'culvert-ui');
      if (SHOTS) await code.screenshot({ path: path.join(SHOTS, 'culvert-ui', `qr-code-${label}-light-${width}.png`) });
      await dialog.getByRole('button', { name: `Switch to ${other}` }).click();
    }
    // Background app polling continues; none of it may leave the origin or carry the feed key.
    expect(requests.slice(before).filter((u) => !u.startsWith('http://127.0.0.1:') || /key=example|0123456789abcdef|podcast:|pcast:/.test(u))).toEqual([]);
  });

  test('with the relay add page the dialog has no platform step and one code', async ({ page }) => {
    const width = page.viewportSize()!.width;
    await mockApi(page, { remoteFeed: true, culvert: connectedBody('connected', { addPage: true }) });
    await page.goto('');
    const trigger = page.getByRole('button', { name: 'Show QR code for the remote feed' }).first();
    await expect(trigger).toBeVisible({ timeout: 15_000 });
    await trigger.click();
    const dialog = page.getByRole('dialog', { name: 'Add to your phone' });
    const code = dialog.getByRole('img', { name: /QR code to add The Daily Tech Show/ });
    await expect(code).toBeVisible();
    await expect(dialog.getByRole('button', { name: 'iPhone or iPad' })).toHaveCount(0);
    await expect(dialog.getByRole('button', { name: /^Switch to/ })).toHaveCount(0);
    await expect(dialog.getByText("Scan with your phone's camera, then pick your podcast app.")).toBeVisible();
    await expect(dialog.getByText('The code and link contain the feed key. Share them only with people who may listen.')).toBeVisible();
    const view = page.viewportSize()!;
    const copy = dialog.getByRole('button', { name: 'Copy link' });
    for (const el of [code, copy]) {
      const b = (await el.boundingBox())!;
      expect(b.x).toBeGreaterThanOrEqual(0);
      expect(b.x + b.width).toBeLessThanOrEqual(view.width);
      expect(b.y + b.height).toBeLessThanOrEqual(view.height);
    }
    await sizes(page, 'qr-add-page', ['Copy link', copy]);
    await shoot(page, `qr-add-page-${width}`, 'add-page');
  });

  test('dark theme keeps the code dark on white', async ({ page }) => {
    const width = page.viewportSize()!.width;
    await page.addInitScript(() => localStorage.setItem('theme', 'dark'));
    await mockApi(page, { remoteFeed: true });
    await page.goto('');
    await page.getByRole('button', { name: 'Show QR code for the remote feed' }).first().click();
    const dialog = page.getByRole('dialog', { name: 'Add to your phone' });
    await shoot(page, `qr-choice-dark-${width}`, 'culvert-ui');
    await dialog.getByRole('button', { name: 'iPhone or iPad' }).click();
    for (const [label, other] of [['ios', 'Android'], ['android', 'iPhone or iPad']] as const) {
      const code = dialog.getByRole('img', { name: /QR code to add/ });
      await expect(code).toBeVisible();
      await expect(code.locator('path').first()).toHaveAttribute('fill', '#ffffff');
      await expectNoHorizontalScroll(page);
      await shoot(page, `qr-${label}-dark-${width}`, 'culvert-ui');
      if (SHOTS) await code.screenshot({ path: path.join(SHOTS, 'culvert-ui', `qr-code-${label}-dark-${width}.png`) });
      await dialog.getByRole('button', { name: `Switch to ${other}` }).click();
    }
  });

  test('feed detail has the button beside the copy control', async ({ page }) => {
    await mockApi(page, { remoteFeed: true });
    await page.goto(`feeds/${SLUG}`);
    const trigger = page.getByRole('button', { name: 'Show QR code for the remote feed' });
    await expect(trigger).toBeVisible({ timeout: 15_000 });
    await sizes(page, 'qr-detail-button', ['QR button', trigger]);
    await shoot(page, `qr-detail-${page.viewportSize()!.width}`, 'culvert-ui');
  });
});

test('feed detail copy dropdown', async ({ page }) => {
  await mockApi(page, { remoteFeed: true });
  await page.goto(`feeds/${SLUG}`);
  const menu = page.getByRole('button', { name: /Copy feed URL/ }).first();
  await expect(menu).toHaveAttribute('aria-haspopup', 'menu', { timeout: 15_000 });
  await menu.click();
  await expect(page.getByRole('menuitem', { name: /Copy remote feed/ })).toBeVisible();
  await expectNoHorizontalScroll(page);
  await shoot(page, `copy-dropdown-detail-${page.viewportSize()!.width}`, 'culvert-ui');
});

// Viewport capture named <surface>-<width> in the shots directory itself.
async function surfaceShot(page: Page, surface: string, target: Locator) {
  await target.evaluate((el) => window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 80, behavior: 'instant' }));
  await page.waitForTimeout(250);
  await shoot(page, `${surface}-${page.viewportSize()!.width}`);
}

test('OPML export has two download buttons and the address choice with Culvert on', async ({ page }) => {
  await mockApi(page, { culvert: connectedBody('connected') });
  const section = await openSettings(page, 'authenticated-feeds', '[data-search-key="settings-section-data-management"]', (s) => s.getByLabel('Modified feeds use'), ['settings-section-data-management']);
  await expect(section.locator('select#opml-address')).toBeVisible();
  const buttons = [section.getByRole('button', { name: 'Modified feeds', exact: true }), section.getByRole('button', { name: 'Original feeds', exact: true })];
  for (const button of buttons) {
    await expect(button).toBeVisible();
    const box = (await button.boundingBox())!;
    if (SHOTS) appendFileSync(path.join(SHOTS, 'culvert-measurements.txt'), `${test.info().project.name} opml-button | ${await button.innerText()} | ${box.width.toFixed(1)} x ${box.height.toFixed(1)}\n`);
    if (test.info().project.use.hasTouch) expect(box.height).toBeGreaterThanOrEqual(43.5);
  }
  await expect(section.getByText('Copy URL')).toHaveCount(0);
  await measure(page, section, 'opml-option');
  await surfaceShot(page, 'opml', section.getByRole('heading', { name: 'OPML export' }));
});

test('OPML export hides the address choice while Culvert is off', async ({ page }) => {
  await mockApi(page, {});
  const section = await openSettings(page, 'authenticated-feeds', '[data-search-key="settings-section-data-management"]', (s) => s.getByRole('button', { name: 'Original feeds' }), ['settings-section-data-management']);
  await expect(section.getByLabel('Modified feeds use')).toHaveCount(0);
  await expect(section.getByText('Copy URL')).toHaveCount(0);
});

test('configuration import preview words a cleared key and a key held by the environment', async ({ page }) => {
  const preview = {
    previewToken: 'tok', scope: 'everything', settings: ['exampleApiKey', 'otherApiKey', 'exampleSetting'],
    changedSettings: [
      { kind: 'setting', key: 'exampleApiKey', secret: true, clearsCredential: true, blockedByEnvCredential: false },
      { kind: 'setting', key: 'otherApiKey', secret: true, clearsCredential: false, blockedByEnvCredential: true },
      { kind: 'setting', key: 'exampleSetting', secret: false, clearsCredential: false, blockedByEnvCredential: false },
    ],
    addedFeeds: [], updatedFeeds: [], skippedUnknownSettings: [], preservesTargetOnlyFeeds: true, warning: '', warnings: [], selectedFeedSlugs: [],
  };
  await mockApi(page, { preview });
  const section = await openSettings(page, 'authenticated-feeds', '[data-search-key="settings-section-data-management"]', (s) => s.getByLabel('Modified feeds use').or(s.getByRole('button', { name: 'Original feeds' })), ['settings-section-data-management']);
  const doc = { format: 'minuspod-runtime-config', formatVersion: 1, appVersion: '0.0.0', exportedAt: '2026-12-01T10:00:00Z', containsSecrets: true, settings: {}, feeds: [] };
  await section.locator('#config-import-file').setInputFiles({ name: 'example-config.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(doc)) });
  await expect(section.getByText('Selected: example-config.json')).toBeVisible();
  await section.getByRole('button', { name: 'Preview import' }).click();
  await expect(section.getByText('stored key will be cleared')).toBeVisible();
  await expect(section.getByText('not changed, key is set by the environment')).toBeVisible();
  await expect(section.getByText('Setting: exampleSetting', { exact: true })).toBeVisible();
  await expectNoHorizontalScroll(page);
  await surfaceShot(page, 'config-import', section.getByText(/^Preview: \d+ changed settings/));
});

for (const on of [true, false]) {
  test(`Culvert enable prompt ${on ? 'names' : 'omits'} review links while they are ${on ? 'on' : 'off'}`, async ({ page }) => {
    const width = page.viewportSize()!.width;
    await mockApi(page, { culvert: culvert({ feedAuthEnabled: false }), settings: { reviewLinksInNotes: { value: on, isDefault: !on } } });
    const section = await openCulvert(page);
    await section.getByRole('switch', { name: 'Use Culvert' }).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog.getByText(/Authenticated feeds will be turned on/)).toBeVisible();
    await expect(dialog.getByText(/Review links in episode notes are on/)).toHaveCount(on ? 1 : 0);
    await measure(page, dialog, `disclosure-review-${on ? 'on' : 'off'}`);
    await shoot(page, `culvert-disclosure-${on ? 'on' : 'off'}-${width}`);
  });
}

test('gPodder with remote addresses while Culvert is off', async ({ page }) => {
  const idle = { ...gpodderSettings.status, state: 'idle', lastSuccessAt: '2026-12-01T10:00:00Z', pushed: { phone: 3 }, warning: 'culvert_inactive' };
  const body = { ...gpodderSettings, enabled: true, serverUrl: 'https://sync.example.com', username: 'alice', passwordConfigured: true, address: 'remote', status: idle, defaults: { ...gpodderSettings.defaults, address: 'local' } };
  await mockApi(page, { gpodder: body });
  const section = await openSettings(page, 'gpodder-sync', '[data-search-key="settings-section-gpodder-sync"]', (s) => s.getByLabel('Addresses to send to gPodder'));
  await expect(section.getByRole('alert').filter({ hasText: 'Culvert is off or has no usable address' })).toBeVisible();
  await measure(page, section, 'gpodder-warning');
  await capture(page, 'gpodder-warning', section.getByText('Feed addresses', { exact: true }));
});

test('gPodder offers remote addresses while Culvert is active', async ({ page }) => {
  const body = { ...gpodderSettings, enabled: true, serverUrl: 'https://sync.example.com', username: 'alice', passwordConfigured: true, address: 'local', defaults: { ...gpodderSettings.defaults, address: 'local' } };
  await mockApi(page, { gpodder: body, culvert: connectedBody('connected') });
  const section = await openSettings(page, 'gpodder-sync', '[data-search-key="settings-section-gpodder-sync"]', (s) => s.getByLabel('Addresses to send to gPodder'));
  await expect(section.getByRole('option', { name: 'Remote addresses (Culvert)' })).toBeEnabled();
  await measure(page, section, 'gpodder-remote-choice');
});

test('Authenticated feeds toggle is locked while Culvert is on', async ({ page }) => {
  await mockApi(page, { culvert: connectedBody('connected'), settings: { feedAuthEnabled: { value: true, isDefault: false }, feedAuthKey: 'k'.repeat(64) } });
  const section = await openSettings(page, 'authenticated-feeds', '[data-search-key="settings-section-authenticated-feeds"]', (s) => s.getByRole('switch', { name: 'Require key in feed URLs' }));
  await expect(section.getByRole('switch', { name: 'Require key in feed URLs' })).toHaveAttribute('aria-disabled', 'true');
  await expect(section.getByText('Culvert needs feed keys, so this stays on while Culvert is on.')).toBeVisible();
  await capture(page, 'authfeeds-locked', section.getByText('Require key in feed URLs', { exact: true }));
});

test.describe('first-run Feed access step', () => {
  test('standard install', async ({ page }) => {
    await mockSetupApi(page, { state: baseState() });
    await page.goto('');
    await expect(page.getByRole('heading', { name: 'Feed access' })).toBeVisible({ timeout: 15_000 });
    await expect(page.getByRole('radio')).toHaveCount(3);
    await measure(page, page.locator('main, body').first(), 'setup-standard');
    await shoot(page, `setup-standard-${page.viewportSize()!.width}`, 'culvert-ui');
    await page.getByRole('radio', { name: /Culvert relay/ }).check({ force: true });
    await expect(page.getByText(/The official relay keeps no copy and no record of what you listen to\./)).toBeVisible();
    await measure(page, page.locator('body'), 'setup-standard-culvert');
    await shoot(page, `setup-standard-culvert-${page.viewportSize()!.width}`, 'culvert-ui');
  });

  test('Mac app', async ({ page }) => {
    await mockSetupApi(page, { state: baseState({ baseUrl: { value: 'http://example-mac.local:8000', source: 'app' } }) });
    await page.goto('');
    await expect(page.getByRole('radio', { name: /Culvert relay \(suggested\)/ })).toBeChecked({ timeout: 15_000 });
    await expect(page.getByRole('radio')).toHaveCount(2);
    await measure(page, page.locator('body'), 'setup-mac');
    await shoot(page, `setup-mac-${page.viewportSize()!.width}`, 'culvert-ui');
    await page.getByRole('radio', { name: /Local network only/ }).check({ force: true });
    await expect(page.getByText('http://example-mac.local:8000')).toBeVisible();
    await shoot(page, `setup-mac-local-${page.viewportSize()!.width}`, 'culvert-ui');
  });

  test('encryption not set up blocks the Culvert choice', async ({ page }) => {
    await mockSetupApi(page, { state: baseState(), culvert: { ...culvertOff, cryptoReady: false } });
    await page.goto('');
    await expect(page.getByText(/Needs secret encryption/)).toBeVisible({ timeout: 15_000 });
    await expect(page.getByRole('radio', { name: /Culvert relay/ })).toBeDisabled();
    await shoot(page, `setup-no-encryption-${page.viewportSize()!.width}`, 'culvert-ui');
  });
});

test('wider widths keep the Culvert section inside the viewport', async ({ page }) => {
  test.skip(page.viewportSize()!.width !== 1440, 'runs once, in the desktop project');
  await mockApi(page, { culvert: connectedBody('offline', { lastError: 'connect_TimeoutError' }) });
  for (const width of [466, 626, 890, 1024, 1280]) {
    await page.setViewportSize({ width, height: 900 });
    const section = await openCulvert(page);
    await measure(page, section, `width-${width}`);
    await capture(page, 'width-offline', section);
  }
});
