import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ApiError } from '../../../api/client';
import ClientLimitsBlock from './ClientLimitsBlock';

const api = vi.hoisted(() => ({ get: vi.fn(), update: vi.fn() }));
vi.mock('../../../api/clientAdmin', () => ({
  CLIENT_SETTINGS_QUERY_KEY: ['client-settings'],
  getClientSettings: () => api.get(),
  updateClientSettings: (c: unknown) => api.update(c),
}));

const limits = { profiles: 50, devicesPerProfile: 25, pairingCodeMinutes: 10, pairingPinAttempts: 5 };

function renderBlock() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}><ClientLimitsBlock /></QueryClientProvider>);
}

beforeEach(() => {
  api.get.mockReset().mockResolvedValue({ serverName: 'MinusPod', addresses: [], addressesAreDefault: true, limits });
  api.update.mockReset().mockImplementation(async (c: { limits: object }) => ({ serverName: 'MinusPod', addresses: [], addressesAreDefault: true, limits: c.limits }));
});

describe('ClientLimitsBlock', () => {
  it('shows the four limits', async () => {
    renderBlock();
    expect((await screen.findByLabelText('Profiles per server') as HTMLInputElement).value).toBe('50');
    expect((screen.getByLabelText('Devices per profile') as HTMLInputElement).value).toBe('25');
    expect((screen.getByLabelText('Pairing code lifetime (minutes)') as HTMLInputElement).value).toBe('10');
    expect((screen.getByLabelText('Incorrect PINs before a code is void') as HTMLInputElement).value).toBe('5');
    expect((screen.getByRole('button', { name: 'Save limits' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('saves a changed limit', async () => {
    const user = userEvent.setup();
    renderBlock();
    const field = await screen.findByLabelText('Devices per profile');
    await user.clear(field);
    await user.type(field, '40');
    await user.click(screen.getByRole('button', { name: 'Save limits' }));
    await waitFor(() => expect(api.update).toHaveBeenCalledWith({ limits: { ...limits, devicesPerProfile: 40 } }));
    expect(await screen.findByText('Limits saved.')).toBeTruthy();
  });

  it('blocks an out-of-range value and names the range', async () => {
    const user = userEvent.setup();
    renderBlock();
    const field = await screen.findByLabelText('Incorrect PINs before a code is void');
    await user.clear(field);
    await user.type(field, '2');
    expect(screen.getByText('Enter a whole number from 3 to 10.')).toBeTruthy();
    expect(field.getAttribute('aria-invalid')).toBe('true');
    expect((screen.getByRole('button', { name: 'Save limits' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('shows the range for each limit', async () => {
    const user = userEvent.setup();
    renderBlock();
    const field = await screen.findByLabelText('Profiles per server');
    await user.clear(field);
    await user.type(field, '501');
    expect(screen.getByText('Enter a whole number from 1 to 500.')).toBeTruthy();
  });

  it('shows a server error', async () => {
    api.update.mockRejectedValue(new ApiError('limits.profiles must be a whole number from 1 to 500', 400));
    const user = userEvent.setup();
    renderBlock();
    const field = await screen.findByLabelText('Profiles per server');
    await user.clear(field);
    await user.type(field, '60');
    await user.click(screen.getByRole('button', { name: 'Save limits' }));
    expect(await screen.findByText('limits.profiles must be a whole number from 1 to 500')).toBeTruthy();
  });
});
