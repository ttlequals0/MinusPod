import { test, expect, type Page } from '@playwright/test';
import { expectNoHorizontalScroll } from './fixtures/no-scroll';
import { shoot } from './fixtures/shots';
import { KEY, baseState, mockSetupApi, type SetupApiOptions, type SetupState } from './fixtures/setup-api';

interface Opts {
  baseUrl?: SetupState['baseUrl'];
  keySource?: SetupState['encryptionKey']['source'];
  backupAcknowledged?: boolean;
  saveError?: string;
  media?: SetupApiOptions['media'];
}

// A finished install with a password set.
const mockApi = (page: Page, opts: Opts = {}) => mockSetupApi(page, {
  saveError: opts.saveError,
  media: opts.media,
  state: baseState({
    complete: true,
    ...(opts.baseUrl && { baseUrl: opts.baseUrl }),
    encryptionKey: { source: opts.keySource ?? 'none', backupAcknowledged: opts.backupAcknowledged ?? false },
  }),
});

// Opens the section by its anchor and waits out the 300 ms max-height animation before any click.
// `loaded` names the request that fills the new rows: its answer changes the section height, so wait for it first.
async function openSection(page: Page, anchor: string, title: string, loaded: string) {
  const answered = page.waitForResponse((r) => new URL(r.url()).pathname.endsWith(loaded));
  await page.goto(`settings#${anchor}`);
  await answered;
  const header = page.getByRole('button', { name: new RegExp(title) }).first();
  await header.scrollIntoViewIfNeeded();
  if ((await header.getAttribute('aria-expanded')) !== 'true') await header.click();
  await expect(header).toHaveAttribute('aria-expanded', 'true');
  await expect(page.locator(`#${anchor} > div`).last()).toHaveCSS('max-height', 'none');
}

const openFeeds = (page: Page) => openSection(page, 'authenticated-feeds', 'Authenticated feeds', '/system/status');
const openSecurity = (page: Page) => openSection(page, 'api-tokens', 'Security', '/setup/state');

test.describe('Settings > feed address', () => {
  test('edit and save', async ({ page }) => {
    const calls = await mockApi(page);
    await openFeeds(page);
    const input = page.getByLabel('Feed address');
    await expect(input).toHaveValue('http://localhost:8000');
    const save = page.getByRole('button', { name: 'Save feed address' });
    await expect(save).toBeDisabled();
    await input.fill('https://pods.example.com');
    await expect(save).toBeEnabled();
    await save.click();
    await expect(page.getByText('Feed address saved.')).toBeVisible();
    await expect(input).toHaveValue('https://pods.example.com');
    expect(calls.find((c) => c.path === '/settings/base-url')?.body).toEqual({ baseUrl: 'https://pods.example.com' });
    await expectNoHorizontalScroll(page);
  });

  test('a rejected address shows the server message', async ({ page }) => {
    await mockApi(page, { saveError: 'Feed address must start with http:// or https://' });
    await openFeeds(page);
    await page.getByLabel('Feed address').fill('pods.example.com');
    await page.getByRole('button', { name: 'Save feed address' }).click();
    await expect(page.getByRole('alert').filter({ hasText: 'Feed address must' })).toHaveText('Feed address must start with http:// or https://');
    await expect(page.getByText('Feed address saved.')).toHaveCount(0);
  });

  test('an address from the environment is read-only with a note', async ({ page }) => {
    await mockApi(page, { baseUrl: { value: 'https://env.example.com', source: 'env' } });
    await openFeeds(page);
    const input = page.getByLabel('Feed address');
    await expect(input).toHaveValue('https://env.example.com');
    await expect(input).not.toBeEditable();
    await expect(page.getByText('BASE_URL', { exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Save feed address' })).toHaveCount(0);
  });
});

test.describe('Settings > media address', () => {
  const PLACEHOLDER = 'https://media.example.com';

  async function expectTargets(page: Page) {
    const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
    if (!coarse) return;
    const block = page.locator('#authenticated-feeds');
    const small: string[] = [];
    for (const name of ['Media address', 'Send feed keys to the media address', 'Test media address']) {
      const el = block.getByRole(name.startsWith('Send') ? 'switch' : name.startsWith('Test') ? 'button' : 'textbox', { name });
      const box = await el.boundingBox();
      if (!box || box.height < 44) small.push(`${name}: ${box?.height}px`);
    }
    expect(small).toEqual([]);
  }

  test('edit, save, test and send keys after a warning', async ({ page }) => {
    const calls = await mockApi(page);
    await openFeeds(page);
    const input = page.getByRole('textbox', { name: 'Media address' });
    const save = page.getByRole('button', { name: 'Save media address' });
    await expect(save).toBeDisabled();
    await expect(page.getByRole('button', { name: 'Test media address' })).toBeDisabled();
    await input.fill(PLACEHOLDER);
    await save.click();
    await expect(page.getByText('Media address saved.')).toBeVisible();
    expect(calls.find((c) => c.path === '/settings/media-address' && c.method === 'PUT')?.body).toEqual({ mediaAddress: PLACEHOLDER });
    await page.getByRole('button', { name: 'Test media address' }).click();
    await expect(page.getByText('Both addresses return the same status, type, and length.')).toBeVisible();
    await page.getByText('Media address', { exact: true }).first().scrollIntoViewIfNeeded();
    await page.getByRole('heading', { name: 'Media address' }).evaluate((el) => window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 90, behavior: 'instant' }));
    await expectNoHorizontalScroll(page);
    await expectTargets(page);
    await shoot(page, `media-address-${page.viewportSize()!.width}`);
    await page.getByRole('switch', { name: 'Send feed keys to the media address' }).click();
    await expect(page.getByText(/receives every feed key in the links it serves/)).toBeVisible();
    await page.getByRole('button', { name: 'Send keys' }).click();
    await expect(page.getByRole('switch', { name: 'Send feed keys to the media address' })).toHaveAttribute('aria-checked', 'true');
    expect(calls.filter((c) => c.path === '/settings/media-address' && c.method === 'PUT').pop()?.body).toEqual({ sendFeedKeys: true });
    await expectNoHorizontalScroll(page);
  });

  test('a new host asks before keys follow it', async ({ page }) => {
    const calls = await mockApi(page, { media: { value: PLACEHOLDER, source: 'saved', sendFeedKeys: true } });
    await openFeeds(page);
    const input = page.getByRole('textbox', { name: 'Media address' });
    await input.fill('https://cdn.example.org');
    await page.getByRole('button', { name: 'Save media address' }).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog.getByRole('heading', { name: 'Send feed keys to cdn.example.org?' })).toBeVisible();
    await expectNoHorizontalScroll(page);
    const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
    for (const name of ['Cancel', 'Save with keys off', 'Send keys']) {
      const box = await dialog.getByRole('button', { name, exact: true }).boundingBox();
      expect(box).not.toBeNull();
      if (coarse) expect(box!.height).toBeGreaterThanOrEqual(44);
      expect(box!.x + box!.width).toBeLessThanOrEqual(page.viewportSize()!.width);
    }
    await shoot(page, `media-address-host-change-${page.viewportSize()!.width}`);
    await dialog.getByRole('button', { name: 'Save with keys off' }).click();
    await expect(dialog).toHaveCount(0);
    expect(calls.filter((c) => c.path === '/settings/media-address' && c.method === 'PUT').pop()?.body)
      .toEqual({ mediaAddress: 'https://cdn.example.org', sendFeedKeys: false });
    await expect(page.getByRole('switch', { name: 'Send feed keys to the media address' })).toHaveAttribute('aria-checked', 'false');
  });

  test('confirming sends the address with keys on', async ({ page }) => {
    const calls = await mockApi(page, { media: { value: PLACEHOLDER, source: 'saved', sendFeedKeys: true } });
    await openFeeds(page);
    await page.getByRole('textbox', { name: 'Media address' }).fill('https://cdn.example.org');
    await page.getByRole('button', { name: 'Save media address' }).click();
    await page.getByRole('dialog').getByRole('button', { name: 'Send keys' }).click();
    await expect(page.getByText('Media address saved.')).toBeVisible();
    expect(calls.filter((c) => c.path === '/settings/media-address' && c.method === 'PUT').pop()?.body)
      .toEqual({ mediaAddress: 'https://cdn.example.org', sendFeedKeys: true });
  });

  test('a mismatch names what differs', async ({ page }) => {
    await mockApi(page, { media: { value: PLACEHOLDER, source: 'saved', sendFeedKeys: false, test: { result: 'mismatch', differs: ['status', 'length'] } } });
    await openFeeds(page);
    await page.getByRole('button', { name: 'Test media address' }).click();
    await expect(page.getByText('The addresses answer differently: status, length.')).toBeVisible();
  });

  test('an address from the environment is read-only with a note', async ({ page }) => {
    await mockApi(page, { media: { value: PLACEHOLDER, source: 'env', sendFeedKeys: false } });
    await openFeeds(page);
    const input = page.getByRole('textbox', { name: 'Media address' });
    await expect(input).not.toBeEditable();
    await expect(page.getByText('MEDIA_BASE_URL', { exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Save media address' })).toHaveCount(0);
    await expectNoHorizontalScroll(page);
  });
});

test.describe('Settings > Security encryption key', () => {
  test('show and hide the key, with a reminder until it is acknowledged', async ({ page }) => {
    const calls = await mockApi(page, { keySource: 'generated', backupAcknowledged: false });
    await openSecurity(page);
    await expect(page.getByText(/You have not confirmed that you saved this key/)).toBeVisible();
    expect(calls.some((c) => c.path === '/setup/encryption-key')).toBe(false);
    await page.getByRole('button', { name: 'Show encryption key' }).click();
    await expect(page.getByRole('textbox', { name: 'Encryption key' })).toHaveText(KEY);
    await expectNoHorizontalScroll(page);
    await page.getByRole('button', { name: 'Hide encryption key' }).click();
    await expect(page.getByRole('textbox', { name: 'Encryption key' })).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Show encryption key' })).toBeVisible();
  });

  test('no reminder once the backup is acknowledged', async ({ page }) => {
    await mockApi(page, { keySource: 'generated', backupAcknowledged: true });
    await openSecurity(page);
    await expect(page.getByRole('button', { name: 'Show encryption key' })).toBeVisible();
    await expect(page.getByText(/You have not confirmed that you saved this key/)).toHaveCount(0);
  });

  for (const keySource of ['env', 'none'] as const) {
    test(`no key control when the key source is ${keySource}`, async ({ page }) => {
      await mockApi(page, { keySource });
      await openSecurity(page);
      await expect(page.getByRole('heading', { name: 'Provider key encryption' })).toBeVisible();
      await expect(page.getByRole('button', { name: 'Show encryption key' })).toHaveCount(0);
    });
  }
});
