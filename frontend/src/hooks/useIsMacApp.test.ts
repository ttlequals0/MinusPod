import { createElement, type ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { useIsMacApp } from './useIsMacApp';

const mockGetSystemStatus = vi.fn();

vi.mock('../api/settings', () => ({
  getSystemStatus: (...args: unknown[]) => mockGetSystemStatus(...args),
}));

function wrapper(qc: QueryClient) {
  return ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client: qc }, children);
}

describe('useIsMacApp', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('returns true when status reports baseUrlSource app', async () => {
    mockGetSystemStatus.mockResolvedValue({ settings: { baseUrlSource: 'app' } });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { result } = renderHook(() => useIsMacApp(), { wrapper: wrapper(qc) });
    await waitFor(() => expect(result.current).toBe(true));
  });

  it('returns false for non-app baseUrlSource values', async () => {
    mockGetSystemStatus.mockResolvedValue({ settings: { baseUrlSource: 'default' } });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { result } = renderHook(() => useIsMacApp(), { wrapper: wrapper(qc) });
    await waitFor(() => expect(mockGetSystemStatus).toHaveBeenCalledTimes(1));
    expect(result.current).toBe(false);
  });
});
