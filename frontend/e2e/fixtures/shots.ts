import { mkdirSync } from 'node:fs';
import path from 'node:path';
import type { Page } from '@playwright/test';

// Screenshots are written only when MINUSPOD_SHOTS names a directory.
export const SHOTS = process.env.MINUSPOD_SHOTS;

// The file to write for a path under the shots directory, created on the way; null when shots are off.
export function shotPath(rel: string): string | null {
  if (!SHOTS) return null;
  const file = path.join(SHOTS, rel);
  mkdirSync(path.dirname(file), { recursive: true });
  return file;
}

// Viewport-only capture, never full page, so a coarse-pointer emulation is kept.
export async function shoot(page: Page, name: string, dir = '') {
  const file = shotPath(path.join(dir, `${name}.png`));
  if (file) await page.screenshot({ path: file, fullPage: false });
}
