import { expect, type Page } from '@playwright/test';

// The page never scrolls sideways at the current viewport width.
export async function expectNoHorizontalScroll(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
}
