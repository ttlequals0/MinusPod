import { act, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ThemeProvider, useTheme } from './ThemeContext';
import { getUiPrefs, reloadUiPrefsFromStorage, setUiPref } from '../utils/uiPrefs';

vi.mock('../api/preferences', () => ({ putUiPreferences: () => Promise.resolve({ preferences: {} }) }));

function resetStore() {
  localStorage.clear();
  reloadUiPrefsFromStorage();
}

describe('ThemeProvider theme-color', () => {
  beforeEach(() => {
    resetStore();
    setUiPref('theme', 'dark');
    setUiPref('themeId', 'catppuccin-mocha');
    document.head.innerHTML = '<meta name="theme-color" content="#2ea8c7" />';
  });
  afterEach(() => { resetStore(); document.head.innerHTML = ''; document.documentElement.removeAttribute('style'); });

  it('follows the active theme background', () => {
    render(<ThemeProvider><div /></ThemeProvider>);
    const bg = document.documentElement.style.getPropertyValue('--background');
    expect(bg).not.toBe('');
    expect(document.querySelector('meta[name="theme-color"]')?.getAttribute('content')).toBe(`hsl(${bg})`);
  });
});

function IdProbe() {
  return <span data-testid="theme-id">{useTheme().themeId}</span>;
}

describe('ThemeProvider default theme', () => {
  beforeEach(resetStore);
  afterEach(resetStore);

  it('defaults to ayu when nothing is stored', () => {
    const { getByTestId } = render(<ThemeProvider><IdProbe /></ThemeProvider>);
    expect(getByTestId('theme-id').textContent).toBe('ayu');
  });

  it('keeps a stored choice', () => {
    setUiPref('themeId', 'slate');
    const { getByTestId } = render(<ThemeProvider><IdProbe /></ThemeProvider>);
    expect(getByTestId('theme-id').textContent).toBe('slate');
  });
});

function ModeProbe() {
  const { theme, toggleTheme } = useTheme();
  return <button onClick={toggleTheme}>{theme}</button>;
}

describe('ThemeProvider mode', () => {
  beforeEach(resetStore);
  afterEach(() => { resetStore(); document.documentElement.classList.remove('dark'); vi.unstubAllGlobals(); });

  it('follows the system scheme when nothing is chosen, and a toggle stores an explicit mode', () => {
    vi.stubGlobal('matchMedia', () => ({ matches: true, addEventListener: () => {}, removeEventListener: () => {} }));
    const { getByRole } = render(<ThemeProvider><ModeProbe /></ThemeProvider>);
    expect(getByRole('button').textContent).toBe('dark');
    expect(document.documentElement.classList.contains('dark')).toBe(true);
    act(() => getByRole('button').click());
    expect(getByRole('button').textContent).toBe('light');
    expect(getUiPrefs().theme).toBe('light');
    expect(document.documentElement.classList.contains('dark')).toBe(false);
  });

  it('starts from the cached mode before any request', () => {
    localStorage.setItem('minuspod.prefs', JSON.stringify({ theme: 'dark' }));
    reloadUiPrefsFromStorage();
    const { getByRole } = render(<ThemeProvider><ModeProbe /></ThemeProvider>);
    expect(getByRole('button').textContent).toBe('dark');
    expect(document.documentElement.classList.contains('dark')).toBe(true);
  });

  it('updates when prefers-color-scheme changes while set to system and cleans up', () => {
    let matches = false;
    let listener: (() => void) | null = null;
    const removeEventListener = vi.fn(() => { listener = null; });
    vi.stubGlobal('matchMedia', () => ({
      get matches() { return matches; },
      addEventListener: (_event: string, fn: () => void) => { listener = fn; },
      removeEventListener,
    }));
    const { getByRole, unmount } = render(<ThemeProvider><ModeProbe /></ThemeProvider>);
    expect(getByRole('button').textContent).toBe('light');
    matches = true;
    act(() => { listener?.(); });
    expect(getByRole('button').textContent).toBe('dark');
    expect(document.documentElement.classList.contains('dark')).toBe(true);
    unmount();
    expect(removeEventListener).toHaveBeenCalledTimes(1);
  });
});
