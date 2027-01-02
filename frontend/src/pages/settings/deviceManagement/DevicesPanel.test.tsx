import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ApiError } from '../../../api/client';
import DevicesPanel, { pairedDescendants } from './DevicesPanel';

const api = vi.hoisted(() => ({ listDevices: vi.fn(), removeDevice: vi.fn() }));
vi.mock('../../../api/clientAdmin', () => ({
  PROFILES_QUERY_KEY: ['client-profiles'],
  devicesQueryKey: (id: number) => ['client-devices', id],
  listDevices: (id: number) => api.listDevices(id),
  removeDevice: (p: number, d: string, w: boolean) => api.removeDevice(p, d, w),
}));

const ALEX = { id: 2, username: 'alex-k', displayName: 'Alex', createdAt: 2, deviceCount: 2, requestsToday: 0 };
const dev = (deviceId: string, name: string, pairedBy: object, extra: object = {}) => ({
  deviceId, type: 'device', name, appId: 'com.example.player', appVersion: '2.1.0', createdAt: 1,
  lastSeenAt: Date.now() - 5 * 60_000, pairedBy, ...extra,
});
const PIXEL = dev('d1', 'Pixel 9', { source: 'web_ui' });
const TABLET = dev('d2', 'Tablet', { source: 'device', deviceId: 'd1', deviceName: 'Pixel 9' }, { appId: null, lastSeenAt: null });

function renderPanel() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}><DevicesPanel profile={ALEX} /></QueryClientProvider>).container;
}

beforeEach(() => {
  Object.values(api).forEach((m) => m.mockReset());
  api.listDevices.mockResolvedValue([PIXEL, TABLET]);
  api.removeDevice.mockResolvedValue({ removed: 1, pairedDevices: [] });
});

describe('pairedDescendants', () => {
  it('follows pairing through other devices', () => {
    const c = dev('d3', 'Watch', { source: 'device', deviceId: 'd2' });
    expect(pairedDescendants([PIXEL, TABLET, c] as never, 'd1').map((d) => d.deviceId)).toEqual(['d2', 'd3']);
    expect(pairedDescendants([PIXEL, TABLET, c] as never, 'd3')).toEqual([]);
  });
});


describe('DevicesPanel', () => {
  it('lists devices with app, last seen, and who paired them', async () => {
    const row = renderPanel();
    expect(await within(row).findByText('Pixel 9')).toBeTruthy();
    expect(within(row).getByText('com.example.player 2.1.0')).toBeTruthy();
    expect(within(row).getByText('Last seen 5m ago')).toBeTruthy();
    expect(within(row).getByText('Never seen')).toBeTruthy();
    expect(within(row).getByText('Paired from this page')).toBeTruthy();
    expect(within(row).getByText('Paired by Pixel 9')).toBeTruthy();
  });

  it('removes a device with no paired devices', async () => {
    const user = userEvent.setup();
    const row = renderPanel();
    await user.click(await within(row).findByRole('button', { name: 'Remove Tablet' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('checkbox', { name: 'Also remove the devices it paired' })).toBeTruthy();
    expect(within(dialog).queryByRole('list')).toBeNull();
    await user.click(within(dialog).getByRole('button', { name: 'Remove device' }));
    await waitFor(() => expect(api.removeDevice).toHaveBeenCalledWith(2, 'd2', false));
  });

  it('lists paired devices and offers to remove them as well', async () => {
    const user = userEvent.setup();
    const row = renderPanel();
    await user.click(await within(row).findByRole('button', { name: 'Remove Pixel 9' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Pixel 9 paired these devices:')).toBeTruthy();
    expect(within(dialog).getByRole('listitem').textContent).toBe('Tablet');
    await user.click(within(dialog).getByRole('checkbox', { name: 'Also remove the devices it paired' }));
    await user.click(within(dialog).getByRole('button', { name: 'Remove devices' }));
    await waitFor(() => expect(api.removeDevice).toHaveBeenCalledWith(2, 'd1', true));
  });

  it('removes only the device if the box stays unchecked', async () => {
    const user = userEvent.setup();
    const row = renderPanel();
    await user.click(await within(row).findByRole('button', { name: 'Remove Pixel 9' }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Remove device' }));
    await waitFor(() => expect(api.removeDevice).toHaveBeenCalledWith(2, 'd1', false));
  });

  it('offers devices paired through an already removed device after the removal', async () => {
    api.removeDevice
      .mockResolvedValueOnce({ removed: 1, pairedDevices: [dev('g1', 'Watch', { source: 'device', deviceId: 'gone' })] })
      .mockResolvedValue({ removed: 1, pairedDevices: [] });
    const user = userEvent.setup();
    const row = renderPanel();
    await user.click(await within(row).findByRole('button', { name: 'Remove Tablet' }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Remove device' }));
    const followUp = await screen.findByRole('dialog', { name: 'Remove the devices it paired?' });
    expect(within(followUp).getByText('Tablet was removed. It paired these devices, which are still signed in:')).toBeTruthy();
    expect(within(followUp).getByRole('listitem').textContent).toBe('Watch');
    await user.click(within(followUp).getByRole('button', { name: 'Remove devices' }));
    await waitFor(() => expect(api.removeDevice).toHaveBeenLastCalledWith(2, 'g1', true));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('keeps the leftover devices when asked', async () => {
    api.removeDevice.mockResolvedValueOnce({ removed: 1, pairedDevices: [dev('g1', 'Watch', { source: 'device', deviceId: 'gone' })] });
    const user = userEvent.setup();
    const row = renderPanel();
    await user.click(await within(row).findByRole('button', { name: 'Remove Tablet' }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Remove device' }));
    const followUp = await screen.findByRole('dialog', { name: 'Remove the devices it paired?' });
    await user.click(within(followUp).getByRole('button', { name: 'Keep devices' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(api.removeDevice).toHaveBeenCalledTimes(1);
  });

  it('skips a leftover device that a previous removal already took out', async () => {
    api.removeDevice
      .mockResolvedValueOnce({ removed: 1, pairedDevices: [dev('g1', 'Watch', { source: 'device', deviceId: 'gone' }), dev('g2', 'Band', { source: 'device', deviceId: 'g1' })] })
      .mockResolvedValueOnce({ removed: 2, pairedDevices: [] })
      .mockRejectedValueOnce(new ApiError('Device not found', 404));
    const user = userEvent.setup();
    const row = renderPanel();
    await user.click(await within(row).findByRole('button', { name: 'Remove Tablet' }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Remove device' }));
    await user.click(within(await screen.findByRole('dialog', { name: 'Remove the devices it paired?' })).getByRole('button', { name: 'Remove devices' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(api.removeDevice).toHaveBeenCalledTimes(3);
  });
});
