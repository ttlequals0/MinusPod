import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import SetupStepsGate from './SetupStepsGate';

const mocks = vi.hoisted(() => ({
  getSetupState: vi.fn(),
  auth: { isAuthenticated: true, setupComplete: false as boolean | null | undefined },
}));
vi.mock('../context/AuthContext', () => ({ useAuth: () => mocks.auth }));
vi.mock('../api/setup', () => ({ SETUP_STATE_QUERY_KEY: ['setup', 'state'], getSetupState: mocks.getSetupState }));
vi.mock('../pages/SetupSteps', () => ({ default: () => <div>setup steps</div> }));

const renderGate = () => render(
  <QueryClientProvider client={new QueryClient()}><SetupStepsGate><div>app pages</div></SetupStepsGate></QueryClientProvider>,
);

const incomplete = {
  complete: false,
  baseUrl: { value: 'http://localhost:8000', source: 'default' },
  encryptionKey: { source: 'none', backupAcknowledged: false },
  llmConfigured: true,
};

beforeEach(() => {
  vi.clearAllMocks();
  mocks.auth.isAuthenticated = true;
  mocks.auth.setupComplete = false;
});

describe('SetupStepsGate', () => {
  it('shows the steps when the status says setup is not complete and the state is well formed', async () => {
    mocks.getSetupState.mockResolvedValue(incomplete);
    renderGate();
    expect(screen.queryByText('app pages')).toBeNull();
    expect(await screen.findByText('setup steps')).toBeTruthy();
    expect(mocks.getSetupState).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['true', true],
    ['null', null],
    ['undefined', undefined],
  ])('renders the app at once and makes no request when setupComplete is %s', (_name, value) => {
    mocks.auth.setupComplete = value;
    renderGate();
    expect(screen.getByText('app pages')).toBeTruthy();
    expect(mocks.getSetupState).not.toHaveBeenCalled();
  });

  it('makes no request before sign-in even if the flag is false', () => {
    mocks.auth.isAuthenticated = false;
    renderGate();
    expect(screen.getByText('app pages')).toBeTruthy();
    expect(mocks.getSetupState).not.toHaveBeenCalled();
  });

  it('shows the app when the state says setup is already complete', async () => {
    mocks.getSetupState.mockResolvedValue({ ...incomplete, complete: true });
    renderGate();
    expect(await screen.findByText('app pages')).toBeTruthy();
    expect(screen.queryByText('setup steps')).toBeNull();
  });

  it('falls through to the app when the state answer was rejected as malformed', async () => {
    mocks.getSetupState.mockRejectedValue(new Error('Unexpected setup state response'));
    renderGate();
    expect(await screen.findByText('app pages')).toBeTruthy();
    expect(screen.queryByText('setup steps')).toBeNull();
  });

  it('falls through to the app when the call fails', async () => {
    mocks.getSetupState.mockRejectedValue(new Error('down'));
    renderGate();
    expect(await screen.findByText('app pages')).toBeTruthy();
  });
});
