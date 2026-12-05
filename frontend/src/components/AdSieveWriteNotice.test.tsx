import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { RetryHoldButton, useAdSieveWriteBlock } from './AdSieveWriteNotice';

const getSystemStatus = vi.hoisted(() => vi.fn());
const retryCommunityHold = vi.hoisted(() => vi.fn());
vi.mock('../api/settings', () => ({ getSystemStatus }));
vi.mock('../api/community', async (importActual) => ({
  ...(await importActual<typeof import('../api/community')>()),
  retryCommunityHold,
}));

function wrapperFor(client: QueryClient) {
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

describe('useAdSieveWriteBlock', () => {
  it('reads the status without asking the server to check AdSieve', async () => {
    getSystemStatus.mockResolvedValue({ patternServer: null });
    renderHook(() => useAdSieveWriteBlock(undefined), { wrapper: wrapperFor(new QueryClient()) });
    await waitFor(() => expect(getSystemStatus).toHaveBeenCalled());
    expect(getSystemStatus.mock.calls.every((call) => call.length === 0)).toBe(true);
  });

  it('shows the rate limit with a Retry now button and blocks sending', async () => {
    getSystemStatus.mockResolvedValue({ patternServer: { holdUntil: '2999-01-01T12:00:00Z', holdSince: null } });
    const { result } = renderHook(() => useAdSieveWriteBlock(undefined), { wrapper: wrapperFor(new QueryClient()) });
    await waitFor(() => expect(result.current.blocked).toBe(true));
    render(<QueryClientProvider client={new QueryClient()}>{result.current.notice}</QueryClientProvider>);
    expect(screen.getByText(/AdSieve is rate limiting this instance until/)).toBeDefined();
    expect(screen.getByRole('button', { name: 'Retry now' })).toBeDefined();
  });
});

describe('RetryHoldButton', () => {
  it('calls the API, stays disabled while pending and refreshes the status queries', async () => {
    let finish: (v: { cleared: boolean; released: number }) => void = () => {};
    retryCommunityHold.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    const client = new QueryClient();
    const invalidate = vi.spyOn(client, 'invalidateQueries');
    render(<RetryHoldButton />, { wrapper: wrapperFor(client) });
    const button = screen.getByRole('button', { name: 'Retry now' }) as HTMLButtonElement;
    await userEvent.click(button);
    expect(retryCommunityHold).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(button.disabled).toBe(true));
    finish({ cleared: true, released: 2 });
    await waitFor(() => expect(button.disabled).toBe(false));
    const keys = invalidate.mock.calls.map((call) => (call[0] as { queryKey: unknown[] }).queryKey[0]);
    expect(keys).toEqual(expect.arrayContaining(['communitySync', 'communitySyncStatus', 'status']));
  });

  it('shows the error text when the request fails', async () => {
    retryCommunityHold.mockRejectedValue(new Error('Sending needs Receive and contribute in Settings.'));
    render(<RetryHoldButton />, { wrapper: wrapperFor(new QueryClient()) });
    await userEvent.click(screen.getByRole('button', { name: 'Retry now' }));
    expect((await screen.findByRole('alert')).textContent).toContain('Sending needs Receive and contribute');
  });
});
