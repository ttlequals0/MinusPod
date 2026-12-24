import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import CulvertSection from './CulvertSection';
import { ApiError } from '../../api/client';
import type { CulvertSettings, CulvertState, CulvertStatus } from '../../api/culvert';
import { formatDateTime } from '../../utils/format';
import { STATE_TEXT } from '../../utils/culvertStatusText';

const api = vi.hoisted(() => ({
  get: vi.fn(),
  enable: vi.fn(),
  disable: vi.fn(),
  setUrl: vi.fn(),
  reset: vi.fn(),
  rotate: vi.fn(),
}));

vi.mock('../../api/culvert', async (orig) => ({
  ...(await orig<typeof import('../../api/culvert')>()),
  getCulvertSettings: () => api.get(),
  enableCulvert: () => api.enable(),
  disableCulvert: () => api.disable(),
  setCulvertServerUrl: (...a: unknown[]) => api.setUrl(...a),
  resetCulvertAddress: () => api.reset(),
  rotateCulvertSecret: () => api.rotate(),
}));

const appSettingsApi = vi.hoisted(() => ({ get: vi.fn(), status: vi.fn() }));
vi.mock('../../api/settings', async (orig) => ({
  ...(await orig<typeof import('../../api/settings')>()),
  getSettings: () => appSettingsApi.get(),
  getSystemStatus: () => appSettingsApi.status(),
}));

const demoFlag = vi.hoisted(() => ({ on: false }));
vi.mock('../../demo/flag', () => ({ get IS_DEMO() { return demoFlag.on; } }));

const status = (over: Partial<CulvertStatus> = {}): CulvertStatus => ({
  state: 'disabled', lastError: null, lastConnectedAt: null, idleExpiryDays: null,
  rotationPending: false, addPage: false, expiresAt: null, rotation: null, ...over,
});

const settings = (over: Partial<CulvertSettings> = {}, st: Partial<CulvertStatus> = {}): CulvertSettings => ({
  enabled: false, serverUrl: 'https://culvert.example.com', defaultServerUrl: 'https://culvert.example.com',
  identityExists: false, identityState: 'missing', cryptoReady: true, active: false, feedAuthEnabled: true,
  status: status(st), ...over,
});

const on = (state: CulvertState, over: Partial<CulvertStatus> = {}) =>
  settings({ enabled: true, active: true, identityExists: true, identityState: 'ok' }, { state, ...over });

function renderSection(data: CulvertSettings) {
  api.get.mockResolvedValue(data);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={qc}><CulvertSection /></QueryClientProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
  appSettingsApi.get.mockResolvedValue({ reviewLinksInNotes: { value: false } });
  appSettingsApi.status.mockResolvedValue({ settings: { baseUrlSource: 'default' } });
  demoFlag.on = false;
  localStorage.setItem('settings-section-culvert-(feed-relay)', 'true');
});

describe('CulvertSection', () => {
  it('is labelled Culvert (feed relay) with a Beta marker', async () => {
    renderSection(settings());
    expect(await screen.findByText('Culvert (feed relay)')).toBeDefined();
    expect(screen.getByText('Beta')).toBeDefined();
    expect((await screen.findByRole('link', { name: 'Culvert docs' })).getAttribute('href')).toBe('https://minuspod.app/docs/culvert/');
  });

  it('says another relay is run by someone else when the server is not the default', async () => {
    const user = userEvent.setup();
    renderSection(settings({ serverUrl: 'https://other.example.org' }));
    await user.click(await screen.findByRole('switch', { name: 'Use Culvert' }));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText('Your feeds and audio pass through the relay to reach your podcast app. This relay is run by someone else, and its operator decides what it keeps.')).toBeDefined();
    expect(within(dialog).queryByText(/official relay/)).toBeNull();
  });

  it('asks before turning Culvert on, naming the exposure, and links the policies', async () => {
    const user = userEvent.setup();
    api.enable.mockResolvedValue(on('connecting'));
    renderSection(settings({ feedAuthEnabled: false }));
    await user.click(await screen.findByRole('switch', { name: 'Use Culvert' }));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText('Your feed address becomes public through the Culvert relay.')).toBeDefined();
    expect(within(dialog).getByText('Your feeds and audio pass through the relay to reach your podcast app. The official relay keeps no copy and no record of what you listen to.')).toBeDefined();
    expect(within(dialog).getByText(/This server must stay on/)).toBeDefined();
    expect(within(dialog).getByText(/Authenticated feeds will be turned on/).textContent).toContain('OPML');
    expect(within(dialog).getByRole('link', { name: 'acceptable use policy' }).getAttribute('href'))
      .toBe('https://github.com/ttlequals0/Culvert/blob/main/docs/acceptable-use.md');
    expect(within(dialog).getByRole('link', { name: 'privacy statement' }).getAttribute('href')).toContain('docs/privacy.md');
    expect(api.enable).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole('button', { name: 'Turn on Culvert' }));
    await waitFor(() => expect(api.enable).toHaveBeenCalledTimes(1));
  });

  it('mentions review links only while that setting is on', async () => {
    const user = userEvent.setup();
    appSettingsApi.get.mockResolvedValue({ reviewLinksInNotes: { value: true } });
    renderSection(settings());
    await user.click(await screen.findByRole('switch', { name: 'Use Culvert' }));
    expect(await within(screen.getByRole('dialog')).findByText(/Review links in episode notes are on/)).toBeDefined();
  });

  it('leaves out the review links line while that setting is off', async () => {
    const user = userEvent.setup();
    renderSection(settings());
    await user.click(await screen.findByRole('switch', { name: 'Use Culvert' }));
    await waitFor(() => expect(appSettingsApi.get).toHaveBeenCalled());
    expect(screen.queryByText(/Review links in episode notes/)).toBeNull();
  });

  it('leaves out the Authenticated feeds note when they are already on', async () => {
    const user = userEvent.setup();
    renderSection(settings({ feedAuthEnabled: true }));
    await user.click(await screen.findByRole('switch', { name: 'Use Culvert' }));
    expect(screen.queryByText(/Authenticated feeds will be turned on/)).toBeNull();
  });

  it('turns Culvert off without a prompt', async () => {
    const user = userEvent.setup();
    api.disable.mockResolvedValue(settings({ identityExists: true, identityState: 'ok' }));
    renderSection(on('connected'));
    await user.click(await screen.findByRole('switch', { name: 'Use Culvert' }));
    await waitFor(() => expect(api.disable).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('explains the missing secret encryption and keeps the switch off', async () => {
    renderSection(settings({ cryptoReady: false }));
    expect((await screen.findByText(/Culvert needs secret encryption/)).textContent).toContain('MINUSPOD_MASTER_PASSPHRASE');
    expect(screen.getByRole('switch', { name: 'Use Culvert' }).getAttribute('aria-disabled')).toBe('true');
  });

  it('uses Mac-aware encryption copy when running in the Mac app', async () => {
    appSettingsApi.status.mockResolvedValue({ settings: { baseUrlSource: 'app' } });
    renderSection(settings({ cryptoReady: false }));
    const note = await screen.findByText(/Secret encryption is not set up/);
    expect(note.textContent).toContain('Restart MinusPod from the menu bar');
    expect(note.textContent).not.toContain('MINUSPOD_MASTER_PASSPHRASE');
  });

  it('links Relay server help and error text via aria-describedby and sets aria-invalid', async () => {
    const user = userEvent.setup();
    api.setUrl.mockRejectedValueOnce(new ApiError('Bad relay URL.', 400));
    renderSection(on('connected'));
    const input = await screen.findByLabelText('Relay server');
    expect(input.getAttribute('aria-invalid')).toBe('false');
    await user.clear(input);
    await user.type(input, 'https://bad.example.com');
    await user.click(screen.getByRole('button', { name: 'Save server' }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toBe('Bad relay URL.');
    expect(input.getAttribute('aria-invalid')).toBe('true');
    expect(input.getAttribute('aria-describedby')).toContain(alert.id);
    expect(input.getAttribute('aria-describedby')).toContain(`${input.id}-help`);
  });

  const states = Object.keys(STATE_TEXT) as (keyof typeof STATE_TEXT)[];
  it.each(states)('shows a specific message for the %s state', async (state) => {
    renderSection(on(state));
    const block = await screen.findByRole('status', { name: 'Culvert connection' });
    expect(within(block).getByText(STATE_TEXT[state].label)).toBeDefined();
    expect(within(block).getByText(STATE_TEXT[state].message)).toBeDefined();
  });

  it('has a distinct message for every state', () => {
    const messages = states.map((s) => STATE_TEXT[s].message);
    expect(new Set(messages).size).toBe(states.length);
  });

  it('shows the last error and a pending rotation', async () => {
    renderSection(on('offline', { lastError: 'connect_OSError', rotationPending: true, lastConnectedAt: '2026-01-02T03:04:05Z' }));
    expect(await screen.findByText('Last error: the connection failed (OSError).')).toBeDefined();
    expect(screen.getByText(/A secret rotation is waiting to be settled/)).toBeDefined();
    expect(screen.getByText(/Last connected/)).toBeDefined();
  });

  it('states when the relay expires the address while Culvert is off', async () => {
    renderSection(settings({ identityExists: true, identityState: 'ok' }, { expiresAt: '2099-02-01T00:00:00Z' }));
    expect((await screen.findByTestId('culvert-expiry')).textContent).toMatch(/The relay keeps your address until .*2099/);
  });

  it('says the expiry is unknown when the server cannot tell', async () => {
    renderSection(settings({ identityExists: true, identityState: 'ok' }));
    expect((await screen.findByTestId('culvert-expiry')).textContent).toContain('expiry date is unknown');
  });

  it('reports a passed expiry without promising preservation', async () => {
    renderSection(settings({ identityExists: true, identityState: 'ok' }, { expiresAt: '2000-01-01T00:00:00Z' }));
    expect((await screen.findByTestId('culvert-expiry')).textContent).toContain('recorded expiry date has passed');
  });

  it.each([[2, '2m'], [125, '2h 5m'], [129600, '90d'], [1565, '1d 2h 5m']] as const)('formats %s minutes until expiry as %s', async (minutes, expected) => {
    const expiresAt = new Date(Date.now() + minutes * 60_000).toISOString();
    renderSection(settings({ identityExists: true, identityState: 'ok' }, { expiresAt }));
    const text = (await screen.findByTestId('culvert-expiry')).textContent;
    expect(text).toContain(`About ${expected} remaining.`);
    expect(text).toContain(formatDateTime(expiresAt));
  });

  it('warns before changing to another relay and sends confirm only after approval', async () => {
    const user = userEvent.setup();
    api.setUrl
      .mockRejectedValueOnce(new ApiError('A different relay server needs a new address.', 409, { code: 'reset_required' }))
      .mockResolvedValueOnce(on('connecting'));
    renderSection(on('connected'));
    const input = await screen.findByLabelText('Relay server');
    await user.clear(input);
    await user.type(input, 'https://relay.example.org');
    await user.click(screen.getByRole('button', { name: 'Save server' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/every remote feed URL changes/)).toBeDefined();
    expect(api.setUrl).toHaveBeenLastCalledWith('https://relay.example.org', false);
    await user.click(within(dialog).getByRole('button', { name: 'Change server' }));
    await waitFor(() => expect(api.setUrl).toHaveBeenLastCalledWith('https://relay.example.org', true));
  });

  describe('Reset to default', () => {
    const custom = (over: Partial<CulvertSettings> = {}) => ({ ...on('connected'), serverUrl: 'https://relay.example.com', ...over });
    const resetButton = () => screen.findByRole('button', { name: 'Reset to default' });

    it('is disabled while the saved server is the default', async () => {
      renderSection(on('connected'));
      expect(((await resetButton()) as HTMLButtonElement).disabled).toBe(true);
    });

    it('warns first, then sends the default from the API with confirm', async () => {
      const user = userEvent.setup();
      api.setUrl
        .mockRejectedValueOnce(new ApiError('A different relay server needs a new address.', 409, { code: 'reset_required' }))
        .mockResolvedValueOnce(on('connecting'));
      renderSection(custom());
      await user.click(await resetButton());
      expect(api.setUrl).toHaveBeenLastCalledWith('https://culvert.example.com', false);
      const dialog = await screen.findByRole('dialog', { name: 'Reset the relay server to the default?' });
      expect(within(dialog).getByText(/default relay server needs a new address, so every remote feed URL changes/)).toBeDefined();
      await user.click(within(dialog).getByRole('button', { name: 'Reset server' }));
      await waitFor(() => expect(api.setUrl).toHaveBeenLastCalledWith('https://culvert.example.com', true));
      await waitFor(() => expect((screen.getByLabelText('Relay server') as HTMLInputElement).value).toBe('https://culvert.example.com'));
    });

    it('is disabled without secret encryption', async () => {
      renderSection(custom({ cryptoReady: false }));
      expect(((await resetButton()) as HTMLButtonElement).disabled).toBe(true);
    });

    it('is disabled in the demo', async () => {
      demoFlag.on = true;
      renderSection(custom());
      expect(((await resetButton()) as HTMLButtonElement).disabled).toBe(true);
    });
  });

  it('resets the address only after the warning dialog is confirmed', async () => {
    const user = userEvent.setup();
    api.reset.mockResolvedValue(on('connecting'));
    renderSection(on('secret_rejected'));
    await user.click(await screen.findByRole('button', { name: 'Reset address' }));
    expect(api.reset).not.toHaveBeenCalled();
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText(/Every remote feed URL changes/)).toBeDefined();
    await user.click(within(dialog).getByRole('button', { name: 'Reset address' }));
    await waitFor(() => expect(api.reset).toHaveBeenCalledTimes(1));
  });

  it('offers Reset address for a damaged stored address while Culvert is off', async () => {
    renderSection(settings({ identityExists: true, identityState: 'partial' }));
    expect(await screen.findByRole('button', { name: 'Reset address' })).toBeDefined();
    expect(screen.queryByRole('button', { name: 'Rotate secret' })).toBeNull();
  });

  it('rotates the secret only while connected and reports the outcome from status', async () => {
    const user = userEvent.setup();
    api.rotate.mockResolvedValue({ ...on('connected'), accepted: true });
    const { unmount } = renderSection(on('reconnecting'));
    expect((await screen.findByRole('button', { name: 'Rotate secret' }) as HTMLButtonElement).disabled).toBe(true);
    unmount();
    renderSection(on('connected', { rotation: { status: 'done', outcome: 'failed', reason: 'timeout', requestedAt: '2026-01-01T00:00:00Z', finishedAt: '2026-01-01T00:00:15Z' } }));
    expect((await screen.findByRole('alert')).textContent).toContain('Could not rotate the secret. The old one is still in use. Reason: the relay did not answer in time.');
    await user.click(screen.getByRole('button', { name: 'Rotate secret' }));
    await waitFor(() => expect(api.rotate).toHaveBeenCalledTimes(1));
  });

  it('shows a running rotation and blocks a second request', async () => {
    renderSection(on('connected', { rotation: { status: 'running', outcome: null, reason: null, requestedAt: '2026-01-01T00:00:00Z', finishedAt: null } }));
    expect((await screen.findByRole('button', { name: 'Rotating secret...' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('shows the server message when enabling fails', async () => {
    const user = userEvent.setup();
    api.enable.mockRejectedValue(new ApiError('x', 409, { code: 'crypto_unavailable' }));
    renderSection(settings());
    await user.click(await screen.findByRole('switch', { name: 'Use Culvert' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Turn on Culvert' }));
    expect((await screen.findByRole('alert')).textContent).toBe('Secret encryption is not set up, so Culvert cannot store its address.');
  });
});
