import type { Page } from '@playwright/test';

// Root text size as a percentage, set before first paint; rem sizes scale and px media queries do not, as with the browser setting.
export async function setTextScale(page: Page, percent: number) {
  if (percent === 100) return;
  await page.addInitScript((pct) => {
    const apply = () => {
      const style = document.createElement('style');
      style.textContent = `html { font-size: ${pct}% !important; }`;
      document.head.appendChild(style);
    };
    document.addEventListener('DOMContentLoaded', apply);
  }, percent);
}
