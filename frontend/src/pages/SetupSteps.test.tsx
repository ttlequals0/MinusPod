import { describe, it, expect, beforeEach, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import SetupSteps from './SetupSteps';
import { ApiError } from '../api/client';
import type { SetupState } from '../api/setup';

const mocks = vi.hoisted(() => ({
  saveBaseUrl: vi.fn(),
  getEncryptionKey: vi.fn(),
  acknowledgeEncryptionKey: vi.fn(),
  completeSetup: vi.fn(),
  getCulvertSettings: vi.fn(),
  enableCulvert: vi.fn(),
  navigate: vi.fn(),
  refreshStatus: vi.fn(),
  auth: { isPasswordSet: true },
}));

vi.mock('../context/AuthContext', () => ({ useAuth: () => ({ refreshStatus: mocks.refreshStatus, isPasswordSet: mocks.auth.isPasswordSet }) }));

vi.mock('../context/ThemeContext', () => ({ useTheme: () => ({ theme: 'light' }) }));
vi.mock('../api/setup', () => ({ SETUP_STATE_QUERY_KEY: ['setup', 'state'], ...mocks }));
vi.mock('../api/culvert', async (orig) => ({
  ...(await orig<typeof import('../api/culvert')>()),
  culvertRefetchInterval: () => false,
  getCulvertSettings: () => mocks.getCulvertSettings(),
  enableCulvert: () => mocks.enableCulvert(),
}));
vi.mock('react-router', async (orig) => ({ ...(await orig<typeof import('react-router')>()), useNavigate: () => mocks.navigate }));

const state = (over: Partial<SetupState> = {}): SetupState => ({
  complete: false,
  baseUrl: { value: 'http://localhost:8000', source: 'default' },
  encryptionKey: { source: 'none', backupAcknowledged: false },
  llmConfigured: true,
  ...over,
});

function renderSteps(s: SetupState) {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter><SetupSteps state={s} /></MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.auth.isPasswordSet = true;
  mocks.saveBaseUrl.mockImplementation(async (v: string) => ({ baseUrl: { value: v, source: 'saved' } }));
  mocks.getEncryptionKey.mockResolvedValue('placeholder-key-0123456789');
  mocks.acknowledgeEncryptionKey.mockResolvedValue({ backupAcknowledged: true });
  mocks.completeSetup.mockResolvedValue({ complete: true });
  mocks.getCulvertSettings.mockResolvedValue({ cryptoReady: true, feedAuthEnabled: true, enabled: false, active: false, serverUrl: 'https://relay.example.com', defaultServerUrl: 'https://relay.example.com' });
  mocks.enableCulvert.mockResolvedValue({ enabled: true, active: true });
});

describe('SetupSteps', () => {
  const macState = (over: Partial<SetupState> = {}) => state({ baseUrl: { value: 'http://mac.local:8000', source: 'app' }, ...over });

  it('offers Culvert and Local network only on the Mac app, with Culvert suggested', async () => {
    renderSteps(macState());
    const culvert = await screen.findByRole('radio', { name: /Culvert relay \(suggested\)/ }) as HTMLInputElement;
    expect(screen.getByRole('heading', { name: 'Feed access' })).toBeTruthy();
    expect(screen.getByText('Beta')).toBeTruthy();
    expect(screen.queryByLabelText('Feed address')).toBeNull();
    expect(screen.queryByRole('radio', { name: /My own address/ })).toBeNull();
    expect(culvert.checked).toBe(true);
    expect(screen.getByRole('radio', { name: /Local network only/ })).toBeTruthy();
    expect(screen.getByText('Step 1 of 2')).toBeTruthy();
  });

  it('blocks Culvert while availability is pending', async () => {
    mocks.getCulvertSettings.mockReturnValue(new Promise(() => {}));
    renderSteps(state());
    const option = screen.getByRole('radio', { name: /Culvert relay/ }) as HTMLInputElement;
    expect(option.disabled).toBe(true);
    await userEvent.click(option);
    expect(screen.queryByRole('button', { name: 'Turn on Culvert and continue' })).toBeNull();
    expect(mocks.enableCulvert).not.toHaveBeenCalled();
    expect(screen.getByText('Checking availability...')).toBeTruthy();
  });

  it.each(['default', 'app'] as const)('reports availability errors without blaming encryption and offers Retry (%s)', async (source) => {
    mocks.getCulvertSettings
      .mockRejectedValueOnce(new Error('Unavailable'))
      .mockResolvedValueOnce({ cryptoReady: true, feedAuthEnabled: true, enabled: false, active: false, serverUrl: 'https://relay.example.com', defaultServerUrl: 'https://relay.example.com' });
    renderSteps(state({ baseUrl: { value: 'http://localhost:8000', source } }));
    expect(await screen.findByText('Could not load Culvert settings. Try again.')).toBeTruthy();
    expect((screen.getByRole('radio', { name: /Culvert relay/ }) as HTMLInputElement).disabled).toBe(true);
    expect(screen.queryByText(/Needs secret encryption/)).toBeNull();
    expect(mocks.enableCulvert).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect((screen.getByRole('radio', { name: /Culvert relay/ }) as HTMLInputElement).disabled).toBe(false));
  });

  it('invalidates cached addresses and settings after enabling Culvert', async () => {
    const invalidate = vi.spyOn(QueryClient.prototype, 'invalidateQueries');
    renderSteps(macState());
    await userEvent.click(await screen.findByRole('button', { name: 'Turn on Culvert and continue' }));
    await screen.findByRole('button', { name: 'Finish' });
    for (const key of [['feeds'], ['feed'], ['settings'], ['episode'], ['status'], ['setup', 'state'], ['gpodderSettings'], ['audiobookshelfSettings']]) {
      expect(invalidate).toHaveBeenCalledWith({ queryKey: key });
    }
    invalidate.mockRestore();
  });

  it('keeps the app address as the local address on the Mac and explains Add to My Phone', async () => {
    const user = userEvent.setup();
    renderSteps(macState());
    await user.click(await screen.findByRole('radio', { name: /Local network only/ }));
    expect(screen.getByText('http://mac.local:8000')).toBeTruthy();
    expect(screen.getByText(/Use Add to My Phone in the menu bar to subscribe on your phone\./)).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Continue' }));
    expect(mocks.saveBaseUrl).not.toHaveBeenCalled();
    expect(mocks.enableCulvert).not.toHaveBeenCalled();
    expect(await screen.findByRole('button', { name: 'Finish' })).toBeTruthy();
  });

  it('discloses the relay before it turns Culvert on, then continues', async () => {
    const user = userEvent.setup();
    renderSteps(macState({ encryptionKey: { source: 'generated', backupAcknowledged: false } }));
    expect(await screen.findByText('Your feeds and audio pass through the relay to reach your podcast app. The official relay keeps no copy and no record of what you listen to.')).toBeTruthy();
    expect(screen.getByText(/This server must stay on/)).toBeTruthy();
    expect(mocks.enableCulvert).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Turn on Culvert and continue' }));
    await waitFor(() => expect(mocks.enableCulvert).toHaveBeenCalledTimes(1));
    expect(await screen.findByText('Step 2 of 3')).toBeTruthy();
  });

  it('says another relay is run by someone else when the server is not the default', async () => {
    mocks.getCulvertSettings.mockResolvedValue({ cryptoReady: true, feedAuthEnabled: true, enabled: false, active: false, serverUrl: 'https://other.example.org', defaultServerUrl: 'https://relay.example.com' });
    renderSteps(macState({ encryptionKey: { source: 'generated', backupAcknowledged: false } }));
    expect(await screen.findByText('Your feeds and audio pass through the relay to reach your podcast app. This relay is run by someone else, and its operator decides what it keeps.')).toBeTruthy();
    expect(screen.queryByText(/official relay/)).toBeNull();
  });

  it('stays on the step and shows the error when Culvert cannot be turned on', async () => {
    mocks.enableCulvert.mockRejectedValue(new ApiError('Secret encryption must be set up before Culvert can store its address.', 409));
    const user = userEvent.setup();
    renderSteps(macState());
    await user.click(await screen.findByRole('button', { name: 'Turn on Culvert and continue' }));
    expect((await screen.findByRole('alert')).textContent).toContain('Secret encryption must be set up');
    expect(screen.getByText('Step 1 of 2')).toBeTruthy();
  });

  it('blocks the Culvert option without secret encryption and preselects the local choice', async () => {
    mocks.getCulvertSettings.mockResolvedValue({ cryptoReady: false, feedAuthEnabled: false, enabled: false, active: false });
    renderSteps(macState());
    const culvert = await screen.findByRole('radio', { name: /Culvert relay/ }) as HTMLInputElement;
    expect(culvert.disabled).toBe(true);
    const note = screen.getByText(/Needs secret encryption/);
    expect(note.textContent).toContain('Restart MinusPod from the menu bar');
    expect(note.textContent).not.toContain('master passphrase');
    expect((screen.getByRole('radio', { name: /Local network only/ }) as HTMLInputElement).checked).toBe(true);
  });

  it('counts the key step after the Feed access step on the Mac', async () => {
    renderSteps(macState({ encryptionKey: { source: 'generated', backupAcknowledged: false } }));
    expect(await screen.findByText('Step 1 of 3')).toBeTruthy();
  });

  it('shows three choices and the address form for a standard install', () => {
    renderSteps(state());
    expect(screen.getByRole('heading', { name: 'Feed access' })).toBeTruthy();
    expect(screen.getByText('Beta')).toBeTruthy();
    expect(screen.getAllByRole('radio').map((r) => (r as HTMLInputElement).value)).toEqual(['culvert', 'own', 'local']);
    expect((screen.getByRole('radio', { name: /Local network only/ }) as HTMLInputElement).checked).toBe(true);
    expect(screen.getByLabelText('Feed address')).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Local access' }).getAttribute('href')).toContain('#local-access');
  });

  it('links the tunnel and feed-only port help under My own address', async () => {
    const user = userEvent.setup();
    renderSteps(state());
    await user.click(screen.getByRole('radio', { name: /My own address/ }));
    expect(screen.getByRole('link', { name: 'Cloudflare tunnel' }).getAttribute('href')).toContain('#cloudflare-tunnel');
    expect(screen.getByRole('link', { name: 'Feed-only port' }).getAttribute('href')).toContain('#feed-only-port');
  });

  it('prefills the address with the page origin and saves it', async () => {
    const user = userEvent.setup();
    renderSteps(state());
    expect(screen.getByText('Step 1 of 2')).toBeTruthy();
    const input = screen.getByLabelText('Feed address') as HTMLInputElement;
    expect(input.value).toBe(window.location.origin);
    await user.clear(input);
    await user.type(input, 'https://pods.example.com');
    await user.click(screen.getByRole('button', { name: 'Save and continue' }));
    await waitFor(() => expect(mocks.saveBaseUrl).toHaveBeenCalledWith('https://pods.example.com'));
    expect(await screen.findByText('Step 2 of 2')).toBeTruthy();
  });

  it('shows the server message on a 400 and stays on the step', async () => {
    mocks.saveBaseUrl.mockRejectedValue(new ApiError('Feed address must start with http:// or https://', 400));
    const user = userEvent.setup();
    renderSteps(state());
    await user.click(screen.getByRole('button', { name: 'Save and continue' }));
    expect((await screen.findByRole('alert')).textContent).toBe('Feed address must start with http:// or https://');
    expect(screen.getByText('Step 1 of 2')).toBeTruthy();
  });

  it('shows an env address read-only and lets the user continue without saving', async () => {
    const user = userEvent.setup();
    renderSteps(state({ baseUrl: { value: 'https://env.example.com', source: 'env' } }));
    const input = screen.getByLabelText('Feed address') as HTMLInputElement;
    expect(input.value).toBe('https://env.example.com');
    expect(input.readOnly).toBe(true);
    expect(screen.getByText('BASE_URL').tagName).toBe('CODE');
    expect(screen.queryByRole('button', { name: 'Skip for now' })).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Continue' }));
    expect(mocks.saveBaseUrl).not.toHaveBeenCalled();
    expect(await screen.findByText('Step 2 of 2')).toBeTruthy();
  });

  it('uses a saved address as is', () => {
    renderSteps(state({ baseUrl: { value: 'https://pods.example.com', source: 'saved' } }));
    expect((screen.getByLabelText('Feed address') as HTMLInputElement).value).toBe('https://pods.example.com');
    expect(screen.getByRole('button', { name: 'Continue' })).toBeTruthy();
  });

  it('gates the key step on the checkbox, then acknowledges', async () => {
    const user = userEvent.setup();
    renderSteps(state({ encryptionKey: { source: 'generated', backupAcknowledged: false } }));
    expect(screen.getByText('Step 1 of 3')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Skip for now' }));
    expect(await screen.findByText('placeholder-key-0123456789')).toBeTruthy();
    const next = screen.getByRole('button', { name: 'Continue' }) as HTMLButtonElement;
    expect(next.disabled).toBe(true);
    await user.click(screen.getByLabelText('I saved this key'));
    expect(next.disabled).toBe(false);
    await user.click(next);
    await waitFor(() => expect(mocks.acknowledgeEncryptionKey).toHaveBeenCalled());
    expect(await screen.findByText('Step 3 of 3')).toBeTruthy();
  });

  it('does not acknowledge from Copy key or a submit while the box is unticked', async () => {
    const user = userEvent.setup();
    renderSteps(state({ encryptionKey: { source: 'generated', backupAcknowledged: false } }));
    await user.click(screen.getByRole('button', { name: 'Skip for now' }));
    await screen.findByText('placeholder-key-0123456789');
    await user.click(screen.getByRole('button', { name: 'Copy key' }));
    fireEvent.submit(screen.getByRole('button', { name: 'Continue' }).closest('form')!);
    expect(mocks.acknowledgeEncryptionKey).not.toHaveBeenCalled();
    expect(screen.getByText('Step 2 of 3')).toBeTruthy();
    expect((screen.getByRole('button', { name: 'Continue' }) as HTMLButtonElement).disabled).toBe(true);
  });

  const keyStep = async (user: ReturnType<typeof userEvent.setup>) => {
    renderSteps(state({ encryptionKey: { source: 'generated', backupAcknowledged: false } }));
    await user.click(screen.getByRole('button', { name: 'Skip for now' }));
  };

  it('keeps the box and Continue disabled while the key loads', async () => {
    mocks.getEncryptionKey.mockReturnValue(new Promise(() => {}));
    await keyStep(userEvent.setup());
    expect(screen.getByText('Loading the encryption key...')).toBeTruthy();
    expect((screen.getByLabelText('I saved this key') as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: 'Continue' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('blocks the box after a failed load, retries, and never acknowledges before the key shows', async () => {
    mocks.getEncryptionKey.mockRejectedValueOnce(new Error('Could not read the key'));
    const user = userEvent.setup();
    await keyStep(user);
    expect((await screen.findByRole('alert')).textContent).toBe('Could not read the key');
    expect((screen.getByLabelText('I saved this key') as HTMLInputElement).disabled).toBe(true);
    fireEvent.submit(screen.getByRole('button', { name: 'Continue' }).closest('form')!);
    expect(mocks.acknowledgeEncryptionKey).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByText('placeholder-key-0123456789')).toBeTruthy();
    expect((screen.getByLabelText('I saved this key') as HTMLInputElement).disabled).toBe(false);
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
  });

  it('skips a failed key step without acknowledging', async () => {
    mocks.getEncryptionKey.mockRejectedValue(new Error('down'));
    const user = userEvent.setup();
    await keyStep(user);
    await screen.findByRole('alert');
    await user.click(screen.getByRole('button', { name: 'Skip for now' }));
    expect(await screen.findByText('Step 3 of 3')).toBeTruthy();
    expect(mocks.acknowledgeEncryptionKey).not.toHaveBeenCalled();
  });

  it('does not request the key while no password is set, and shows why', async () => {
    mocks.auth.isPasswordSet = false;
    const user = userEvent.setup();
    await keyStep(user);
    expect((await screen.findByRole('alert')).textContent).toBe('Set the application password before viewing the encryption key.');
    expect(mocks.getEncryptionKey).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(mocks.refreshStatus).toHaveBeenCalled();
    expect(mocks.getEncryptionKey).not.toHaveBeenCalled();
  });

  it('uses Mac data folder copy on the key step when running in the Mac app', async () => {
    const user = userEvent.setup();
    renderSteps(macState({ encryptionKey: { source: 'generated', backupAcknowledged: false } }));
    await user.click(await screen.findByRole('radio', { name: /Local network only/ }));
    await user.click(screen.getByRole('button', { name: 'Continue' }));
    expect(await screen.findByText(/A copy is kept in your MinusPod data folder \(Open Data Folder in the menu bar\)\./)).toBeTruthy();
  });

  it('shows the confirmation error fallback when acknowledging fails without a detail', async () => {
    mocks.acknowledgeEncryptionKey.mockRejectedValueOnce('boom');
    const user = userEvent.setup();
    await keyStep(user);
    await screen.findByText('placeholder-key-0123456789');
    await user.click(screen.getByLabelText('I saved this key'));
    await user.click(screen.getByRole('button', { name: 'Continue' }));
    expect((await screen.findByRole('alert')).textContent).toBe('Could not save your confirmation. Try again.');
  });

  it('requests the key once when a password is set', async () => {
    const user = userEvent.setup();
    await keyStep(user);
    expect(await screen.findByText('placeholder-key-0123456789')).toBeTruthy();
    expect(mocks.getEncryptionKey).toHaveBeenCalledTimes(1);
  });

  it('skips the key step when it is acknowledged or not generated', () => {
    renderSteps(state({ encryptionKey: { source: 'generated', backupAcknowledged: true } }));
    expect(screen.getByText('Step 1 of 2')).toBeTruthy();
  });

  it('finishes and opens AI settings when no provider is set up', async () => {
    const user = userEvent.setup();
    renderSteps(state({ llmConfigured: false }));
    await user.click(screen.getByRole('button', { name: 'Skip for now' }));
    await user.click(await screen.findByRole('button', { name: 'Finish and choose a provider' }));
    await waitFor(() => expect(mocks.completeSetup).toHaveBeenCalled());
    expect(mocks.navigate).toHaveBeenCalledWith('/settings#llm-provider');
  });

  it('offers a plain Finish when a provider is configured', async () => {
    const user = userEvent.setup();
    renderSteps(state());
    await user.click(screen.getByRole('button', { name: 'Skip for now' }));
    await user.click(await screen.findByRole('button', { name: 'Finish' }));
    await waitFor(() => expect(mocks.completeSetup).toHaveBeenCalled());
    await waitFor(() => expect(mocks.refreshStatus).toHaveBeenCalled());
    expect(mocks.navigate).not.toHaveBeenCalled();
  });

  it('shows Finishing... while completing setup and uses Skip for now when no provider is set up', async () => {
    let resolveComplete!: () => void;
    mocks.completeSetup.mockImplementation(() => new Promise<void>((res) => { resolveComplete = res; }));
    const user = userEvent.setup();
    renderSteps(state({ llmConfigured: false }));
    await user.click(screen.getByRole('button', { name: 'Skip for now' }));
    const skipBtn = await screen.findByRole('button', { name: 'Skip for now' }) as HTMLButtonElement;
    const providerBtn = screen.getByRole('button', { name: 'Finish and choose a provider' }) as HTMLButtonElement;
    await user.click(skipBtn);
    expect(skipBtn.textContent).toBe('Finishing...');
    expect(skipBtn.disabled).toBe(true);
    expect(providerBtn.textContent).toBe('Finish and choose a provider');
    expect(providerBtn.disabled).toBe(true);
    resolveComplete();
    await waitFor(() => expect(mocks.refreshStatus).toHaveBeenCalled());
  });
});
