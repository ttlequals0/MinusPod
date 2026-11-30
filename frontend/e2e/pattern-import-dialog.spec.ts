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
    'Supplement: add missing',
    'Merge: update and add',
    'Replace: keep file only',
  ]);
  const box = (await select.boundingBox())!;
  const panel = (await dialog.boundingBox())!;
  expect(box.x).toBeGreaterThanOrEqual(panel.x);
  expect(box.x + box.width).toBeLessThanOrEqual(panel.x + panel.width + 1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);

  // Each closed label must fit the select's content box; a select does not report its own overflow.
  for (const value of ['supplement', 'merge', 'replace']) {
    await select.selectOption(value);
    const fit = await select.evaluate((el) => {
      const sel = el as HTMLSelectElement;
      const cs = getComputedStyle(sel);
      const ctx = document.createElement('canvas').getContext('2d')!;
      ctx.font = `${cs.fontStyle} ${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
      const text = sel.selectedOptions[0].textContent ?? '';
      const room = sel.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
      return { text, width: ctx.measureText(text).width, room };
    });
    expect(fit.width, `${fit.text} clipped in ${info.project.name}`).toBeLessThanOrEqual(fit.room);
  }
  await select.selectOption('replace');

  if (SHOTS) {
    mkdirSync(SHOTS, { recursive: true });
    await page.screenshot({ path: path.join(SHOTS, `import-closed-select-${info.project.name}.png`), fullPage: false });
    // A native popup is not captured, so list the options by giving the select a row count for one shot.
    await select.evaluate((el) => { (el as HTMLSelectElement).size = 3; });
    await page.screenshot({ path: path.join(SHOTS, `import-option-list-${info.project.name}.png`), fullPage: false });
    await select.evaluate((el) => { (el as HTMLSelectElement).size = 0; });
  }

  const closeHeight = (await dialog.getByRole('button', { name: 'Close', exact: true }).last().boundingBox())!.height;
  await dialog.getByLabel('Pattern JSON file').setInputFiles({
    name: 'p.json', mimeType: 'application/json', buffer: Buffer.from('{"patterns":[{"scope":"global","text_template":"x"}]}'),
  });
  await dialog.getByRole('button', { name: 'Import', exact: true }).click();
  const confirm = page.getByRole('dialog', { name: 'Delete patterns that are not in the file?' });
  await expect(confirm).toBeVisible();
  const cancel = (await confirm.getByRole('button', { name: 'Cancel' }).boundingBox())!;
  const go = (await confirm.getByRole('button', { name: 'Delete and import' }).boundingBox())!;
  expect(Math.abs(cancel.y - go.y)).toBeLessThanOrEqual(2);
  expect(Math.abs(cancel.height - go.height)).toBeLessThanOrEqual(1);
  expect(go.height).toBeLessThanOrEqual(closeHeight + 1);
  if (info.project.use.hasTouch) expect(Math.min(cancel.height, go.height)).toBeGreaterThanOrEqual(44);
  await expect(confirm).toContainText('Unchanged patterns keep their fingerprints and corrections.');
  const cbox = (await confirm.boundingBox())!;
  const vp = page.viewportSize()!;
  expect(cbox.x).toBeGreaterThanOrEqual(0);
  expect(cbox.x + cbox.width).toBeLessThanOrEqual(vp.width);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  if (SHOTS) await page.screenshot({ path: path.join(SHOTS, `import-confirm-${info.project.name}.png`), fullPage: false });
});
