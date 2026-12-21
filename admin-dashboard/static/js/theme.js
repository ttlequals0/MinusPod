import { DEFAULT_THEME_ID, THEMES } from './themes-catalog.js';

const query = matchMedia('(prefers-color-scheme: dark)');
const changed = () => document.dispatchEvent(new Event('themechange'));

export const getThemeId = () => {
  const id = localStorage.getItem('themeId');
  return THEMES.some((t) => t.id === id) ? id : DEFAULT_THEME_ID;
};
// Same storage as the MinusPod app: an explicit light or dark choice, else the system preference.
export const getMode = () => {
  const stored = localStorage.getItem('theme');
  if (stored === 'light' || stored === 'dark') return stored;
  return query.matches ? 'dark' : 'light';
};

export function applyTheme() {
  const root = document.documentElement;
  root.dataset.theme = getThemeId();
  root.dataset.mode = getMode();
  const background = getComputedStyle(root).getPropertyValue('--background').trim();
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', `hsl(${background})`);
  changed();
}

export function setThemeId(id) {
  localStorage.setItem('themeId', id);
  applyTheme();
}

export function toggleMode() {
  localStorage.setItem('theme', getMode() === 'dark' ? 'light' : 'dark');
  applyTheme();
}

query.addEventListener('change', applyTheme);
