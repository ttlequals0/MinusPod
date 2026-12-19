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
  navigate: vi.fn(),
  refreshStatus: vi.fn(),
  auth: { isPasswordSet: true },
}));

vi.mock('../context/AuthContext', () => ({ useAuth: () => ({ refreshStatus: mocks.refreshStatus, isPasswordSet: mocks.auth.isPasswordSet }) }));

vi.mock('../context/ThemeContext', () => ({ useTheme: () => ({ theme: 'light' }) }));
vi.mock('../api/setup', () => ({ SETUP_STATE_QUERY_KEY: ['setup', 'state'], ...mocks }));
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
});

describe('SetupSteps', () => {
  it('skips the address step when the MinusPod app supplies the address', () => {
    renderSteps(state({ baseUrl: { value: 'http://mac.local:8000', source: 'app' } }));
    expect(screen.queryByLabelText('Feed address')).toBeNull();
    expect(screen.getByText('Step 1 of 1')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Finish' })).toBeTruthy();
  });

  it('counts the key step after skipping the address step', () => {
    renderSteps(state({
      baseUrl: { value: 'http://mac.local:8000', source: 'app' },
      encryptionKey: { source: 'generated', backupAcknowledged: false },
    }));
    expect(screen.getByText('Step 1 of 2')).toBeTruthy();
    expect(screen.getByText('Save your encryption key')).toBeTruthy();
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
    expect((await screen.findByRole('alert')).textContent).toContain('Set the application password');
    expect(mocks.getEncryptionKey).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(mocks.refreshStatus).toHaveBeenCalled();
    expect(mocks.getEncryptionKey).not.toHaveBeenCalled();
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
});
