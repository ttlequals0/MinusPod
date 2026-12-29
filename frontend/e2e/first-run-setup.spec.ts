import { test, expect, type Page } from '@playwright/test';
import { apiPath, fulfillJson, notMocked } from './fixtures/api-mock';
import { expectNoHorizontalScroll } from './fixtures/no-scroll';
import { settingsFixture } from './fixtures/settings-page';
import { SHOTS, shoot } from './fixtures/shots';

type Access = 'none' | 'token' | 'unavailable';
type Put = { status: number; body: unknown };

const PASSWORD = 'a-long-application-password';
const WRONG_TOKEN: Put = { status: 403, body: { error: 'Remote setup requires a setup token', status: 403 } };
const ALL_WIDTHS = [320, 390, 466, 626, 768, 890, 1024, 1280, 1440];

// Mocked /api/v1; `where` picks a new install (first-run screen) or a running app with no password (Settings).
async function mockApi(page: Page, where: 'first-run' | 'settings', access: Access, put: Put = { status: 200, body: {} }) {
  let passwordSet = false;
  const seen: { token: string | undefined; body: unknown }[] = [];
  await page.route('**/api/v1/**', async (route) => {
    const req = route.request();
    const p = apiPath(route);
    const json = (status: number, body: unknown) => fulfillJson(route, status, body);
    if (p === '/auth/status') {
      if (passwordSet) return json(200, { passwordSet: true, authenticated: where === 'settings', setupRequired: false, setupAccess: null, setupComplete: where === 'settings' ? true : null });
      return json(200, {
        passwordSet: false, authenticated: where === 'settings', setupRequired: where === 'first-run', setupAccess: access,
      });
    }
    if (p === '/auth/password' && req.method() === 'PUT') {
      seen.push({ token: req.headers()['x-minuspod-setup-token'], body: req.postDataJSON() });
      if (put.status === 200) passwordSet = true;
      return json(put.status, put.body);
    }
    if (where === 'settings' && p === '/settings') return json(200, settingsFixture());
    return where === 'first-run' ? json(503, { error: 'Set the application password before using the API' }) : notMocked(route);
  });
  return seen;
}

const heading = (page: Page) => page.getByRole('heading', { name: 'Welcome to MinusPod' });

async function fillAndSubmit(page: Page, token?: string, passwordLabel = 'New password') {
  if (token !== undefined) await page.getByLabel('Setup token').fill(token);
  await page.getByLabel(passwordLabel, { exact: true }).fill(PASSWORD);
  await page.getByLabel('Confirm password').fill(PASSWORD);
  await page.getByRole('button', { name: 'Set password' }).click();
  if (passwordLabel === 'Set password') {
    await page.getByRole('dialog').getByRole('button', { name: 'Set password' }).click();
  }
}

// No sideways scroll, controls inside the viewport, 44 px tall on coarse pointers; scoped to `scope` when given.
async function assertContract(page: Page, scope = 'body') {
  const coarse = Boolean(test.info().project.use.hasTouch);
  const width = page.viewportSize()!.width;
  await expectNoHorizontalScroll(page);
  for (const el of await page.locator(scope).locator('input:visible, button:visible, a:visible').all()) {
    const box = (await el.boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(width);
    if (coarse) expect(box.height).toBeGreaterThanOrEqual(44);
  }
}

// Fonts loaded and two frames painted, so a capture never lands on a half-rastered tile after a resize or scroll.
const settle = (page: Page) => page.evaluate(
  () => document.fonts.ready.then(() => new Promise<void>((r) => requestAnimationFrame(() => requestAnimationFrame(() => r())))),
);

const openSecurity = async (page: Page) => {
  await page.goto('settings#api-tokens');
  await expect(page.getByText('No password set. The app is publicly accessible.')).toBeVisible();
};

test('token needed: shows the token field, sends the header and reminds to remove it', async ({ page }) => {
  const seen = await mockApi(page, 'first-run', 'token');
  await page.goto('');
  await expect(heading(page)).toBeVisible();
  await expect(page.getByText('This is a new install. Set an application password before you use it.')).toBeVisible();
  await assertContract(page);
  await fillAndSubmit(page, 'one-time-token');
  await expect(page.getByText('Password set.')).toBeVisible();
  await expect(page.getByText(/Remove\s+MINUSPOD_SETUP_TOKEN/)).toBeVisible();
  expect(seen).toEqual([{ token: 'one-time-token', body: { currentPassword: '', newPassword: PASSWORD } }]);
  await assertContract(page);
  await page.getByRole('button', { name: 'Continue' }).click();
  await expect(heading(page)).toHaveCount(0);
});

test('no token needed: no token field and no reminder', async ({ page }) => {
  const seen = await mockApi(page, 'first-run', 'none');
  await page.goto('');
  await expect(heading(page)).toBeVisible();
  await expect(page.getByLabel('Setup token')).toHaveCount(0);
  await assertContract(page);
  await fillAndSubmit(page);
  await expect(heading(page)).toHaveCount(0);
  expect(seen[0].token).toBeUndefined();
});

test('no token configured: no form, two ways forward and a docs link', async ({ page }) => {
  await mockApi(page, 'first-run', 'unavailable');
  await page.goto('');
  await expect(heading(page)).toBeVisible();
  await expect(page.getByLabel('New password')).toHaveCount(0);
  await expect(page.getByText('Open MinusPod in a browser on the server itself.')).toBeVisible();
  await expect(page.getByRole('link', { name: 'Installation guide' })).toHaveAttribute('href', /docs\/installation\.md$/);
  await assertContract(page);
});

test('wrong token: inline error and the form keeps its values', async ({ page }) => {
  await mockApi(page, 'first-run', 'token', WRONG_TOKEN);
  await page.goto('');
  await fillAndSubmit(page, 'wrong');
  await expect(page.getByRole('alert')).toHaveText('That setup token is not correct.');
  await expect(page.getByLabel('New password')).toHaveValue(PASSWORD);
  await assertContract(page);
});

test('password rules match Settings > Security', async ({ page }) => {
  await mockApi(page, 'first-run', 'none');
  await page.goto('');
  await page.getByLabel('New password').fill('short');
  await page.getByLabel('Confirm password').fill('other');
  await page.getByRole('button', { name: 'Set password' }).click();
  await expect(page.getByRole('alert')).toHaveText('Passwords do not match.');
  await page.getByLabel('Confirm password').fill('short');
  await page.getByRole('button', { name: 'Set password' }).click();
  await expect(page.getByRole('alert')).toHaveText('Password must be at least 12 characters.');
});

test('a failed status call still renders the app instead of the setup screen', async ({ page }) => {
  await page.route('**/api/v1/**', (route) => route.fulfill({ status: 503, contentType: 'application/json', body: '{"error":"down"}' }));
  await page.goto('settings');
  await expect(page.getByRole('heading', { name: 'Settings', level: 1 })).toBeVisible();
  await expect(heading(page)).toHaveCount(0);
});

test.describe('Settings > Security first password', () => {
  test('token needed: field, header and reminder', async ({ page }) => {
    const seen = await mockApi(page, 'settings', 'token');
    await openSecurity(page);
    await expect(page.getByLabel('Setup token')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Set password' })).toBeDisabled();
    await assertContract(page, '#api-tokens');
    await fillAndSubmit(page, 'one-time-token', 'Set password');
    await expect(page.getByRole('status').filter({ hasText: 'Password set.' })).toContainText('Remove MINUSPOD_SETUP_TOKEN from .env');
    expect(seen).toEqual([{ token: 'one-time-token', body: { currentPassword: '', newPassword: PASSWORD } }]);
  });

  test('wrong token: inline error', async ({ page }) => {
    await mockApi(page, 'settings', 'token', WRONG_TOKEN);
    await openSecurity(page);
    await fillAndSubmit(page, 'wrong', 'Set password');
    await expect(page.getByRole('alert').filter({ hasText: 'setup token' })).toHaveText('That setup token is not correct.');
    await assertContract(page, '#api-tokens');
  });

  test('no token configured: guidance replaces the form', async ({ page }) => {
    await mockApi(page, 'settings', 'unavailable');
    await openSecurity(page);
    await expect(page.getByLabel('Set password', { exact: true })).toHaveCount(0);
    await expect(page.getByText('Open MinusPod in a browser on the server itself.')).toBeVisible();
    await expect(page.getByRole('link', { name: 'Installation guide' })).toHaveAttribute('href', /docs\/installation\.md$/);
    await assertContract(page, '#api-tokens');
  });

  test('no token needed: no token field', async ({ page }) => {
    await mockApi(page, 'settings', 'none');
    await openSecurity(page);
    await expect(page.getByLabel('Set password', { exact: true })).toBeVisible();
    await expect(page.getByLabel('Setup token')).toHaveCount(0);
  });
});

// Review screenshots; written only when MINUSPOD_SHOTS names a directory. The touch tablet project adds the in-between widths.
test.describe('screenshots', () => {
  test.skip(!SHOTS, 'set MINUSPOD_SHOTS');
  const states: [string, 'first-run' | 'settings', Access, Put | undefined][] = [
    ['first-run-none', 'first-run', 'none', undefined],
    ['first-run-token', 'first-run', 'token', undefined],
    ['first-run-unavailable', 'first-run', 'unavailable', undefined],
    ['first-run-wrong-token', 'first-run', 'token', WRONG_TOKEN],
    ['security-token', 'settings', 'token', undefined],
    ['security-wrong-token', 'settings', 'token', WRONG_TOKEN],
    ['security-unavailable', 'settings', 'unavailable', undefined],
  ];
  for (const [name, where, access, put] of states) {
    for (const theme of ['light', 'dark'] as const) {
      test(`${name} ${theme}`, async ({ page }) => {
        await page.addInitScript((t) => localStorage.setItem('theme', t), theme);
        await mockApi(page, where, access, put);
        if (where === 'settings') await openSecurity(page);
        else {
          await page.goto('');
          await expect(heading(page)).toBeVisible();
        }
        if (name.endsWith('wrong-token')) {
          await fillAndSubmit(page, 'wrong', where === 'settings' ? 'Set password' : 'New password');
          await expect(page.getByRole('alert').filter({ hasText: 'setup token' })).toBeVisible();
        }
        const own = page.viewportSize()!.width;
        for (const width of [own, ...(test.info().project.name === 'tablet-768' ? ALL_WIDTHS.filter((w) => w !== own && w > 320 && w < 1440) : [])]) {
          await page.setViewportSize({ width, height: width < 768 ? 844 : 1000 });
          if (where === 'settings') {
            const section = page.locator('#api-tokens');
            await (access === 'unavailable' ? section.getByRole('link', { name: 'Installation guide' }) : section.getByRole('button', { name: 'Set password' })).scrollIntoViewIfNeeded();
          }
          await settle(page);
          if (access !== 'unavailable') {
            const submit = page.getByRole('button', { name: 'Set password' });
            await expect(submit).toHaveText('Set password');
            await expect(submit).toHaveCSS('border-radius', '4px');
          }
          await shoot(page, `${name}-${theme}-${width}`);
        }
      });
    }
  }
});
