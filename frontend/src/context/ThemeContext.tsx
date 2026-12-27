import { createContext, useContext, useLayoutEffect, useSyncExternalStore, ReactNode } from 'react';
import { useUiPref } from '../utils/uiPrefs';
import { DEFAULT_THEME_ID, getThemeById, applyThemeVariables, clearThemeVariables } from '../themes';

type Theme = 'light' | 'dark';

interface ThemeContextType {
  theme: Theme;
  toggleTheme: () => void;
  themeId: string;
  setThemeId: (id: string) => void;
}

const DARK_MEDIA_QUERY = '(prefers-color-scheme: dark)';
const noopSubscribe = () => () => {};
const getSystemDark = () => window.matchMedia(DARK_MEDIA_QUERY).matches;
function subscribeSystemDark(onChange: () => void): () => void {
  const mq = window.matchMedia(DARK_MEDIA_QUERY);
  mq.addEventListener?.('change', onChange);
  return () => mq.removeEventListener?.('change', onChange);
}

const ThemeContext = createContext<ThemeContextType | undefined>(undefined);

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [themePref, setThemePref] = useUiPref('theme');
  const [themeId, setThemeId] = useUiPref('themeId');
  const systemDark = useSyncExternalStore(
    themePref === 'system' ? subscribeSystemDark : noopSubscribe,
    getSystemDark,
    () => false,
  );
  const theme: Theme = themePref === 'system' ? (systemDark ? 'dark' : 'light') : themePref;

  useLayoutEffect(() => {
    const root = document.documentElement;
    if (theme === 'dark') {
      root.classList.add('dark');
    } else {
      root.classList.remove('dark');
    }
  }, [theme]);

  // Layout effect so a non-CSS-default theme applies before first paint.
  useLayoutEffect(() => {
    const pair = getThemeById(themeId) ?? getThemeById(DEFAULT_THEME_ID);
    if (!pair) {
      clearThemeVariables();
      return;
    }
    const vars = theme === 'dark' ? pair.dark : pair.light;

    if (vars) {
      applyThemeVariables(vars);
    } else {
      clearThemeVariables();
    }
    // System chrome and cutout strips take the page colour from theme-color.
    const bg = getComputedStyle(document.documentElement).getPropertyValue('--background').trim();
    if (bg) document.querySelector('meta[name="theme-color"]')?.setAttribute('content', `hsl(${bg})`);
  }, [theme, themeId]);

  const toggleTheme = () => {
    setThemePref(theme === 'dark' ? 'light' : 'dark');
  };

  return (
    <ThemeContext.Provider value={{ theme, toggleTheme, themeId, setThemeId }}>
      {children}
    </ThemeContext.Provider>
  );
}

export function useTheme() {
  const context = useContext(ThemeContext);
  if (context === undefined) {
    throw new Error('useTheme must be used within a ThemeProvider');
  }
  return context;
}
