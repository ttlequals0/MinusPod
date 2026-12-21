// Runs before first paint so the page does not flash the wrong theme.
(() => {
  const root = document.documentElement;
  const mode = localStorage.getItem('theme');
  const dark = mode === 'dark' || (mode !== 'light' && matchMedia('(prefers-color-scheme: dark)').matches);
  root.dataset.theme = localStorage.getItem('themeId') || 'ayu';
  root.dataset.mode = dark ? 'dark' : 'light';
})();
