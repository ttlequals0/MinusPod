import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ApiError } from '../../../api/client';
import ClientRetentionBlock from './ClientRetentionBlock';

const api = vi.hoisted(() => ({ get: vi.fn(), update: vi.fn() }));
vi.mock('../../../api/clientAdmin', () => ({
  CLIENT_SETTINGS_QUERY_KEY: ['client-settings'],
  getClientSettings: () => api.get(),
  updateClientSettings: (c: unknown) => api.update(c),
}));

const base = { serverName: 'MinusPod', addresses: [], addressesAreDefault: true, limits: {} };
const SWITCH = 'Protect episodes in use from cleanup';

function renderBlock() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}><ClientRetentionBlock /></QueryClientProvider>);
}

beforeEach(() => {
  api.get.mockReset().mockResolvedValue({ ...base, retentionProtectInUse: true, retentionProtectDays: 30 });
  api.update.mockReset().mockImplementation(async (c: object) => ({ ...base, retentionProtectInUse: true, retentionProtectDays: 30, ...c }));
});

const save = () => screen.getByRole('button', { name: 'Save protection settings' }) as HTMLButtonElement;

describe('ClientRetentionBlock', () => {
  it('shows the switch, the days, and what counts as in use', async () => {
    renderBlock();
    const sw = await screen.findByRole('switch', { name: SWITCH });
    expect(sw.getAttribute('aria-checked')).toBe('true');
    expect((screen.getByLabelText('Partly played within (days)') as HTMLInputElement).value).toBe('30');
    expect(screen.getByText(/in any profile's Up Next/)).toBeTruthy();
    expect(screen.getByText(/processed audio/)).toBeTruthy();
    expect(save().disabled).toBe(true);
  });

  it('uses the server defaults when the settings omit the fields', async () => {
    api.get.mockResolvedValue(base);
    renderBlock();
    expect((await screen.findByRole('switch', { name: SWITCH })).getAttribute('aria-checked')).toBe('true');
    expect((screen.getByLabelText('Partly played within (days)') as HTMLInputElement).value).toBe('30');
  });

  it('disables the days field when the switch is off and saves the switch', async () => {
    const user = userEvent.setup();
    renderBlock();
    await user.click(await screen.findByRole('switch', { name: SWITCH }));
    expect((screen.getByLabelText('Partly played within (days)') as HTMLInputElement).disabled).toBe(true);
    await user.click(save());
    await waitFor(() => expect(api.update).toHaveBeenCalledWith({ retentionProtectInUse: false, retentionProtectDays: 30 }));
    expect(await screen.findByText('Protection settings saved.')).toBeTruthy();
  });

  it('saves a changed number of days', async () => {
    const user = userEvent.setup();
    renderBlock();
    const field = await screen.findByLabelText('Partly played within (days)');
    await user.clear(field);
    await user.type(field, '90');
    await user.click(save());
    await waitFor(() => expect(api.update).toHaveBeenCalledWith({ retentionProtectInUse: true, retentionProtectDays: 90 }));
  });

  it.each(['0', '366'])('blocks %s days and names the range', async (typed) => {
    const user = userEvent.setup();
    renderBlock();
    const field = await screen.findByLabelText('Partly played within (days)');
    await user.clear(field);
    await user.type(field, typed);
    expect(screen.getByText('Enter a whole number from 1 to 365.')).toBeTruthy();
    expect(field.getAttribute('aria-invalid')).toBe('true');
    expect(save().disabled).toBe(true);
  });

  it('does not block saving when the switch is off and the days are invalid', async () => {
    const user = userEvent.setup();
    renderBlock();
    const field = await screen.findByLabelText('Partly played within (days)');
    await user.clear(field);
    await user.click(screen.getByRole('switch', { name: SWITCH }));
    expect(screen.queryByText('Enter a whole number from 1 to 365.')).toBeNull();
    await user.click(save());
    await waitFor(() => expect(api.update).toHaveBeenCalledWith({ retentionProtectInUse: false, retentionProtectDays: 30 }));
  });

  it('shows the server message when the save fails and keeps the edit', async () => {
    api.update.mockRejectedValue(new ApiError('retentionProtectDays must be between 1 and 365', 400));
    const user = userEvent.setup();
    renderBlock();
    await user.click(await screen.findByRole('switch', { name: SWITCH }));
    await user.click(save());
    expect((await screen.findByText('retentionProtectDays must be between 1 and 365'))).toBeTruthy();
    expect(screen.getByRole('switch', { name: SWITCH }).getAttribute('aria-checked')).toBe('false');
    expect(save().disabled).toBe(false);
  });

  it('shows an error when the settings cannot load', async () => {
    api.get.mockRejectedValue(new Error('down'));
    renderBlock();
    expect(await screen.findByText('Could not load server settings.')).toBeTruthy();
  });
});
