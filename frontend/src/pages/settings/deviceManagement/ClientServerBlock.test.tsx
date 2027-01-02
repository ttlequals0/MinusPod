import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ApiError } from '../../../api/client';
import ClientServerBlock from './ClientServerBlock';

const api = vi.hoisted(() => ({ get: vi.fn(), update: vi.fn() }));
vi.mock('../../../api/clientAdmin', () => ({
  CLIENT_SETTINGS_QUERY_KEY: ['client-settings'],
  getClientSettings: () => api.get(),
  updateClientSettings: (c: unknown) => api.update(c),
}));

const HTTPS = 'https://minuspod.example.com';
const LAN = 'http://192.168.1.50:8000';
const settings = (addresses: string[], addressesAreDefault = false) => ({ serverName: 'MinusPod', addresses, addressesAreDefault, limits: {} });

function renderBlock() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}><ClientServerBlock /></QueryClientProvider>);
}
const items = () => within(screen.getByRole('list', { name: 'Addresses in order of use' })).getAllByRole('listitem').map((li) => li.textContent);

beforeEach(() => {
  api.get.mockReset().mockResolvedValue(settings([HTTPS, LAN]));
  api.update.mockReset().mockImplementation(async (c: { serverName: string; addresses: string[] }) => (c.addresses.length ? settings(c.addresses) : settings([HTTPS], true)));
});

describe('ClientServerBlock', () => {
  it('shows the name and the ordered addresses with the rule', async () => {
    renderBlock();
    expect(await screen.findByDisplayValue('MinusPod')).toBeTruthy();
    expect(items()).toEqual([HTTPS, LAN]);
    expect(screen.getByText(/An address outside the local network must use https\./)).toBeTruthy();
  });

  it('moves an address down and saves the new order', async () => {
    const user = userEvent.setup();
    renderBlock();
    await screen.findByDisplayValue('MinusPod');
    await user.click(screen.getByRole('button', { name: `Move ${HTTPS} down` }));
    expect(items()).toEqual([LAN, HTTPS]);
    await user.click(screen.getByRole('button', { name: 'Save server settings' }));
    await waitFor(() => expect(api.update).toHaveBeenCalledWith({ serverName: 'MinusPod', addresses: [LAN, HTTPS] }));
    expect(await screen.findByText('Server settings saved.')).toBeTruthy();
  });

  it('adds an address, including one typed but not yet added', async () => {
    const user = userEvent.setup();
    renderBlock();
    await screen.findByDisplayValue('MinusPod');
    await user.type(screen.getByLabelText('New address'), 'https://other.example.com/{enter}');
    expect(items()).toEqual([HTTPS, LAN, 'https://other.example.com']);
    await user.type(screen.getByLabelText('New address'), 'https://third.example.com');
    await user.click(screen.getByRole('button', { name: 'Save server settings' }));
    await waitFor(() => expect(api.update).toHaveBeenCalledWith({
      serverName: 'MinusPod', addresses: [HTTPS, LAN, 'https://other.example.com', 'https://third.example.com'],
    }));
  });

  it('disables the outer move buttons', async () => {
    renderBlock();
    await screen.findByDisplayValue('MinusPod');
    expect((screen.getByRole('button', { name: `Move ${HTTPS} up` }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: `Move ${LAN} down` }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('shows the server error for a public http address next to the field', async () => {
    api.update.mockRejectedValue(new ApiError('addresses: must use https unless the host is on a private address', 400));
    const user = userEvent.setup();
    renderBlock();
    await screen.findByDisplayValue('MinusPod');
    await user.type(screen.getByLabelText('New address'), 'http://public.example.com{enter}');
    await user.click(screen.getByRole('button', { name: 'Save server settings' }));
    expect(await screen.findByText(/must use https unless/)).toBeTruthy();
    expect(screen.getByLabelText('New address').getAttribute('aria-invalid')).toBe('true');
  });

  it('shows the default feed address read-only with an empty editable list', async () => {
    api.get.mockResolvedValue(settings([HTTPS], true));
    renderBlock();
    expect(await screen.findByDisplayValue('MinusPod')).toBeTruthy();
    expect(screen.getByText('The server uses its feed address until an address is added.')).toBeTruthy();
    expect(screen.getByText(HTTPS)).toBeTruthy();
    expect(screen.queryByRole('list', { name: 'Addresses in order of use' })).toBeNull();
    expect(screen.queryByRole('button', { name: `Remove ${HTTPS}` })).toBeNull();
  });

  it('does not store the fallback when the default is saved', async () => {
    api.get.mockResolvedValue(settings([HTTPS], true));
    const user = userEvent.setup();
    renderBlock();
    const name = await screen.findByDisplayValue('MinusPod');
    await user.clear(name);
    await user.type(name, 'Home');
    await user.click(screen.getByRole('button', { name: 'Save server settings' }));
    await waitFor(() => expect(api.update).toHaveBeenCalledWith({ serverName: 'Home', addresses: [] }));
    expect(screen.getByText(HTTPS)).toBeTruthy();
  });

  it('stores only the address that was added to the default', async () => {
    api.get.mockResolvedValue(settings([HTTPS], true));
    const user = userEvent.setup();
    renderBlock();
    await screen.findByDisplayValue('MinusPod');
    await user.type(screen.getByLabelText('New address'), `${LAN}{enter}`);
    await user.click(screen.getByRole('button', { name: 'Save server settings' }));
    await waitFor(() => expect(api.update).toHaveBeenCalledWith({ serverName: 'MinusPod', addresses: [LAN] }));
    expect(await screen.findByRole('list', { name: 'Addresses in order of use' })).toBeTruthy();
  });

  it('returns to the read-only default after the stored list is emptied and saved', async () => {
    const user = userEvent.setup();
    renderBlock();
    await screen.findByDisplayValue('MinusPod');
    await user.click(screen.getByRole('button', { name: `Remove ${HTTPS}` }));
    await user.click(screen.getByRole('button', { name: `Remove ${LAN}` }));
    expect(screen.getByText('The server uses its feed address until an address is added.')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Save server settings' }));
    await waitFor(() => expect(api.update).toHaveBeenCalledWith({ serverName: 'MinusPod', addresses: [] }));
    expect(await screen.findByText(HTTPS)).toBeTruthy();
  });

  it('rejects an empty server name without calling the API', async () => {
    const user = userEvent.setup();
    renderBlock();
    const name = await screen.findByDisplayValue('MinusPod');
    await user.clear(name);
    await user.click(screen.getByRole('button', { name: 'Save server settings' }));
    expect(await screen.findByText('Enter 1 to 64 characters.')).toBeTruthy();
    expect(api.update).not.toHaveBeenCalled();
  });
});
