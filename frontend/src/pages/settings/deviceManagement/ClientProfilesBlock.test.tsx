import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ApiError } from '../../../api/client';
import ClientProfilesBlock from './ClientProfilesBlock';

const api = vi.hoisted(() => ({
  listProfiles: vi.fn(), createProfile: vi.fn(), updateProfile: vi.fn(), deleteProfile: vi.fn(),
  listDevices: vi.fn(), resetRequests: vi.fn(), getSettings: vi.fn(), removeDevice: vi.fn(), removeAllDevices: vi.fn(),
}));
vi.mock('../../../api/clientAdmin', () => ({
  PROFILES_QUERY_KEY: ['client-profiles'],
  CLIENT_SETTINGS_QUERY_KEY: ['client-settings'],
  getClientSettings: () => api.getSettings(),
  resetProfileRequests: (id: number) => api.resetRequests(id),
  devicesQueryKey: (id: number) => ['client-devices', id],
  profileLabel: (p: { username: string; displayName: string }) => p.displayName || p.username,
  listProfiles: () => api.listProfiles(),
  createProfile: (u: string, d: string) => api.createProfile(u, d),
  updateProfile: (id: number, c: unknown) => api.updateProfile(id, c),
  deleteProfile: (id: number) => api.deleteProfile(id),
  listDevices: (id: number) => api.listDevices(id),
  removeDevice: (p: number, d: string, w: boolean) => api.removeDevice(p, d, w),
  removeAllDevices: (id: number) => api.removeAllDevices(id),
}));
vi.mock('./PairingDialog', () => ({
  default: ({ profileName }: { profileName: string }) => <div role="dialog" aria-label="Pairing">{profileName}</div>,
}));

const OWNER = { id: 1, username: 'owner', displayName: 'Owner', createdAt: 1, deviceCount: 0, requestsToday: 0 };
const ALEX = { id: 2, username: 'alex-k', displayName: 'Alex', createdAt: 2, deviceCount: 2, requestsToday: 12 };
const dev = (deviceId: string, name: string, pairedBy: object, extra: object = {}) => ({
  deviceId, type: 'device', name, appId: 'com.example.player', appVersion: '2.1.0', createdAt: 1,
  lastSeenAt: Date.now() - 5 * 60_000, pairedBy, ...extra,
});
const PIXEL = dev('d1', 'Pixel 9', { source: 'web_ui' });
const TABLET = dev('d2', 'Tablet', { source: 'device', deviceId: 'd1', deviceName: 'Pixel 9' }, { appId: null, lastSeenAt: null });

function renderBlock() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}><ClientProfilesBlock /></QueryClientProvider>);
}

beforeEach(() => {
  Object.values(api).forEach((m) => m.mockReset());
  api.listProfiles.mockResolvedValue([OWNER, ALEX]);
  api.getSettings.mockResolvedValue({ limits: { requestsPerDay: 50 } });
  api.resetRequests.mockResolvedValue({ ...ALEX, requestsToday: 0 });
  api.listDevices.mockResolvedValue([PIXEL, TABLET]);
  api.createProfile.mockResolvedValue({ ...OWNER, id: 3 });
  api.updateProfile.mockResolvedValue(ALEX);
  api.deleteProfile.mockResolvedValue(undefined);
  api.removeDevice.mockResolvedValue({ removed: 1, pairedDevices: [] });
  api.removeAllDevices.mockResolvedValue({ removed: 2 });
});

const menuItem = async (user: ReturnType<typeof userEvent.setup>, profile: string, item: string) => {
  await user.click(screen.getByRole('button', { name: `Actions for ${profile}` }));
  await user.click(screen.getByRole('menuitem', { name: item }));
};

describe('ClientProfilesBlock', () => {
  it('lists profiles with username and device count', async () => {
    renderBlock();
    expect(await screen.findByText('Alex')).toBeTruthy();
    expect(screen.getByText('Username: alex-k')).toBeTruthy();
    expect(screen.getByText('2 devices')).toBeTruthy();
    expect(screen.getByText('No devices')).toBeTruthy();
  });

  it('shows an error when profiles fail to load', async () => {
    api.listProfiles.mockRejectedValue(new Error('x'));
    renderBlock();
    expect(await screen.findByText('Could not load profiles.')).toBeTruthy();
  });

  it('adds a profile', async () => {
    const user = userEvent.setup();
    renderBlock();
    await screen.findByText('Alex');
    await user.type(screen.getByLabelText('Username'), 'sam-r');
    await user.type(screen.getByLabelText('Display name (optional)'), 'Sam');
    await user.click(screen.getByRole('button', { name: 'Add profile' }));
    await waitFor(() => expect(api.createProfile).toHaveBeenCalledWith('sam-r', 'Sam'));
    await waitFor(() => expect((screen.getByLabelText('Username') as HTMLInputElement).value).toBe(''));
  });

  it('shows a username problem next to the field', async () => {
    api.createProfile.mockRejectedValue(new ApiError('Username is already taken', 409, { code: 'username_taken' }));
    const user = userEvent.setup();
    renderBlock();
    await screen.findByText('Alex');
    await user.type(screen.getByLabelText('Username'), 'alex-k');
    await user.click(screen.getByRole('button', { name: 'Add profile' }));
    const field = screen.getByLabelText('Username');
    expect(await screen.findByText('Username is already taken')).toBeTruthy();
    expect(field.getAttribute('aria-invalid')).toBe('true');
  });

  it('shows the profile limit apart from the username field', async () => {
    api.createProfile.mockRejectedValue(new ApiError('The profile limit is reached', 409, { code: 'profile_limit' }));
    const user = userEvent.setup();
    renderBlock();
    await screen.findByText('Alex');
    await user.type(screen.getByLabelText('Username'), 'sam-r');
    await user.click(screen.getByRole('button', { name: 'Add profile' }));
    expect(await screen.findByText('The profile limit is reached')).toBeTruthy();
    expect(screen.getByLabelText('Username').getAttribute('aria-invalid')).toBeNull();
  });

  it('renames a profile and sends only what changed', async () => {
    const user = userEvent.setup();
    renderBlock();
    await screen.findByText('Alex');
    await menuItem(user, 'Alex', 'Rename');
    const dialog = await screen.findByRole('dialog');
    const save = within(dialog).getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    const display = within(dialog).getByLabelText('Display name (optional)');
    await user.clear(display);
    await user.type(display, 'Alexandra');
    await user.click(save);
    await waitFor(() => expect(api.updateProfile).toHaveBeenCalledWith(2, { displayName: 'Alexandra' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('keeps the rename dialog open and shows a validation error', async () => {
    api.updateProfile.mockRejectedValue(new ApiError('Usernames use 5 to 32 characters', 400, { code: 'invalid_username' }));
    const user = userEvent.setup();
    renderBlock();
    await screen.findByText('Alex');
    await menuItem(user, 'Alex', 'Rename');
    const dialog = await screen.findByRole('dialog');
    const username = within(dialog).getByLabelText('Username');
    await user.clear(username);
    await user.type(username, 'ab');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect(await within(dialog).findByText('Usernames use 5 to 32 characters')).toBeTruthy();
    expect(username.getAttribute('aria-invalid')).toBe('true');
  });

  it('confirms a delete and says the devices are removed', async () => {
    const user = userEvent.setup();
    renderBlock();
    await screen.findByText('Alex');
    await menuItem(user, 'Alex', 'Delete profile');
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Deleting Alex also removes its 2 devices. This cannot be undone.')).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: 'Delete profile' }));
    await waitFor(() => expect(api.deleteProfile).toHaveBeenCalledWith(2));
  });

  it('shows the server message if the delete is refused', async () => {
    api.deleteProfile.mockRejectedValue(new ApiError('The last profile cannot be deleted', 409, { code: 'last_profile' }));
    const user = userEvent.setup();
    renderBlock();
    await screen.findByText('Alex');
    await menuItem(user, 'Alex', 'Delete profile');
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Delete profile' }));
    expect(await within(dialog).findByText('The last profile cannot be deleted')).toBeTruthy();
  });

  it('disables delete for the last profile', async () => {
    api.listProfiles.mockResolvedValue([OWNER]);
    const user = userEvent.setup();
    renderBlock();
    await screen.findByText('Owner');
    await user.click(screen.getByRole('button', { name: 'Actions for Owner' }));
    expect((screen.getByRole('menuitem', { name: 'Delete profile' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('removes all devices after a confirmation', async () => {
    const user = userEvent.setup();
    renderBlock();
    await screen.findByText('Alex');
    await menuItem(user, 'Alex', 'Remove all devices');
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('All 2 devices of Alex sign out. They can pair again with a new code.')).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: 'Remove all devices' }));
    await waitFor(() => expect(api.removeAllDevices).toHaveBeenCalledWith(2));
  });

  it('opens the pairing dialog for the profile', async () => {
    const user = userEvent.setup();
    renderBlock();
    const row = (await screen.findByText('Alex')).closest('li')!;
    await user.click(within(row).getByRole('button', { name: 'Add a device' }));
    expect(within(await screen.findByRole('dialog')).getByText('Alex')).toBeTruthy();
  });

  it('shows each profile\'s requests against the limit', async () => {
    api.listProfiles.mockResolvedValue([OWNER, ALEX, { ...ALEX, id: 3, username: 'sam-r', displayName: 'Sam', requestsToday: 50 }]);
    renderBlock();
    expect(await screen.findByText('0 of 50 requests today')).toBeTruthy();
    expect(screen.getByText('12 of 50 requests today')).toBeTruthy();
    const full = screen.getByText('50 of 50 requests today').closest('li')!;
    expect(within(full).getByText('Limit reached')).toBeTruthy();
    expect(screen.getAllByText('Limit reached')).toHaveLength(1);
  });

  it('warns when a profile is over the limit', async () => {
    api.getSettings.mockResolvedValue({ limits: { requestsPerDay: 10 } });
    renderBlock();
    expect(await screen.findByText('12 of 10 requests today')).toBeTruthy();
    expect(screen.getByText('Limit reached')).toBeTruthy();
  });

  it('shows the count alone while the limit is unknown', async () => {
    api.getSettings.mockRejectedValue(new Error('x'));
    renderBlock();
    expect(await screen.findByText('12 requests today')).toBeTruthy();
    expect(screen.queryByText('Limit reached')).toBeNull();
  });

  it('resets the requests after a confirmation', async () => {
    const user = userEvent.setup();
    renderBlock();
    await screen.findByText('Alex');
    await menuItem(user, 'Alex', "Reset today's requests");
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Sets the requests that Alex made today to 0. The profile can request processing again immediately.')).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: 'Reset requests' }));
    await waitFor(() => expect(api.resetRequests).toHaveBeenCalledWith(2));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await waitFor(() => expect(api.listProfiles.mock.calls.length).toBeGreaterThan(1));
  });

  it('shows the error if the reset fails', async () => {
    api.resetRequests.mockRejectedValue(new ApiError('Profile not found', 404));
    const user = userEvent.setup();
    renderBlock();
    await screen.findByText('Alex');
    await menuItem(user, 'Alex', "Reset today's requests");
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Reset requests' }));
    expect(await within(dialog).findByText('Profile not found')).toBeTruthy();
  });

  it('disables the reset when no requests were made', async () => {
    const user = userEvent.setup();
    renderBlock();
    await screen.findByText('Owner');
    await user.click(screen.getByRole('button', { name: 'Actions for Owner' }));
    expect((screen.getByRole('menuitem', { name: "Reset today's requests" }) as HTMLButtonElement).disabled).toBe(true);
  });
});
