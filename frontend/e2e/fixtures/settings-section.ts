import { expect, type Locator, type Page } from '@playwright/test';
import { shoot } from './shots';

export const noOverflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

// Opens a Settings section by its anchor id and waits for its Save button.
export async function openSection(page: Page, anchor: string) {
  await page.addInitScript((a) => localStorage.setItem(`settings-section-${a}`, 'true'), anchor);
  await page.goto(`settings#${anchor}`);
  const section = page.locator(`[data-search-key="settings-section-${anchor}"]`);
  await expect(section.getByRole('button', { name: 'Save' })).toBeVisible({ timeout: 15_000 });
  await section.scrollIntoViewIfNeeded();
  await page.waitForTimeout(400);
  return section;
}

// On coarse pointers every control in the section is at least 44 px tall.
export async function expectTargets(page: Page, section: Locator) {
  const coarse = await page.evaluate(() => window.matchMedia('(pointer: coarse)').matches);
  if (!coarse) return;
  const failures: string[] = [];
  for (const el of await section.locator('button:visible, [role=switch]:visible, [role=menuitem]:visible, input:visible, select:visible').all()) {
    if (await el.getAttribute('aria-expanded') !== null) continue;
    const box = await el.boundingBox();
    if (box && box.height < 44) failures.push(`${(await el.innerText().catch(() => '')).trim() || (await el.getAttribute('aria-label')) || (await el.getAttribute('id'))}: ${box.height}px`);
  }
  expect(failures).toEqual([]);
}

// Scrolls so the given text sits near the top, then takes the viewport capture.
export async function capture(page: Page, section: Locator, name: string, anchor?: string) {
  const width = page.viewportSize()!.width;
  const target = anchor ? section.getByText(anchor, { exact: true }).first() : section;
  await target.evaluate((el) => window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 90, behavior: 'instant' }));
  await page.waitForTimeout(250);
  await shoot(page, `${name}-${width}`);
}
