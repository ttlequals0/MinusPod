import { test, expect, type Page, type Route } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import path from 'node:path';

// Screenshots are written only when MINUSPOD_SHOTS names a directory.
const SHOTS = process.env.MINUSPOD_SHOTS;

async function mockApi(page: Page) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');
    let body: unknown;
    if (p === '/auth/status') body = { passwordSet: true, authenticated: true };
    else if (p === '/patterns') body = { patterns: [] };
    else if (p === '/sponsors') body = { sponsors: [] };
    if (body === undefined) return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not mocked"}' });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

test('import dialog mode selector describes each mode and fits the viewport', async ({ page }, info) => {
  await mockApi(page);
  await page.goto('patterns');
  await page.getByRole('button', { name: 'Import', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Import patterns' });
  await expect(dialog).toBeVisible();
  await expect(page.getByText(/Could not load patterns|could not be refreshed/)).toHaveCount(0);

  const select = dialog.getByLabel('Mode');
  await expect(select.locator('option')).toHaveText([
    'Supplement: add only missing patterns',
    'Merge: update identical patterns, add the rest',
    'Replace: delete all patterns, then import',
  ]);
  const box = (await select.boundingBox())!;
  const panel = (await dialog.boundingBox())!;
  expect(box.x).toBeGreaterThanOrEqual(panel.x);
  expect(box.x + box.width).toBeLessThanOrEqual(panel.x + panel.width + 1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);

  if (SHOTS) {
    mkdirSync(SHOTS, { recursive: true });
    await page.screenshot({ path: path.join(SHOTS, `import-dialog-${info.project.name}.png`), fullPage: false });
  }
});
