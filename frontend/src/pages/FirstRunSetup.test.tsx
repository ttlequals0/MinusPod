import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import FirstRunSetup from './FirstRunSetup';
import { ApiError } from '../api/client';

const mockRefreshStatus = vi.fn();
const mockSetPassword = vi.fn();
let access: 'none' | 'token' | 'unavailable' = 'token';
let source: 'env' | 'generated' | null = 'env';
let logLocation: 'container' | 'file' | 'console' | null = null;

vi.mock('../context/ThemeContext', () => ({ useTheme: () => ({ theme: 'light' }) }));
vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({ setupAccess: access, setupTokenSource: source, setupLogLocation: logLocation, refreshStatus: mockRefreshStatus }),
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
  logLocation = null;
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

  it('keeps the Docker wording for a container and for a server that does not report a location', () => {
    source = 'generated';
    logLocation = 'container';
    const { container, unmount } = render(<FirstRunSetup />);
    const text = container.querySelector('#setup-token-help')?.textContent;
    expect(text).toBe('MinusPod asks for this token when you open it through a reverse proxy or from outside your local network. Find it with docker compose logs minuspod, or open MinusPod directly on your local network to skip it.');
    unmount();
    logLocation = null;
    expect(render(<FirstRunSetup />).container.querySelector('#setup-token-help')?.textContent).toBe(text);
  });

  it('points to the log file when the server writes one', () => {
    source = 'generated';
    logLocation = 'file';
    render(<FirstRunSetup />);
    expect(screen.getByText('MINUSPOD_LOG_FILE').tagName).toBe('CODE');
    expect(screen.queryByText('docker compose logs minuspod')).toBeNull();
  });

  it('points to the terminal or service for a console install', () => {
    source = 'generated';
    logLocation = 'console';
    render(<FirstRunSetup />);
    expect(screen.getByText(/terminal or service that started MinusPod/)).toBeTruthy();
    expect(screen.queryByText('docker compose logs minuspod')).toBeNull();
  });

  it('drops the compose and .env steps for an env token on a host install', async () => {
    logLocation = 'console';
    const user = userEvent.setup();
    render(<FirstRunSetup />);
    expect(screen.queryByText('.env')).toBeNull();
    await fill(user, PW, PW, 'tok');
    await user.click(screen.getByRole('button', { name: 'Set password' }));
    expect(await screen.findByText('Password set.')).toBeTruthy();
    expect(screen.queryByText('docker compose up -d')).toBeNull();
    expect(screen.getByText(/restart MinusPod/)).toBeTruthy();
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

  it('says to restart instead of docker compose on a host install with no token', () => {
    access = 'unavailable';
    logLocation = 'file';
    render(<FirstRunSetup />);
    expect(screen.queryByText('docker compose up -d')).toBeNull();
    expect(screen.getByText(/restart MinusPod, then reload this page/)).toBeTruthy();
  });

  it('uses the Security form validation messages', async () => {
    const user = userEvent.setup();
    render(<FirstRunSetup />);
    await fill(user, 'short', 'different', 'tok');
    await user.click(screen.getByRole('button', { name: 'Set password' }));
    expect((await screen.findByRole('alert')).textContent).toContain('Passwords do not match.');
    expect(screen.getByLabelText('Confirm password').getAttribute('aria-invalid')).toBe('true');
    expect(screen.getByLabelText('Confirm password').className).toContain('aria-invalid:border-destructive');
    await user.clear(screen.getByLabelText('Confirm password'));
    await user.type(screen.getByLabelText('Confirm password'), 'short');
    await user.click(screen.getByRole('button', { name: 'Set password' }));
    expect((await screen.findByRole('alert')).textContent).toContain('Password must be at least 12 characters.');
    expect(screen.getByLabelText('New password').getAttribute('aria-invalid')).toBe('true');
    expect(screen.getByLabelText('New password').className).toContain('aria-invalid:border-destructive');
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
