import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import GpodderSyncSection, { detailText } from './GpodderSyncSection';
import type { GpodderSettings, GpodderWritable } from '../../api/gpodder';
import { ApiError } from '../../api/client';
import { hasUnsavedChanges } from '../../hooks/useUnsavedChanges';

const mockGet = vi.fn();
const mockUpdate = vi.fn();
const mockTest = vi.fn();
const mockDevices = vi.fn();
const mockSync = vi.fn();
vi.mock('../../api/gpodder', async (orig) => ({
  ...(await orig<typeof import('../../api/gpodder')>()),
  getGpodderSettings: (...a: unknown[]) => mockGet(...a),
  updateGpodderSettings: (...a: unknown[]) => mockUpdate(...a),
  testGpodderConnection: (...a: unknown[]) => mockTest(...a),
  getGpodderDevices: (...a: unknown[]) => mockDevices(...a),
  syncGpodderNow: (...a: unknown[]) => mockSync(...a),
}));

const defaults: GpodderWritable = {
  enabled: false, serverUrl: '', username: '', deviceId: 'minuspod', targetDevices: [],
  syncSubscribed: true, syncYoutube: true, syncLocal: false, syncRecents: false, replaceOriginals: false, address: 'local',
  settleSeconds: 30, fullCheckHours: 24,
};

const base: GpodderSettings = {
  ...defaults,
  enabled: true, serverUrl: 'https://sync.example.com', username: 'alice', targetDevices: ['phone'],
  passwordConfigured: true, feedAuthEnabled: false,
  status: { state: 'idle', blockedReason: null, lastSuccessAt: null, lastError: null, nextAttemptAt: null, pushed: {} },
  defaults,
};

function withStatus(status: Partial<GpodderSettings['status']>, extra: Partial<GpodderSettings> = {}): GpodderSettings {
  return { ...base, ...extra, status: { ...base.status, ...status } };
}

function renderSection(data: GpodderSettings = base) {
  mockGet.mockResolvedValue(data);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={qc}><GpodderSyncSection /></QueryClientProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.setItem('settings-section-gpodder-sync', 'true');
  mockDevices.mockResolvedValue({ devices: [
    { id: 'minuspod', caption: 'MinusPod', type: 'server' },
    { id: 'phone', caption: 'Phone', type: 'mobile' },
    { id: 'laptop', caption: 'Laptop', type: 'laptop' },
  ] });
});

describe('GpodderSyncSection', () => {
  it('renders the saved values and never echoes the password', async () => {
    renderSection();
    expect(((await screen.findByLabelText('Server URL')) as HTMLInputElement).value).toBe('https://sync.example.com');
    const username = screen.getByLabelText('Username') as HTMLInputElement;
    expect(username.value).toBe('alice');
    expect(username.getAttribute('data-1p-ignore')).toBe('');
    expect(username.getAttribute('data-bwignore')).toBe('true');
    expect(username.getAttribute('data-lpignore')).toBe('true');
    expect(username.getAttribute('data-form-type')).toBe('other');
    expect(username.getAttribute('data-protonpass-ignore')).toBe('true');
    const password = screen.getByLabelText('Password') as HTMLInputElement;
    expect(password.value).toBe('');
    expect(password.placeholder).toBe('Saved');
    expect((screen.getByLabelText('Device name') as HTMLInputElement).value).toBe('minuspod');
    expect(screen.getByText('Never synced')).toBeDefined();
  });

  it('saves only the changed fields and sends no password', async () => {
    mockUpdate.mockResolvedValue({ ...base, deviceId: 'phone2' });
    renderSection();
    const device = await screen.findByLabelText('Device name');
    await userEvent.clear(device);
    await userEvent.type(device, 'phone2');
    expect(hasUnsavedChanges()).toBe(true);
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ deviceId: 'phone2' }));
    expect(await screen.findByText('Saved')).toBeDefined();
    expect(hasUnsavedChanges()).toBe(false);
  });

  it('sends the password only when typed, and an empty string when cleared', async () => {
    mockUpdate.mockResolvedValue(base);
    renderSection();
    await userEvent.type(await screen.findByLabelText('Password'), 's3cret');
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mockUpdate).toHaveBeenLastCalledWith({ password: 's3cret' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Clear password' }));
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mockUpdate).toHaveBeenLastCalledWith({ password: '' }));
  });

  it('shows a save error from the server', async () => {
    mockUpdate.mockRejectedValue(new ApiError('Password could not be stored', 409));
    renderSection();
    await userEvent.type(await screen.findByLabelText('Password'), 'x');
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Password could not be stored')).toBeDefined();
  });

  it('shows the feed key warning only when authenticated feeds are on', async () => {
    const { unmount } = renderSection(withStatus({}, { feedAuthEnabled: true }));
    expect(await screen.findByText(/Authenticated feeds are on, so each pushed URL contains your feed key/)).toBeDefined();
    unmount();
    renderSection();
    await screen.findByLabelText('Server URL');
    expect(screen.queryByText(/Authenticated feeds are on/)).toBeNull();
  });

  it.each([
    ['base_url_unset', 'Set BASE_URL to the public address of this server. Feeds cannot be pushed with a local address.'],
    ['base_url_loopback', 'Set BASE_URL to the public address of this server. Feeds cannot be pushed with a local address.'],
    ['password_unreadable', 'The saved password cannot be read. Enter it again.'],
    ['invalid_server_url', 'The server URL is not valid.'],
  ] as const)('shows the blocked notice for %s', async (blockedReason, text) => {
    renderSection(withStatus({ state: 'blocked', blockedReason }));
    expect(await screen.findByText(text)).toBeDefined();
  });

  it('shows no blocked notice while idle', async () => {
    renderSection();
    await screen.findByLabelText('Server URL');
    expect(screen.queryByText(/Set BASE_URL/)).toBeNull();
  });

  it('warns about plain HTTP from the typed URL', async () => {
    renderSection();
    const url = await screen.findByLabelText('Server URL');
    expect(screen.queryByText(/not encrypted/)).toBeNull();
    await userEvent.clear(url);
    await userEvent.type(url, 'http://192.168.1.5:8080');
    expect(screen.getByText('This connection is not encrypted. The password is sent in clear text.')).toBeDefined();
  });

  it('lists server devices without MinusPod itself and ticking updates targetDevices', async () => {
    mockUpdate.mockResolvedValue(base);
    renderSection();
    const phone = await screen.findByRole('checkbox', { name: 'Phone (phone)' });
    expect((phone as HTMLInputElement).checked).toBe(true);
    expect(screen.queryByRole('checkbox', { name: /MinusPod \(minuspod\)/ })).toBeNull();
    await userEvent.click(screen.getByRole('checkbox', { name: 'Laptop (laptop)' }));
    await userEvent.click(screen.getByRole('checkbox', { name: 'Phone (phone)' }));
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ targetDevices: ['laptop'] }));
  });

  it('keeps a ticked device that is gone from the server visible and untickable', async () => {
    renderSection(withStatus({}, { targetDevices: ['phone', 'old-tablet'] }));
    const gone = await screen.findByRole('checkbox', { name: 'old-tablet (not found)' });
    expect((gone as HTMLInputElement).checked).toBe(true);
    await userEvent.click(gone);
    expect((gone as HTMLInputElement).checked).toBe(false);
  });

  it('shows the device list error from a 502 and refreshes on demand', async () => {
    mockDevices.mockRejectedValueOnce(new ApiError('Could not reach the server', 502));
    renderSection();
    expect(await screen.findByText('Could not reach the server')).toBeDefined();
    await userEvent.click(screen.getByRole('button', { name: 'Refresh list' }));
    expect(await screen.findByRole('checkbox', { name: 'Laptop (laptop)' })).toBeDefined();
  });

  it('shows the last sync summary', async () => {
    const recent = new Date(Date.now() - 5 * 60_000).toISOString();
    renderSection(withStatus({ lastSuccessAt: recent, pushed: { phone: 42, laptop: 42 } }));
    expect(await screen.findByText('Last sync 5m ago, 42 feeds on 2 devices')).toBeDefined();
  });

  it('shows plain text for each last error', async () => {
    renderSection(withStatus({ state: 'error', lastError: 'credentials_refused' }));
    expect(await screen.findByText('The server refused the username or password.')).toBeDefined();
    expect(detailText('server_unreachable')).toBe('Could not reach the server. Retrying.');
    expect(detailText('server_redirected')).toBe('The server redirected the request. Use its final URL.');
    expect(detailText('bad_request')).toBe('The server rejected the request.');
    expect(detailText('device_not_found:tablet')).toBe('Device tablet was not found on the server.');
  });

  it.each([
    [{ ran: true, ok: true, detail: 'ok', devices: { a: { added: 3, removed: 1, error: null }, b: { added: 2, removed: 0, error: null } } }, 'Sync finished. 5 added, 1 removed.'],
    [{ ran: true, ok: true, detail: 'ok', devices: { a: { added: 0, removed: 0, error: null } } }, 'Already up to date.'],
    [{ ran: false, ok: false, detail: 'disabled', devices: {} }, 'gPodder sync is off.'],
    [{ ran: true, ok: false, detail: 'server_redirected', devices: { a: { added: 0, removed: 0, error: 'server_redirected' } } }, 'The server redirected the request. Use its final URL.'],
    [{ ran: false, ok: false, detail: 'base_url_unset', devices: {} }, 'Set BASE_URL to the public address of this server. Feeds cannot be pushed with a local address.'],
    [{ ran: true, ok: false, detail: 'credentials_refused', devices: { a: { added: 0, removed: 0, error: 'credentials_refused' } } }, 'The server refused the username or password.'],
    [{ ran: true, ok: false, detail: 'device_not_found:tab', devices: { a: { added: 0, removed: 0, error: 'device_not_found:tab' } } }, 'Device tab was not found on the server.'],
  ])('runs Sync now and shows a sentence for %#', async (result, text) => {
    mockSync.mockResolvedValue(result);
    renderSection();
    await userEvent.click(await screen.findByRole('button', { name: 'Sync now' }));
    expect(await screen.findByText(text)).toBeDefined();
  });

  it('shows a run that did not happen as a notice, not as success or an alert', async () => {
    mockSync.mockResolvedValue({ ran: false, ok: false, detail: 'disabled', devices: {} });
    renderSection();
    await userEvent.click(await screen.findByRole('button', { name: 'Sync now' }));
    const note = await screen.findByText('gPodder sync is off.');
    expect(note.getAttribute('role')).toBe('status');
    expect(note.className).toContain('text-warning');
    expect(note.className).not.toContain('text-success');
  });

  it('shows a finished run as success and a failed run as an alert', async () => {
    mockSync.mockResolvedValueOnce({ ran: true, ok: true, detail: 'ok', devices: { a: { added: 1, removed: 0, error: null } } });
    renderSection();
    await userEvent.click(await screen.findByRole('button', { name: 'Sync now' }));
    expect((await screen.findByText('Sync finished. 1 added, 0 removed.')).className).toContain('text-success');
    mockSync.mockResolvedValueOnce({ ran: true, ok: false, detail: 'credentials_refused', devices: {} });
    await userEvent.click(screen.getByRole('button', { name: 'Sync now' }));
    expect((await screen.findByText('The server refused the username or password.')).getAttribute('role')).toBe('alert');
  });

  it('requires the password again to change the server or username', async () => {
    mockUpdate.mockResolvedValue(base);
    renderSection();
    const username = await screen.findByLabelText('Username');
    const save = () => screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    await userEvent.clear(username);
    await userEvent.type(username, 'bob');
    expect(screen.getByText('Enter the password again to change the server or username.')).toBeDefined();
    expect(save().disabled).toBe(true);
    await userEvent.type(screen.getByLabelText('Password'), 'pw');
    expect(screen.queryByText('Enter the password again to change the server or username.')).toBeNull();
    expect(save().disabled).toBe(false);
    await userEvent.click(save());
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ username: 'bob', password: 'pw' }));
  });

  it('does not require the password for a trailing slash on the server URL', async () => {
    renderSection();
    await userEvent.type(await screen.findByLabelText('Server URL'), '/');
    expect(screen.queryByText('Enter the password again to change the server or username.')).toBeNull();
  });

  it('does not reload the device list after a save that left the connection alone', async () => {
    mockUpdate.mockResolvedValue({ ...base, settleSeconds: 10 });
    renderSection();
    const settle = await screen.findByLabelText('Wait after a change (seconds)');
    await waitFor(() => expect(mockDevices).toHaveBeenCalledTimes(1));
    await userEvent.clear(settle);
    await userEvent.type(settle, '10');
    await userEvent.tab();
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ settleSeconds: 10 }));
    expect(mockDevices).toHaveBeenCalledTimes(1);
  });

  it('shows the long username message separately from the colon message', async () => {
    renderSection();
    await userEvent.type(await screen.findByLabelText('Username'), 'x'.repeat(257));
    expect(screen.getByText('The username can be at most 256 characters.')).toBeDefined();
  });

  it('stops further ticks at 20 target devices and says why', async () => {
    const ids = Array.from({ length: 20 }, (_, i) => `d${i}`);
    mockDevices.mockResolvedValue({ devices: [...ids, 'extra'].map((id) => ({ id, caption: id, type: 'mobile' })) });
    renderSection({ ...base, targetDevices: ids });
    const extra = (await screen.findByRole('checkbox', { name: 'extra' })) as HTMLInputElement;
    expect(extra.disabled).toBe(true);
    expect(screen.getByText(/At most 20 devices can be ticked\./)).toBeDefined();
    expect((screen.getByRole('checkbox', { name: 'd3' }) as HTMLInputElement).disabled).toBe(false);
  });

  it('rejects a colon in the username and a bad device name before saving', async () => {
    renderSection();
    const username = await screen.findByLabelText('Username');
    await userEvent.type(username, ':x');
    expect(screen.getByText('The username cannot contain a colon.')).toBeDefined();
    expect((screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement).disabled).toBe(true);
    await userEvent.clear(username);
    await userEvent.type(username, 'alice');
    const device = screen.getByLabelText('Device name');
    await userEvent.clear(device);
    expect(screen.getByText('Use 1 to 64 letters, digits, underscores, dots or hyphens.')).toBeDefined();
    await userEvent.type(device, 'my phone');
    expect((screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement).disabled).toBe(true);
    await userEvent.clear(device);
    await userEvent.type(device, 'my-phone');
    expect((screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('shows a 400 message from the device list', async () => {
    mockDevices.mockRejectedValueOnce(new ApiError('Enter and save the server URL, username and password first.', 400));
    renderSection();
    expect(await screen.findByText('Enter and save the server URL, username and password first.')).toBeDefined();
  });

  it('shows the already-running message on a 409', async () => {
    mockSync.mockRejectedValue(new ApiError('busy', 409));
    renderSection();
    await userEvent.click(await screen.findByRole('button', { name: 'Sync now' }));
    expect(await screen.findByText('A sync is already running.')).toBeDefined();
  });

  it('disables Sync now and Test connection while there are unsaved changes', async () => {
    renderSection();
    const url = await screen.findByLabelText('Server URL');
    expect((screen.getByRole('button', { name: 'Test connection' }) as HTMLButtonElement).disabled).toBe(false);
    await userEvent.type(url, '/x');
    expect((screen.getByRole('button', { name: 'Sync now' }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: 'Test connection' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('tests the saved connection', async () => {
    mockTest.mockResolvedValue({ ok: true, reachable: true, detail: 'Connected as alice.' });
    renderSection();
    await userEvent.click(await screen.findByRole('button', { name: 'Test connection' }));
    expect(await screen.findByText('Connected as alice.')).toBeDefined();
  });

  it('shows the help text and full-check hint', async () => {
    renderSection();
    const section = await screen.findByLabelText('Server URL');
    expect(section).toBeDefined();
    expect(screen.getByText('Some servers, such as gpodder.net, keep one list per device. Tick the devices your apps use.')).toBeDefined();
    expect(screen.getByText('Best effort: removed only when the server holds the identical URL, and for every device on servers with one list per account.')).toBeDefined();
    expect(screen.getByText('0 turns the full check off. Sync then runs only when a feed changes.')).toBeDefined();
    const tunables = within(screen.getByLabelText('Full check every (hours)').parentElement as HTMLElement);
    expect(tunables).toBeDefined();
  });
});
