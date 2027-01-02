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

const limits = {
  profiles: 50, devicesPerProfile: 25, itemsPerProfile: 200_000, itemBytesPerProfile: 67_108_864,
  statisticsRowsPerProfile: 1_000_000, eventRetentionDays: 30, pairingCodeMinutes: 10, pairingPinAttempts: 5,
  requestsPerDay: 50, latestPerRequest: 10, newFeedsPerDay: 50,
};

function renderBlock() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}><ClientLimitsBlock /></QueryClientProvider>);
}

beforeEach(() => {
  api.get.mockReset().mockResolvedValue({ serverName: 'MinusPod', addresses: [], addressesAreDefault: true, limits });
  api.update.mockReset().mockImplementation(async (c: { limits: object }) => ({ serverName: 'MinusPod', addresses: [], addressesAreDefault: true, limits: c.limits }));
});

describe('ClientLimitsBlock', () => {
  it('shows the eleven limits', async () => {
    renderBlock();
    expect((await screen.findByLabelText('Profiles per server') as HTMLInputElement).value).toBe('50');
    expect((screen.getByLabelText('Devices per profile') as HTMLInputElement).value).toBe('25');
    expect((screen.getByLabelText('Pairing code lifetime (minutes)') as HTMLInputElement).value).toBe('10');
    expect((screen.getByLabelText('Incorrect PINs before a code is void') as HTMLInputElement).value).toBe('5');
    expect((screen.getByLabelText('Sync items per profile') as HTMLInputElement).value).toBe('200000');
    expect((screen.getByLabelText('Stored item size per profile (bytes)') as HTMLInputElement).value).toBe('67108864');
    expect((screen.getByLabelText('Statistics rows per profile') as HTMLInputElement).value).toBe('1000000');
    expect((screen.getByLabelText('Change history retention (days)') as HTMLInputElement).value).toBe('30');
    expect((screen.getByLabelText('Requests per profile per day') as HTMLInputElement).value).toBe('50');
    expect((screen.getByLabelText('Latest episodes per request') as HTMLInputElement).value).toBe('10');
    expect((screen.getByLabelText('New feeds per profile per day') as HTMLInputElement).value).toBe('50');
    expect(screen.getAllByRole('spinbutton')).toHaveLength(11);
    expect(screen.getByText(/lifetime allowance of 500 new shows that a library match can add outside this limit/)).toBeTruthy();
    expect(screen.getByText(/resets at midnight in the server's time zone/)).toBeTruthy();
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

  it.each([
    ['Sync items per profile', '9999', 'Enter a whole number from 10,000 to 2,000,000.'],
    ['Stored item size per profile (bytes)', '8388607', 'Enter a whole number from 8,388,608 to 1,073,741,824.'],
    ['Statistics rows per profile', '10000001', 'Enter a whole number from 100,000 to 10,000,000.'],
    ['Change history retention (days)', '366', 'Enter a whole number from 1 to 365.'],
    ['Requests per profile per day', '1001', 'Enter a whole number from 1 to 1,000.'],
    ['Latest episodes per request', '51', 'Enter a whole number from 1 to 50.'],
    ['New feeds per profile per day', '501', 'Enter a whole number from 1 to 500.'],
    ['New feeds per profile per day', '0', 'Enter a whole number from 1 to 500.'],
  ])('blocks %s outside its range', async (label, value, message) => {
    const user = userEvent.setup();
    renderBlock();
    const field = await screen.findByLabelText(label);
    await user.clear(field);
    await user.type(field, value);
    expect(screen.getByText(message)).toBeTruthy();
    expect(field.getAttribute('aria-invalid')).toBe('true');
    expect((screen.getByRole('button', { name: 'Save limits' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('saves the new limits with the others', async () => {
    const user = userEvent.setup();
    renderBlock();
    const bytes = await screen.findByLabelText('Stored item size per profile (bytes)');
    await user.clear(bytes);
    await user.type(bytes, '134217728');
    const days = screen.getByLabelText('Change history retention (days)');
    await user.clear(days);
    await user.type(days, '60');
    await user.click(screen.getByRole('button', { name: 'Save limits' }));
    await waitFor(() => expect(api.update).toHaveBeenCalledWith({ limits: { ...limits, itemBytesPerProfile: 134_217_728, eventRetentionDays: 60 } }));
    expect(await screen.findByText('Limits saved.')).toBeTruthy();
  });

  it('saves the two request limits', async () => {
    const user = userEvent.setup();
    renderBlock();
    const perDay = await screen.findByLabelText('Requests per profile per day');
    await user.clear(perDay);
    await user.type(perDay, '120');
    const latest = screen.getByLabelText('Latest episodes per request');
    await user.clear(latest);
    await user.type(latest, '5');
    await user.click(screen.getByRole('button', { name: 'Save limits' }));
    await waitFor(() => expect(api.update).toHaveBeenCalledWith({ limits: { ...limits, requestsPerDay: 120, latestPerRequest: 5 } }));
  });

  it('saves the new-feeds limit', async () => {
    const user = userEvent.setup();
    renderBlock();
    const field = await screen.findByLabelText('New feeds per profile per day');
    await user.clear(field);
    await user.type(field, '120');
    await user.click(screen.getByRole('button', { name: 'Save limits' }));
    await waitFor(() => expect(api.update).toHaveBeenCalledWith({ limits: { ...limits, newFeedsPerDay: 120 } }));
    expect(await screen.findByText('Limits saved.')).toBeTruthy();
  });

  it('shows a server error for a new limit', async () => {
    api.update.mockRejectedValue(new ApiError('limits.itemsPerProfile must be a whole number from 10000 to 2000000', 400));
    const user = userEvent.setup();
    renderBlock();
    const field = await screen.findByLabelText('Sync items per profile');
    await user.clear(field);
    await user.type(field, '300000');
    await user.click(screen.getByRole('button', { name: 'Save limits' }));
    expect(await screen.findByText('limits.itemsPerProfile must be a whole number from 10000 to 2000000')).toBeTruthy();
  });

  it('does not load settings while the section is closed', () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={queryClient}><ClientLimitsBlock enabled={false} /></QueryClientProvider>);
    expect(api.get).not.toHaveBeenCalled();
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
