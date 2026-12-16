import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import FirstRunSetup from './FirstRunSetup';
import { ApiError } from '../api/client';

const mockRefreshStatus = vi.fn();
const mockSetPassword = vi.fn();
let access: 'none' | 'token' | 'unavailable' = 'token';
let source: 'env' | 'generated' | null = 'env';

vi.mock('../context/ThemeContext', () => ({ useTheme: () => ({ theme: 'light' }) }));
vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({ setupAccess: access, setupTokenSource: source, refreshStatus: mockRefreshStatus }),
}));
vi.mock('../api/auth', () => ({ setPassword: (...args: unknown[]) => mockSetPassword(...args) }));

const PW = 'a-long-application-password';

async function fill(user: ReturnType<typeof userEvent.setup>, pw = PW, confirm = PW, token?: string) {
  if (token !== undefined) await user.type(screen.getByLabelText('Setup token'), token);
  await user.type(screen.getByLabelText('New password'), pw);
  await user.type(screen.getByLabelText('Confirm password'), confirm);
}

beforeEach(() => {
  mockRefreshStatus.mockReset().mockResolvedValue({});
  mockSetPassword.mockReset().mockResolvedValue({});
  access = 'token';
  source = 'env';
});

describe('FirstRunSetup', () => {
  it('explains the new install and asks for a token when one is needed', () => {
    render(<FirstRunSetup />);
    expect(screen.getByText(/This is a new install/)).toBeTruthy();
    expect(screen.getByLabelText('Setup token')).toBeTruthy();
    expect(screen.getAllByText(/MINUSPOD_SETUP_TOKEN/).length).toBeGreaterThan(0);
  });

  it('tells a generated token to be found in the container log', () => {
    source = 'generated';
    render(<FirstRunSetup />);
    expect(screen.getByText('docker compose logs minuspod').tagName).toBe('CODE');
    expect(screen.getByText(/reverse proxy or from outside your local network/)).toBeTruthy();
    expect(screen.queryByText('-f docker-compose.cpu.yml')).toBeNull();
    expect(screen.queryByText('.env')).toBeNull();
  });

  it('skips the done screen for a generated token', async () => {
    source = 'generated';
    const user = userEvent.setup();
    render(<FirstRunSetup />);
    await fill(user, PW, PW, 'tok');
    await user.click(screen.getByRole('button', { name: 'Set password' }));
    await waitFor(() => expect(mockRefreshStatus).toHaveBeenCalled());
    expect(screen.queryByText('Password set.')).toBeNull();
  });

  it('asks for docker compose up -d, not a restart, after an env token', async () => {
    const user = userEvent.setup();
    render(<FirstRunSetup />);
    await fill(user, PW, PW, 'tok');
    await user.click(screen.getByRole('button', { name: 'Set password' }));
    expect(await screen.findByText('Password set.')).toBeTruthy();
    expect(screen.getByText('docker compose up -d').tagName).toBe('CODE');
    expect(screen.queryByText(/restart MinusPod/)).toBeNull();
  });

  it('hides the token field when none is needed and refreshes after setting the password', async () => {
    access = 'none';
    const user = userEvent.setup();
    render(<FirstRunSetup />);
    expect(screen.queryByLabelText('Setup token')).toBeNull();
    await fill(user);
    await user.click(screen.getByRole('button', { name: 'Set password' }));
    await waitFor(() => expect(mockRefreshStatus).toHaveBeenCalled());
    expect(mockSetPassword).toHaveBeenCalledWith(PW, undefined, undefined, undefined);
  });

  it('shows no form and a docs link when no token is configured', () => {
    access = 'unavailable';
    render(<FirstRunSetup />);
    expect(screen.queryByLabelText('New password')).toBeNull();
    expect(screen.getByRole('link', { name: 'Installation guide' }).getAttribute('href')).toContain('docs/installation.md');
    expect(screen.getByText(/Open MinusPod in a browser on the server itself/)).toBeTruthy();
  });

  it('uses the Security form validation messages', async () => {
    const user = userEvent.setup();
    render(<FirstRunSetup />);
    await fill(user, 'short', 'different', 'tok');
    await user.click(screen.getByRole('button', { name: 'Set password' }));
    expect((await screen.findByRole('alert')).textContent).toContain('Passwords do not match.');
    await user.clear(screen.getByLabelText('Confirm password'));
    await user.type(screen.getByLabelText('Confirm password'), 'short');
    await user.click(screen.getByRole('button', { name: 'Set password' }));
    expect((await screen.findByRole('alert')).textContent).toContain('Password must be at least 12 characters.');
    expect(mockSetPassword).not.toHaveBeenCalled();
  });

  it('sends the token and then reminds the operator to remove it', async () => {
    const user = userEvent.setup();
    render(<FirstRunSetup />);
    await fill(user, PW, PW, ' tok ');
    await user.click(screen.getByRole('button', { name: 'Set password' }));
    expect(await screen.findByText('Password set.')).toBeTruthy();
    expect(mockSetPassword).toHaveBeenCalledWith(PW, undefined, undefined, 'tok');
    expect(screen.getByText(/Remove/).textContent).toContain('MINUSPOD_SETUP_TOKEN');
    expect(mockRefreshStatus).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Continue' }));
    expect(mockRefreshStatus).toHaveBeenCalled();
  });

  it('shows an inline error for a wrong token', async () => {
    mockSetPassword.mockRejectedValue(new ApiError('Remote setup requires a setup token', 403));
    const user = userEvent.setup();
    render(<FirstRunSetup />);
    await fill(user, PW, PW, 'bad');
    await user.click(screen.getByRole('button', { name: 'Set password' }));
    expect((await screen.findByRole('alert')).textContent).toContain('That setup token is not correct.');
    expect((screen.getByLabelText('New password') as HTMLInputElement).value).toBe(PW);
  });

  it('shows the lockout wait', async () => {
    mockSetPassword.mockRejectedValue(new ApiError('Too many', 429, { retryAfterSeconds: 900 }));
    const user = userEvent.setup();
    render(<FirstRunSetup />);
    await fill(user, PW, PW, 'bad');
    await user.click(screen.getByRole('button', { name: 'Set password' }));
    expect((await screen.findByRole('alert')).textContent).toContain('Try again in 15 minutes.');
  });
});
