import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { StrictMode } from 'react';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import PairingDialog, { formatCountdown } from './PairingDialog';

const api = vi.hoisted(() => ({ startPairing: vi.fn(), qr: vi.fn() }));
vi.mock('../../../api/clientAdmin', () => ({ startPairing: (id: number) => api.startPairing(id) }));
vi.mock('qrcode.react', () => ({
  QRCodeSVG: (props: { value: string; title: string }) => {
    api.qr(props.value);
    return <svg role="img" aria-label={props.title} />;
  },
}));

function renderDialog(ui: React.ReactElement) {
  const queryClient = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}

const code = (pin: string, expiresAt: number) => ({
  username: 'alex-k',
  pin,
  qrPayload: { v: 1, serverId: 'sid', addresses: ['https://minuspod.example.com'], qrToken: 'tok-abc' },
  expiresAt,
});

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  api.startPairing.mockReset();
  api.qr.mockReset();
});
afterEach(() => vi.useRealTimers());

describe('formatCountdown', () => {
  it('prints minutes and seconds', () => {
    expect(formatCountdown(582_000)).toBe('9:42');
    expect(formatCountdown(-5)).toBe('0:00');
  });
});

describe('PairingDialog', () => {
  it('requests exactly one code on open under StrictMode', async () => {
    api.startPairing.mockResolvedValue(code('123456', Date.now() + 600_000));
    const queryClient = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
    render(
      <StrictMode>
        <QueryClientProvider client={queryClient}>
          <PairingDialog profileId={2} profileName="Alex" onClose={() => {}} />
        </QueryClientProvider>
      </StrictMode>,
    );
    expect(await screen.findByText('123456')).toBeTruthy();
    expect(api.startPairing).toHaveBeenCalledTimes(1);
  });

  it('shows the username, PIN, and a QR payload without the PIN', async () => {
    api.startPairing.mockResolvedValue(code('123456', Date.now() + 600_000));
    renderDialog(<PairingDialog profileId={2} profileName="Alex" onClose={() => {}} />);
    expect(await screen.findByText('123456')).toBeTruthy();
    expect(screen.getByText('alex-k')).toBeTruthy();
    const payload = api.qr.mock.calls[0][0] as string;
    expect(JSON.parse(payload).qrToken).toBe('tok-abc');
    expect(payload).not.toContain('123456');
    expect(api.startPairing).toHaveBeenCalledWith(2);
  });

  it('counts down and then says the code expired', async () => {
    api.startPairing.mockResolvedValue(code('123456', Date.now() + 65_000));
    renderDialog(<PairingDialog profileId={2} profileName="Alex" onClose={() => {}} />);
    expect((await screen.findByRole('timer')).textContent).toBe('Expires in 1:05');
    await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
    expect(screen.getByRole('timer').textContent).toBe('Expires in 1:00');
    await act(async () => { await vi.advanceTimersByTimeAsync(61_000); });
    expect(screen.getByText('This code expired.')).toBeTruthy();
    expect(screen.queryByRole('timer')).toBeNull();
    expect(screen.getByRole('button', { name: 'Create a new code' })).toBeTruthy();
  });

  it('replaces the code when a new one is created', async () => {
    api.startPairing.mockResolvedValueOnce(code('111111', Date.now() + 600_000)).mockResolvedValueOnce(code('222222', Date.now() + 600_000));
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderDialog(<PairingDialog profileId={2} profileName="Alex" onClose={() => {}} />);
    await screen.findByText('111111');
    await user.click(screen.getByRole('button', { name: 'New code' }));
    expect(await screen.findByText('222222')).toBeTruthy();
    expect(screen.queryByText('111111')).toBeNull();
    expect(api.startPairing).toHaveBeenCalledTimes(2);
  });

  it('shows an error and offers a retry', async () => {
    api.startPairing.mockRejectedValueOnce(new Error('Too many requests')).mockResolvedValueOnce(code('333333', Date.now() + 600_000));
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderDialog(<PairingDialog profileId={2} profileName="Alex" onClose={() => {}} />);
    expect(await screen.findByText('Too many requests')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Create a new code' }));
    await waitFor(() => expect(screen.getByText('333333')).toBeTruthy());
  });

  it('closes without asking the server to void the code', async () => {
    api.startPairing.mockResolvedValue(code('123456', Date.now() + 600_000));
    const onClose = vi.fn();
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderDialog(<PairingDialog profileId={2} profileName="Alex" onClose={onClose} />);
    await screen.findByText('123456');
    await user.click(screen.getByRole('button', { name: 'Close' }));
    expect(onClose).toHaveBeenCalled();
    expect(api.startPairing).toHaveBeenCalledTimes(1);
  });
});
