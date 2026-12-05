import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { useAdSieveWriteBlock } from './AdSieveWriteNotice';

const getSystemStatus = vi.hoisted(() => vi.fn());
vi.mock('../api/settings', () => ({ getSystemStatus }));

describe('useAdSieveWriteBlock', () => {
  it('reads the status without asking the server to check AdSieve', async () => {
    getSystemStatus.mockResolvedValue({ patternServer: null });
    const client = new QueryClient();
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    renderHook(() => useAdSieveWriteBlock(undefined), { wrapper });
    await waitFor(() => expect(getSystemStatus).toHaveBeenCalled());
    expect(getSystemStatus.mock.calls.every((call) => call.length === 0)).toBe(true);
  });
});
