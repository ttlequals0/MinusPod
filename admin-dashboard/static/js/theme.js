import { DEFAULT_THEME_ID, THEMES } from './themes-catalog.js';

const query = matchMedia('(prefers-color-scheme: dark)');

export const getThemeId = () => {
  const id = localStorage.getItem('themeId');
  return THEMES.some((t) => t.id === id) ? id : DEFAULT_THEME_ID;
};
export const getModeChoice = () => {
  const stored = localStorage.getItem('theme');
  return stored === 'light' || stored === 'dark' ? stored : 'system';
};

export function applyTheme() {
  const root = document.documentElement;
  const choice = getModeChoice();
  root.dataset.theme = getThemeId();
  root.dataset.mode = choice === 'system' ? (query.matches ? 'dark' : 'light') : choice;
  const background = getComputedStyle(root).getPropertyValue('--background').trim();
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', `hsl(${background})`);
}

export function setThemeId(id) {
  localStorage.setItem('themeId', id);
  applyTheme();
}

export function setModeChoice(choice) {
  if (choice === 'system') localStorage.removeItem('theme');
  else localStorage.setItem('theme', choice);
  applyTheme();
}

query.addEventListener('change', applyTheme);
