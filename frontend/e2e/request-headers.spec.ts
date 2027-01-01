import { test, expect, type Locator, type Page, type Route } from '@playwright/test';
import { settingsFixture } from './fixtures/settings-page';
import { shoot } from './fixtures/shots';
import { processingTimeouts, providers, sharedStub } from './fixtures/stubs';

const SECRET = 'placeholder-secret-value';
const ID_VALUE = 'placeholder-id-value';

interface Mock { names: string[]; puts: Array<Record<string, unknown>>; failNext: string | null }

async function mockApi(page: Page, initial: string[]): Promise<Mock> {
  const mock: Mock = { names: [...initial], puts: [], failNext: null };
  await page.route('**/api/v1/**', async (route: Route) => {
    const req = route.request();
    const p = new URL(req.url()).pathname.replace(/^.*\/api\/v1/, '');
    const reply = (status: number, body: unknown) =>
      route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
    if (p === '/settings/providers/anthropic' && req.method() === 'PUT') {
      const body = req.postDataJSON() as { headers?: Record<string, string | null> };
      mock.puts.push(body);
      if (mock.failNext) { const error = mock.failNext; mock.failNext = null; return reply(400, { error }); }
      for (const [name, value] of Object.entries(body.headers ?? {})) {
        mock.names = mock.names.filter((n) => n !== name);
        if (value !== null) mock.names.push(name);
      }
      mock.names.sort();
      return reply(200, { configured: true, source: 'db', headerNames: mock.names });
    }
    let body: unknown;
    if (p === '/settings') body = { ...settingsFixture(), llmProvider: { value: 'anthropic', isDefault: false } };
    else if (p === '/settings/providers') body = { ...providers, anthropic: { configured: true, source: 'db', headerNames: mock.names } };
    else if (p === '/settings/whisper-models') body = { models: [] };
    else if (p === '/settings/processing-timeouts') body = processingTimeouts;
    else if (p === '/settings/webhooks') body = { webhooks: [] };
    else if (p === '/auth/tokens') body = { tokens: [] };
    else if (p.endsWith('/problems')) body = { count: 0, threshold: 3, problems: [] };
    else if (p === '/feeds') body = { feeds: [], lastRefreshCompletedAt: null };
    body ??= sharedStub(p);
    if (body === undefined) return reply(404, { error: 'not mocked' });
    return reply(200, body);
  });
  return mock;
}

async function openEditor(page: Page) {
  await page.goto('settings');
  await page.getByRole('button', { name: /^AI and transcription/ }).click();
  const toggle = page.getByRole('button', { name: /^Custom request headers/ }).first();
  await toggle.scrollIntoViewIfNeeded();
  await toggle.click();
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  return toggle;
}

const noOverflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

// Put the disclosure just under the sticky header and let the caret finish turning.
async function settleForShot(page: Page, toggle: Locator) {
  await toggle.evaluate((el) => { el.scrollIntoView({ block: 'start' }); window.scrollBy(0, -80); });
  await page.waitForTimeout(400);
}

test.use({ colorScheme: 'light' });

test('editor lists names only, fits without horizontal scroll, and controls meet the touch floor', async ({ page }, info) => {
  await mockApi(page, ['CF-Access-Client-Id', 'CF-Access-Client-Secret']);
  const toggle = await openEditor(page);
  await expect(toggle).toHaveText('Custom request headers (2)');
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  const controls = [
    page.getByLabel('Header name').first(),
    page.getByLabel('Value', { exact: true }).first(),
    page.getByRole('button', { name: 'Add', exact: true }).first(),
    page.getByRole('button', { name: 'Remove header CF-Access-Client-Id' }),
    toggle,
  ];
  if (info.project.name !== 'desktop-1440') expect(coarse).toBe(true);
  if (coarse) {
    const heights: number[] = [];
    for (const control of controls) {
      const box = (await control.boundingBox())!;
      heights.push(Math.round(box.height * 10) / 10);
      expect(box.height).toBeGreaterThanOrEqual(44);
    }
    console.log(`${info.project.name} heights name/value/add/remove/toggle: ${heights.join(' / ')}`);
    const addBox = (await controls[2].boundingBox())!;
    expect(addBox.width).toBeGreaterThanOrEqual(44);
  }
  expect(await noOverflow(page)).toBe(true);
  await settleForShot(page, toggle);
  await shoot(page, `request-headers-${info.project.name}`, 'headers');
});

test('add and remove save one header per request and never render a value', async ({ page }) => {
  const mock = await mockApi(page, ['CF-Access-Client-Id']);
  await openEditor(page);
  await page.getByLabel('Header name').first().fill('CF-Access-Client-Secret');
  await page.getByLabel('Value', { exact: true }).first().fill(SECRET);
  await page.getByRole('button', { name: 'Add', exact: true }).first().click();
  await expect(page.getByText('CF-Access-Client-Secret', { exact: true })).toBeVisible();
  expect(mock.puts).toEqual([{ headers: { 'CF-Access-Client-Secret': SECRET } }]);
  await expect(page.getByLabel('Header name').first()).toBeFocused();
  await expect(page.getByLabel('Value', { exact: true }).first()).toHaveValue('');
  expect(await page.evaluate((v) => document.documentElement.outerHTML.includes(v), SECRET)).toBe(false);
  await expect(page.getByRole('button', { name: /^Custom request headers/ }).first()).toHaveText('Custom request headers (2)');

  await page.getByRole('button', { name: 'Remove header CF-Access-Client-Id' }).click();
  await expect(page.getByText('CF-Access-Client-Id', { exact: true })).toHaveCount(0);
  expect(mock.puts[1]).toEqual({ headers: { 'CF-Access-Client-Id': null } });
  await expect(page.getByRole('button', { name: 'Remove header CF-Access-Client-Secret' })).toBeFocused();
  expect(await noOverflow(page)).toBe(true);
});

test('a rejected header shows the API message inline and keeps the form', async ({ page }) => {
  const mock = await mockApi(page, []);
  await openEditor(page);
  mock.failNext = 'Header name Host controls request framing and cannot be set.';
  await page.getByLabel('Header name').first().fill('Host');
  await page.getByLabel('Value', { exact: true }).first().fill(ID_VALUE);
  await page.getByRole('button', { name: 'Add', exact: true }).first().click();
  await expect(page.getByRole('alert').filter({ hasText: 'cannot be set' })).toBeVisible();
  await expect(page.getByLabel('Header name').first()).toHaveValue('Host');
  expect(await noOverflow(page)).toBe(true);
});

test('dark theme at phone width', async ({ page }, info) => {
  test.skip(info.project.name !== 'phone-390', 'one dark capture');
  await page.emulateMedia({ colorScheme: 'dark' });
  await mockApi(page, ['CF-Access-Client-Id', 'CF-Access-Client-Secret']);
  await openEditor(page);
  await settleForShot(page, page.getByRole('button', { name: /^Custom request headers/ }).first());
  await shoot(page, 'request-headers-phone-390-dark', 'headers');
});
