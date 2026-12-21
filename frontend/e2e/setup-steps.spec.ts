import { appendFileSync } from 'node:fs';
import path from 'node:path';
import { test, expect, type Page } from '@playwright/test';
import { expectNoHorizontalScroll } from './fixtures/no-scroll';
import { KEY, baseState, mockSetupApi as mockApi, type SetupApiOptions as Opts } from './fixtures/setup-api';
import { SHOTS, shoot } from './fixtures/shots';

const PASSWORD = 'a-long-application-password';

// Fills the first-password form (and the setup token when asked for one) and submits it.
async function submitPassword(page: Page, token?: string) {
  if (token !== undefined) await page.getByLabel('Setup token').fill(token);
  await page.getByLabel('New password', { exact: true }).fill(PASSWORD);
  await page.getByLabel('Confirm password').fill(PASSWORD);
  await page.getByRole('button', { name: 'Set password' }).click();
}

const settle = (page: Page) => page.evaluate(
  () => document.fonts.ready.then(() => new Promise<void>((r) => requestAnimationFrame(() => requestAnimationFrame(() => r())))),
);

// No sideways scroll, controls inside the viewport, 44 px tall on coarse pointers; sizes go to the shots directory when it is set.
async function assertContract(page: Page, label: string) {
  const coarse = Boolean(test.info().project.use.hasTouch);
  const width = page.viewportSize()!.width;
  await expectNoHorizontalScroll(page);
  for (const el of await page.locator('input:visible, button:visible, a:visible, [role="textbox"]:visible').all()) {
    const box = (await el.boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(width + 0.5);
    // Inline links inside a sentence are exempt from the target rule.
    const inlineLink = await el.evaluate((n) => n.tagName === 'A' && n.closest('p, li') !== null);
    if (coarse && !inlineLink && (await el.getAttribute('role')) !== 'textbox') expect(box.height).toBeGreaterThanOrEqual(44);
    if (SHOTS) {
      const name = (await el.getAttribute('aria-label')) ?? (await el.innerText().catch(() => '')) ?? (await el.getAttribute('type'));
      appendFileSync(path.join(SHOTS, 'measurements.txt'), `${test.info().project.name} ${label} ${name || await el.getAttribute('type')}: ${box.width.toFixed(1)} x ${box.height.toFixed(1)}\n`);
    }
  }
}

const step = (page: Page, n: number, total: number) => expect(page.getByText(`Step ${n} of ${total}`, { exact: true })).toBeVisible();

test('generated token: help says to read the container log, then the steps follow with no cleanup screen', async ({ page }) => {
  const calls = await mockApi(page, { firstRun: 'generated' });
  await page.goto('');
  await expect(page.getByRole('heading', { name: 'Welcome to MinusPod' })).toBeVisible();
  await expect(page.locator('#setup-token-help code').first()).toHaveText('docker compose logs minuspod');
  await expect(page.locator('#setup-token-help')).toContainText('reverse proxy or from outside your local network');
  await expect(page.locator('#setup-token-help')).not.toContainText('docker-compose.cpu.yml');
  await expect(page.locator('#setup-token-help')).not.toContainText('.env');
  await assertContract(page, 'password-generated');
  await submitPassword(page, 'generated-token');
  await expect(page.getByRole('heading', { name: 'Feed access' })).toBeVisible();
  await expect(page.getByText('Password set.')).toHaveCount(0);
  expect(calls.some((c) => c.path === '/auth/password')).toBe(true);
});

test('no token needed: only password fields, new password focused, no token wording', async ({ page }) => {
  const calls = await mockApi(page, { firstRun: 'none' });
  await page.goto('');
  await expect(page.getByRole('heading', { name: 'Welcome to MinusPod' })).toBeVisible();
  await expect(page.getByLabel('New password', { exact: true })).toBeFocused();
  await expect(page.getByLabel('Setup token')).toHaveCount(0);
  await expect(page.getByText(/token|docker compose|\.env/i)).toHaveCount(0);
  await assertContract(page, 'password-no-token');
  await submitPassword(page);
  await expect(page.getByRole('heading', { name: 'Feed access' })).toBeVisible();
  expect(calls.find((c) => c.path === '/auth/password')).toBeTruthy();
});

test('env token: the done screen asks for docker compose up -d', async ({ page }) => {
  await mockApi(page, { firstRun: 'env' });
  await page.goto('');
  await expect(page.locator('#setup-token-help')).toContainText('MINUSPOD_SETUP_TOKEN');
  await submitPassword(page, 'env-token');
  await expect(page.getByText('Password set.')).toBeVisible();
  await expect(page.getByText('docker compose up -d', { exact: true })).toBeVisible();
  await expect(page.getByText(/restart MinusPod/)).toHaveCount(0);
  await assertContract(page, 'password-env-done');
  await page.getByRole('button', { name: 'Continue' }).click();
  await expect(page.getByRole('heading', { name: 'Feed access' })).toBeVisible();
});

test('address step: prefilled with the page origin, saved, then the next step', async ({ page }) => {
  const calls = await mockApi(page);
  await page.goto('');
  await step(page, 1, 2);
  await expect(page.getByLabel('Feed address')).toHaveValue(new URL(page.url()).origin);
  await assertContract(page, 'address');
  await page.getByLabel('Feed address').fill('https://pods.example.com');
  await page.getByRole('button', { name: 'Save and continue' }).click();
  await step(page, 2, 2);
  expect(calls.find((c) => c.path === '/settings/base-url')?.body).toEqual({ baseUrl: 'https://pods.example.com' });
});

test('address step: an invalid address shows the server message and stays', async ({ page }) => {
  await mockApi(page, { saveError: 'Feed address must start with http:// or https://' });
  await page.goto('');
  await page.getByLabel('Feed address').fill('pods.example.com');
  await page.getByRole('button', { name: 'Save and continue' }).click();
  await expect(page.getByRole('alert')).toHaveText('Feed address must start with http:// or https://');
  await step(page, 1, 2);
  await assertContract(page, 'address-error');
  await page.getByRole('button', { name: 'Skip for now' }).click();
  await step(page, 2, 2);
});

test('address step: an address from the environment is read-only and can be continued', async ({ page }) => {
  const calls = await mockApi(page, { state: baseState({ baseUrl: { value: 'https://env.example.com', source: 'env' } }) });
  await page.goto('');
  await expect(page.getByLabel('Feed address')).toHaveValue('https://env.example.com');
  await expect(page.getByLabel('Feed address')).not.toBeEditable();
  await expect(page.getByText('BASE_URL', { exact: true })).toBeVisible();
  await assertContract(page, 'address-env');
  await page.getByRole('button', { name: 'Continue' }).click();
  await step(page, 2, 2);
  expect(calls.some((c) => c.path === '/settings/base-url')).toBe(false);
});

test('key step: shows the key and Continue needs the checkbox', async ({ page }) => {
  const calls = await mockApi(page, { state: baseState({ encryptionKey: { source: 'generated', backupAcknowledged: false } }) });
  await page.goto('');
  await step(page, 1, 3);
  await page.getByRole('button', { name: 'Skip for now' }).click();
  await step(page, 2, 3);
  await expect(page.getByRole('textbox', { name: 'Encryption key' })).toHaveText(KEY);
  await expect(page.getByRole('button', { name: 'Continue' })).toBeDisabled();
  await assertContract(page, 'key');
  await page.getByRole('button', { name: 'Copy key' }).click();
  await step(page, 2, 3);
  await expect(page.getByRole('button', { name: 'Continue' })).toBeDisabled();
  expect(calls.some((c) => c.path === '/setup/encryption-key/acknowledge')).toBe(false);
  await page.getByLabel('I saved this key').check();
  await page.getByRole('button', { name: 'Continue' }).click();
  await step(page, 3, 3);
  expect(calls.some((c) => c.path === '/setup/encryption-key/acknowledge' && c.method === 'POST')).toBe(true);
});

const generatedKey = () => baseState({ encryptionKey: { source: 'generated', backupAcknowledged: false } });

test('key step: while the key loads the box and Continue stay disabled', async ({ page }) => {
  let release!: () => void;
  const keyGate = new Promise<void>((r) => { release = r; });
  const calls = await mockApi(page, { state: generatedKey(), keyGate });
  await page.goto('');
  await page.getByRole('button', { name: 'Skip for now' }).click();
  await expect(page.getByText('Loading the encryption key...')).toBeVisible();
  await expect(page.getByLabel('I saved this key')).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Continue' })).toBeDisabled();
  release();
  await expect(page.getByRole('textbox', { name: 'Encryption key' })).toHaveText(KEY);
  await expect(page.getByLabel('I saved this key')).toBeEnabled();
  expect(calls.some((c) => c.path === '/setup/encryption-key/acknowledge')).toBe(false);
});

test('key step: a failed load blocks the box, retry works', async ({ page }) => {
  const keyHealth = { failing: true };
  const calls = await mockApi(page, { state: generatedKey(), keyHealth });
  await page.goto('');
  await page.getByRole('button', { name: 'Skip for now' }).click();
  await expect(page.getByRole('alert')).toHaveText('Could not read the key');
  await expect(page.getByLabel('I saved this key')).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Continue' })).toBeDisabled();
  await assertContract(page, 'key-error');
  keyHealth.failing = false;
  await page.getByRole('button', { name: 'Try again' }).click();
  await expect(page.getByRole('textbox', { name: 'Encryption key' })).toHaveText(KEY);
  await expect(page.getByRole('alert')).toHaveCount(0);
  await page.getByLabel('I saved this key').check();
  await page.getByRole('button', { name: 'Continue' }).click();
  await step(page, 3, 3);
  expect(calls.filter((c) => c.path === '/setup/encryption-key/acknowledge')).toHaveLength(1);
});

test('key step: skipping after a failed load moves on without acknowledging', async ({ page }) => {
  const state = generatedKey();
  const calls = await mockApi(page, { state, keyHealth: { failing: true } });
  await page.goto('');
  await page.getByRole('button', { name: 'Skip for now' }).click();
  await expect(page.getByRole('alert')).toBeVisible();
  await page.getByRole('button', { name: 'Skip for now' }).click();
  await step(page, 3, 3);
  expect(calls.some((c) => c.path === '/setup/encryption-key/acknowledge')).toBe(false);
  expect(state.encryptionKey.backupAcknowledged).toBe(false);
});

test('finish: with no AI provider it completes setup and opens LLM provider', async ({ page }) => {
  const calls = await mockApi(page, { state: baseState({ llmConfigured: false }) });
  await page.goto('');
  await page.getByRole('button', { name: 'Skip for now' }).click();
  await step(page, 2, 2);
  await expect(page.getByText(/still needs an AI provider/)).toBeVisible();
  await assertContract(page, 'finish-no-llm');
  await page.getByRole('button', { name: 'Finish and choose a provider' }).click();
  await expect(page).toHaveURL(/\/settings#llm-provider$/);
  expect(calls.some((c) => c.path === '/setup/complete' && c.method === 'POST')).toBe(true);
});

test('finish: with a provider set up a plain Finish completes setup', async ({ page }) => {
  const calls = await mockApi(page);
  await page.goto('');
  await page.getByRole('button', { name: 'Skip for now' }).click();
  await assertContract(page, 'finish');
  await page.getByRole('button', { name: 'Finish' }).click();
  await expect(page.getByRole('heading', { name: 'Almost done' })).toHaveCount(0);
  expect(calls.some((c) => c.path === '/setup/complete')).toBe(true);
});

test('a status without setupComplete never requests /setup/state and shows the app', async ({ page }) => {
  const calls = await mockApi(page, { omitSetupComplete: true });
  await page.goto('add');
  await expect(page.getByText(/Step \d of \d/)).toHaveCount(0);
  await page.waitForLoadState('networkidle');
  expect(calls.filter((c) => c.path === '/setup/state')).toHaveLength(0);
});

test('a reload after finishing lands in the app', async ({ page }) => {
  await mockApi(page);
  await page.goto('');
  await page.getByRole('button', { name: 'Skip for now' }).click();
  await page.getByRole('button', { name: 'Finish' }).click();
  await expect(page.getByRole('heading', { name: 'Almost done' })).toHaveCount(0);
  await page.reload();
  await expect(page.getByText(/Step \d of \d/)).toHaveCount(0);
});

test('complete setup: no steps are shown', async ({ page }) => {
  await mockApi(page, { state: baseState({ complete: true }) });
  await page.goto('settings');
  await expect(page.getByRole('heading', { name: 'Settings', level: 1 })).toBeVisible();
  await expect(page.getByText(/Step \d of \d/)).toHaveCount(0);
});

// Review screenshots; written only when MINUSPOD_SHOTS names a directory.
test.describe('screenshots', () => {
  test.skip(!SHOTS, 'set MINUSPOD_SHOTS');
  const key = { source: 'generated' as const, backupAcknowledged: false };
  const shots: [string, Opts, (page: Page) => Promise<void>][] = [
    ['password-generated-token', { firstRun: 'generated' }, async (p) => { await expect(p.getByLabel('Setup token')).toBeVisible(); }],
    ['password-no-token', { firstRun: 'none' }, async (p) => { await expect(p.getByLabel('New password', { exact: true })).toBeFocused(); }],
    ['address', { state: baseState({ encryptionKey: key }) }, async (p) => { await step(p, 1, 3); }],
    ['address-env', { state: baseState({ baseUrl: { value: 'https://env.example.com', source: 'env' }, encryptionKey: key }) }, async (p) => { await expect(p.getByLabel('Feed address')).not.toBeEditable(); }],
    ['address-error', { state: baseState(), saveError: 'Feed address must start with http:// or https://' }, async (p) => {
      await p.getByLabel('Feed address').fill('pods.example.com');
      await p.getByRole('button', { name: 'Save and continue' }).click();
      await expect(p.getByRole('alert')).toBeVisible();
    }],
    ['key', { state: baseState({ encryptionKey: key }) }, async (p) => {
      await p.getByRole('button', { name: 'Skip for now' }).click();
      await expect(p.getByRole('textbox', { name: 'Encryption key' })).toHaveText(KEY);
      await p.getByLabel('I saved this key').check();
    }],
    ['key-error', { state: baseState({ encryptionKey: key }), keyHealth: { failing: true } }, async (p) => {
      await p.getByRole('button', { name: 'Skip for now' }).click();
      await expect(p.getByRole('alert')).toBeVisible();
    }],
    ['finish-no-llm', { state: baseState({ llmConfigured: false }) }, async (p) => {
      await p.getByRole('button', { name: 'Skip for now' }).click();
      await expect(p.getByRole('button', { name: 'Finish and choose a provider' })).toBeVisible();
    }],
    ['finish', { state: baseState() }, async (p) => {
      await p.getByRole('button', { name: 'Skip for now' }).click();
      await expect(p.getByRole('button', { name: 'Finish', exact: true })).toBeVisible();
    }],
  ];
  for (const [name, opts, drive] of shots) {
    for (const theme of ['light', 'dark'] as const) {
      test(`${name} ${theme}`, async ({ page }) => {
        await page.addInitScript((t) => localStorage.setItem('theme', t), theme);
        await mockApi(page, opts);
        await page.goto('');
        await drive(page);
        await settle(page);
        await assertContract(page, `${name}-${theme}`);
        await shoot(page, `${name}-${theme}-${page.viewportSize()!.width}`);
      });
    }
  }
});
