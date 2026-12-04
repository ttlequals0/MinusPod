import type { Page } from '@playwright/test';

// Root text size as a percentage, set before first paint. A style tag models the browser font setting for rem sizes only; px media queries are unaffected, as with the real setting.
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
