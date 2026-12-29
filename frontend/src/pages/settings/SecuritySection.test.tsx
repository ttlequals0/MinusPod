/**
 * SecuritySection (#461): the no-password warning is state-aware. No password and no passphrase: full
 * warning; passphrase set: same severity, noting it encrypts keys but does not restrict access; password
 * set: none.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import SecuritySection from './SecuritySection';
import type { Settings } from '../../api/types';
import { ApiError } from '../../api/client';
import { hasUnsavedChanges } from '../../hooks/useUnsavedChanges';

const mockSetPassword = vi.fn();
const mockRemovePassword = vi.fn();
const mockListApiTokens = vi.fn();

vi.mock('../../api/auth', () => ({
  setPassword: (...args: unknown[]) => mockSetPassword(...args),
  removePassword: (...args: unknown[]) => mockRemovePassword(...args),
}));

vi.mock('../../api/apiTokens', () => ({
  API_TOKENS_QUERY_KEY: ['api-tokens'],
  listApiTokens: (...args: unknown[]) => mockListApiTokens(...args),
  revokeAllApiTokens: vi.fn(),
  revokeApiToken: vi.fn(),
  createApiToken: vi.fn(),
}));

const mockGetSettings = vi.fn();
const mockUpdateSettings = vi.fn();

vi.mock('../../api/settings', () => ({
  getSystemStatus: () => Promise.resolve({ settings: {} }),
  getSettings: (...args: unknown[]) => mockGetSettings(...args),
  updateSettings: (...args: unknown[]) => mockUpdateSettings(...args),
}));

const mockGetSetupState = vi.fn();
const mockGetEncryptionKey = vi.fn();

vi.mock('../../api/setup', () => ({
  SETUP_STATE_QUERY_KEY: ['setup', 'state'],
  getSetupState: (...args: unknown[]) => mockGetSetupState(...args),
  getEncryptionKey: (...args: unknown[]) => mockGetEncryptionKey(...args),
}));

const NO_PASSWORD_TEXT = /No password is set, so anyone with network access has full control/;
const PASSPHRASE_TEXT = /The master passphrase encrypts stored API keys but does not limit access to the app\. Set a password below to protect it\./;

function makeSettings(overrides: Partial<Settings> = {}): Settings {
  return {
    jitBlockedUserAgents: { value: [], isDefault: true },
    ...overrides,
  } as Settings;
}

function makeClient() {
  return new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0 }, mutations: { retry: false } },
  });
}

function renderSection(props: { isPasswordSet: boolean; cryptoReady?: boolean; setupAccess?: 'none' | 'token' | 'unavailable' | null }) {
  return render(
    <QueryClientProvider client={makeClient()}>
      <SecuritySection
        isPasswordSet={props.isPasswordSet}
        cryptoReady={props.cryptoReady}
        setupAccess={props.setupAccess}
        logout={vi.fn()}
        refreshStatus={vi.fn()}
      />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  localStorage.setItem('settings-section-security', 'true');
  vi.clearAllMocks();
  mockGetSettings.mockResolvedValue(makeSettings());
  mockUpdateSettings.mockResolvedValue({ message: 'ok' });
  mockListApiTokens.mockResolvedValue([]);
  mockSetPassword.mockResolvedValue({ message: 'ok', passwordSet: true, apiTokensRevoked: 0 });
  mockRemovePassword.mockResolvedValue({ message: 'ok', passwordSet: false, apiTokensRevoked: 0 });
  mockGetSetupState.mockResolvedValue({
    complete: true, baseUrl: { value: 'http://x', source: 'default' },
    encryptionKey: { source: 'none', backupAcknowledged: false }, llmConfigured: true,
  });
  mockGetEncryptionKey.mockResolvedValue('placeholder-key-0123456789');
});

describe('SecuritySection hardened controls', () => {
  it('shows offline rotation instructions instead of accepting a passphrase', async () => {
    renderSection({ isPasswordSet: true, cryptoReady: true });
    expect(await screen.findByText(/Stop every MinusPod worker/)).toBeDefined();
    expect(screen.queryByRole('button', { name: /Rotate Master Passphrase/ })).toBeNull();
  });

});

describe('SecuritySection generated encryption key', () => {
  const generated = (backupAcknowledged: boolean) => mockGetSetupState.mockResolvedValue({
    complete: true, baseUrl: { value: 'http://x', source: 'default' },
    encryptionKey: { source: 'generated', backupAcknowledged }, llmConfigured: true,
  });

  it('renders without a key control when the state call fails', async () => {
    mockGetSetupState.mockRejectedValue(new Error('Unexpected setup state response'));
    renderSection({ isPasswordSet: true, cryptoReady: true });
    await screen.findByText(/Stop every MinusPod worker/);
    expect(screen.queryByRole('button', { name: 'Show encryption key' })).toBeNull();
  });

  it('offers no key control unless the key was generated', async () => {
    renderSection({ isPasswordSet: true, cryptoReady: true });
    await screen.findByText(/Stop every MinusPod worker/);
    expect(screen.queryByRole('button', { name: 'Show encryption key' })).toBeNull();
  });

  it('reveals the key only on request, hides it again and reminds until it is acknowledged', async () => {
    generated(false);
    const user = userEvent.setup();
    renderSection({ isPasswordSet: true, cryptoReady: true });
    const show = await screen.findByRole('button', { name: 'Show encryption key' });
    expect(screen.getByText(/You have not confirmed that you saved this key/)).toBeTruthy();
    expect(mockGetEncryptionKey).not.toHaveBeenCalled();
    await user.click(show);
    expect(await screen.findByText('placeholder-key-0123456789')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Hide encryption key' }));
    expect(screen.queryByText('placeholder-key-0123456789')).toBeNull();
  });

  it('drops the reminder once the backup is acknowledged', async () => {
    generated(true);
    renderSection({ isPasswordSet: true, cryptoReady: true });
    await screen.findByRole('button', { name: 'Show encryption key' });
    expect(screen.queryByText(/You have not confirmed/)).toBeNull();
  });
});

describe('SecuritySection warning: no password, no passphrase', () => {
  it('shows the original full warning', () => {
    renderSection({ isPasswordSet: false, cryptoReady: false });

    expect(screen.queryByText(NO_PASSWORD_TEXT)).not.toBeNull();
    expect(screen.queryByText(PASSPHRASE_TEXT)).toBeNull();
  });
});

describe('SecuritySection warning: no password, passphrase set', () => {
  it('acknowledges the passphrase without weakening severity', () => {
    renderSection({ isPasswordSet: false, cryptoReady: true });

    const warning = screen.queryByText(PASSPHRASE_TEXT);
    expect(warning).not.toBeNull();
    expect(screen.queryByText(NO_PASSWORD_TEXT)).toBeNull();
    // Same warning severity styling as the original container.
    const container = warning!.closest('div');
    expect(container?.className).toContain('bg-warning/10');
    expect(container?.className).toContain('border-warning/20');
  });
});

describe('SecuritySection warning: password set', () => {
  it('shows no warning', () => {
    renderSection({ isPasswordSet: true, cryptoReady: true });

    expect(screen.queryByText(NO_PASSWORD_TEXT)).toBeNull();
    expect(screen.queryByText(PASSPHRASE_TEXT)).toBeNull();
    // Password-set state still renders its normal UI.
    expect(screen.queryByText('Current password')).not.toBeNull();
    expect(screen.queryByRole('button', { name: 'Log out' })).not.toBeNull();
  });
});

describe('SecuritySection password form', () => {
  it('carries a hidden username field for password managers', () => {
    const { container } = renderSection({ isPasswordSet: true, cryptoReady: true });

    const username = container.querySelector('input[autocomplete="username"]');
    expect(username).not.toBeNull();
    expect((username as HTMLInputElement).hidden).toBe(true);
    expect(username!.closest('form')).toBe(
      container.querySelector('#newPassword')!.closest('form'));
  });

  it('does not mark the page dirty for Current password alone, only once New password is typed', async () => {
    renderSection({ isPasswordSet: true, cryptoReady: true });
    const user = userEvent.setup();
    expect(hasUnsavedChanges()).toBe(false);

    await user.type(document.getElementById('currentPassword')!, 'old-password-123');
    expect(hasUnsavedChanges()).toBe(false);

    await user.type(document.getElementById('newPassword')!, 'a');
    await waitFor(() => expect(hasUnsavedChanges()).toBe(true));
  });

  it('requires confirmation before removing the password and cancels cleanly', async () => {
    renderSection({ isPasswordSet: true, cryptoReady: true });
    const user = userEvent.setup();

    await user.type(document.getElementById('currentPassword')!, 'old-password-123');
    await user.click(screen.getByRole('button', { name: 'Remove password' }));

    expect(await screen.findByRole('dialog')).toBeDefined();
    expect(screen.getByText('Remove password?')).toBeDefined();
    expect(mockRemovePassword).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(mockRemovePassword).not.toHaveBeenCalled();
  });

  it('removes the password after confirming in the modal', async () => {
    renderSection({ isPasswordSet: true, cryptoReady: true });
    const user = userEvent.setup();

    await user.type(document.getElementById('currentPassword')!, 'old-password-123');
    await user.click(screen.getByRole('button', { name: 'Remove password' }));

    const dialog = await screen.findByRole('dialog');
    const confirmBtn = Array.from(dialog.querySelectorAll('button')).find((b) => b.textContent === 'Remove password')!;
    await user.click(confirmBtn);

    await waitFor(() => expect(mockRemovePassword).toHaveBeenCalledWith('old-password-123'));
    expect(await screen.findByText('Password protection removed.')).toBeDefined();
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});

describe('SecuritySection revoke API tokens option', () => {
  const token = { id: 1, name: 'ci', prefix: 'a1b2c3d4', createdAt: '2026-01-01T00:00:00Z', lastUsedAt: null };

  it('is checked by default and sends revokeApiTokens true', async () => {
    mockListApiTokens.mockResolvedValue([token]);
    renderSection({ isPasswordSet: true });
    const box = await screen.findByRole('checkbox', { name: 'Also revoke API tokens' }) as HTMLInputElement;
    expect(box.checked).toBe(true);
    expect(box.disabled).toBe(true);
    expect(screen.getByText('Removing the password always revokes API tokens.')).toBeDefined();
    const user = userEvent.setup();
    await user.type(document.getElementById('currentPassword')!, 'old-password-123');
    await user.type(document.getElementById('newPassword')!, 'new-password-1234');
    await user.type(document.getElementById('confirmPassword')!, 'new-password-1234');
    expect(box.disabled).toBe(false);
    expect(screen.getByText('Uncheck to keep scripts and integrations working after the change.')).toBeDefined();
    await user.click(screen.getByRole('button', { name: 'Change password' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Change password?')).toBeDefined();
    expect(within(dialog).getByText('Existing API tokens will be revoked.')).toBeDefined();
    await user.click(within(dialog).getByRole('button', { name: 'Change password' }));
    expect(mockSetPassword).toHaveBeenCalledWith('new-password-1234', 'old-password-123', true, undefined);
  });

  it('sends false when unchecked', async () => {
    mockListApiTokens.mockResolvedValue([token]);
    renderSection({ isPasswordSet: true });
    const user = userEvent.setup();
    const box = await screen.findByRole('checkbox', { name: 'Also revoke API tokens' });
    await user.type(document.getElementById('currentPassword')!, 'old-password-123');
    await user.type(document.getElementById('newPassword')!, 'new-password-1234');
    await user.type(document.getElementById('confirmPassword')!, 'new-password-1234');
    await user.click(box);
    await user.click(screen.getByRole('button', { name: 'Change password' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Change password?')).toBeDefined();
    expect(within(dialog).getByText('Existing API tokens will stay active.')).toBeDefined();
    await user.click(within(dialog).getByRole('button', { name: 'Change password' }));
    expect(mockSetPassword).toHaveBeenCalledWith('new-password-1234', 'old-password-123', false, undefined);
  });

  it('closes the change password dialog on cancel without calling setPassword', async () => {
    mockListApiTokens.mockResolvedValue([token]);
    renderSection({ isPasswordSet: true });
    const user = userEvent.setup();
    await user.type(document.getElementById('currentPassword')!, 'old-password-123');
    await user.type(document.getElementById('newPassword')!, 'new-password-1234');
    await user.type(document.getElementById('confirmPassword')!, 'new-password-1234');
    await user.click(screen.getByRole('button', { name: 'Change password' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(mockSetPassword).not.toHaveBeenCalled();
  });

  it('is hidden when no password is set or the loaded list is empty', async () => {
    renderSection({ isPasswordSet: false });
    expect(screen.queryByRole('checkbox', { name: 'Also revoke API tokens' })).toBeNull();
    renderSection({ isPasswordSet: true });
    await waitFor(() => expect(mockListApiTokens).toHaveBeenCalled());
    await waitFor(() => expect(screen.queryByRole('checkbox', { name: 'Also revoke API tokens' })).toBeNull());
  });

  it('stays visible while the token list is loading', async () => {
    mockListApiTokens.mockReturnValue(new Promise(() => {}));
    renderSection({ isPasswordSet: true });
    expect(await screen.findByRole('checkbox', { name: 'Also revoke API tokens' })).toBeDefined();
  });

  it('stays visible when the token list fails to load', async () => {
    mockListApiTokens.mockRejectedValue(new Error('boom'));
    renderSection({ isPasswordSet: true });
    expect(await screen.findByRole('checkbox', { name: 'Also revoke API tokens' })).toBeDefined();
    await waitFor(() => expect(mockListApiTokens).toHaveBeenCalled());
    expect(screen.getByRole('checkbox', { name: 'Also revoke API tokens' })).toBeDefined();
  });
});

const ADD_BUTTON_NAME = 'Add agent';

describe('SecuritySection blocked user agents', () => {
  it('renders existing patterns as table rows with a named remove button', async () => {
    mockGetSettings.mockResolvedValue(makeSettings({
      jitBlockedUserAgents: { value: ['PocketCasts', '^atc/'], isDefault: false },
    }));
    renderSection({ isPasswordSet: true, cryptoReady: true });

    expect((await screen.findAllByText('PocketCasts')).length).toBeGreaterThan(0);
    expect(screen.getAllByText('^atc/').length).toBeGreaterThan(0);
    expect(screen.getByRole('columnheader', { name: 'Agent' })).toBeDefined();
    expect(screen.getAllByRole('button', { name: 'Remove ^atc/' }).length).toBeGreaterThan(0);
  });

  it('shows an empty state when no agents are listed', async () => {
    mockGetSettings.mockResolvedValue(makeSettings());
    renderSection({ isPasswordSet: true, cryptoReady: true });

    expect(await screen.findByText('No agents yet.')).toBeDefined();
  });

  it('adding one calls updateSettings with the appended array', async () => {
    mockGetSettings.mockResolvedValue(makeSettings({
      jitBlockedUserAgents: { value: ['PocketCasts'], isDefault: false },
    }));
    renderSection({ isPasswordSet: true, cryptoReady: true });

    await screen.findAllByText('PocketCasts');
    await userEvent.click(screen.getByRole('button', { name: ADD_BUTTON_NAME }));
    await userEvent.type(screen.getByLabelText('New blocked agent pattern'), '^atc/');
    await userEvent.click(screen.getByRole('button', { name: 'Add' }));

    expect(mockUpdateSettings).toHaveBeenCalledWith({
      jitBlockedUserAgents: ['PocketCasts', '^atc/'],
    });
  });

  it('removing one calls updateSettings with the filtered array', async () => {
    mockGetSettings.mockResolvedValue(makeSettings({
      jitBlockedUserAgents: { value: ['PocketCasts', '^atc/'], isDefault: false },
    }));
    renderSection({ isPasswordSet: true, cryptoReady: true });

    await screen.findAllByText('PocketCasts');
    await userEvent.click(screen.getAllByRole('button', { name: 'Remove PocketCasts' })[0]);

    expect(mockUpdateSettings).toHaveBeenCalledWith({
      jitBlockedUserAgents: ['^atc/'],
    });
  });

  it('a failed add keeps the editor open with its value and shows the error', async () => {
    mockGetSettings.mockResolvedValue(makeSettings());
    mockUpdateSettings.mockRejectedValueOnce(new Error('jitBlockedUserAgents entries must be 1-200 characters'));
    renderSection({ isPasswordSet: true, cryptoReady: true });

    await screen.findByRole('button', { name: ADD_BUTTON_NAME });
    await userEvent.click(screen.getByRole('button', { name: ADD_BUTTON_NAME }));
    const input = screen.getByLabelText('New blocked agent pattern');
    await userEvent.type(input, '^atc/');
    await userEvent.click(screen.getByRole('button', { name: 'Add' }));

    expect(await screen.findByText('jitBlockedUserAgents entries must be 1-200 characters')).toBeDefined();
    expect((screen.getByLabelText('New blocked agent pattern') as HTMLInputElement).value).toBe('^atc/');
  });

  it('shows helper text explaining the matching rule', async () => {
    mockGetSettings.mockResolvedValue(makeSettings());
    renderSection({ isPasswordSet: true, cryptoReady: true });

    expect(await screen.findByText(/case-insensitive; matches anywhere unless the pattern starts with \^/i)).toBeDefined();
  });
});

describe('SecuritySection first password from a remote device', () => {
  const PW = 'a-long-application-password';

  it('asks for the setup token and sends it as the setup header value', async () => {
    const user = userEvent.setup();
    renderSection({ isPasswordSet: false, setupAccess: 'token' });
    await user.type(screen.getByLabelText('Setup token'), ' tok ');
    await user.type(screen.getByLabelText('Set password'), PW);
    await user.type(screen.getByLabelText('Confirm password'), PW);
    await user.click(screen.getByRole('button', { name: 'Set password' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Set password' }));
    await waitFor(() => expect(mockSetPassword).toHaveBeenCalledWith(PW, '', undefined, 'tok'));
  });

  it('keeps the submit button disabled until a token is entered', async () => {
    const user = userEvent.setup();
    renderSection({ isPasswordSet: false, setupAccess: 'token' });
    await user.type(screen.getByLabelText('Set password'), PW);
    expect((screen.getByRole('button', { name: 'Set password' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('maps a wrong token to the setup message', async () => {
    mockSetPassword.mockRejectedValue(new ApiError('Remote setup requires a setup token', 403));
    const user = userEvent.setup();
    renderSection({ isPasswordSet: false, setupAccess: 'token' });
    await user.type(screen.getByLabelText('Setup token'), 'bad');
    await user.type(screen.getByLabelText('Set password'), PW);
    await user.type(screen.getByLabelText('Confirm password'), PW);
    await user.click(screen.getByRole('button', { name: 'Set password' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Set password' }));
    expect((await screen.findByText('That setup token is not correct.')).getAttribute('role')).toBe('alert');
  });

  it('shows the setup guidance instead of the form when no token is configured', () => {
    renderSection({ isPasswordSet: false, setupAccess: 'unavailable' });
    expect(screen.queryByLabelText('Set password')).toBeNull();
    expect(screen.getByText(/Open MinusPod in a browser on the server itself/)).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Installation guide' })).toBeTruthy();
  });

  it('shows no token field when none is needed or a password exists', () => {
    renderSection({ isPasswordSet: false, setupAccess: 'none' });
    expect(screen.queryByLabelText('Setup token')).toBeNull();
  });

  it('uses Mac-aware provider key encryption copy when running in the Mac app', async () => {
    const qc = makeClient();
    qc.setQueryData(['status'], { settings: { baseUrlSource: 'app' } });
    render(
      <QueryClientProvider client={qc}>
        <SecuritySection
          isPasswordSet={true}
          cryptoReady={true}
          logout={vi.fn()}
          refreshStatus={vi.fn()}
        />
      </QueryClientProvider>,
    );
    expect(await screen.findByText("Provider API keys are encrypted with this Mac's local encryption key.")).toBeDefined();
    expect(screen.getByText('The encryption key is stored in the MinusPod data folder (choose Open Data Folder from the menu bar).')).toBeDefined();
    expect(screen.queryByText(/MINUSPOD_MASTER_PASSPHRASE/)).toBeNull();
    expect(screen.queryByText(/rotate_master_passphrase\.py/)).toBeNull();
  });
});
