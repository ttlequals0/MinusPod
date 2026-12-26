import { describe, expect, it, vi } from 'vitest';
import { renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { useSyncUiPrefs } from './useSyncUiPrefs';
import { getUiPrefs, setUiPref } from '../utils/uiPrefs';

const { mockGet, mockPut } = vi.hoisted(() => ({ mockGet: vi.fn(), mockPut: vi.fn() }));
vi.mock('../api/preferences', () => ({
  getUiPreferences: (...a: unknown[]) => mockGet(...a),
  putUiPreferences: (...a: unknown[]) => mockPut(...a),
}));
vi.mock('../demo/flag', () => ({ IS_DEMO: true }));

function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={new QueryClient()}>{children}</QueryClientProvider>;
}

describe('useSyncUiPrefs in the hosted demo', () => {
  it('makes no request and keeps changes in localStorage', () => {
    renderHook(() => useSyncUiPrefs(true), { wrapper });
    setUiPref('theme', 'dark');
    expect(mockGet).not.toHaveBeenCalled();
    expect(mockPut).not.toHaveBeenCalled();
    expect(getUiPrefs().theme).toBe('dark');
    expect(JSON.parse(localStorage.getItem('minuspod.prefs')!).theme).toBe('dark');
    localStorage.clear();
  });
});
