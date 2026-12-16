import { describe, it, expect, vi } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import { createMemoryRouter, RouterProvider, useLocation } from 'react-router';
import { sponsorsRedirectLoader, SetupGate } from './App';
import { AuthProvider } from './context/AuthContext';
import type { AuthStatus } from './api/auth';

let statusCall: () => Promise<AuthStatus> = () => new Promise(() => {});
vi.mock('./api/auth', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./api/auth')>()),
  getAuthStatus: () => statusCall(),
}));
vi.mock('./components/SetupStepsGate', () => ({ default: ({ children }: { children: React.ReactNode }) => <>{children}</> }));
vi.mock('./pages/FirstRunSetup', () => ({ default: () => <div>first run screen</div> }));

function Where() {
  const { pathname, search } = useLocation();
  return <div data-testid="where">{pathname + search}</div>;
}

describe('sponsorsRedirectLoader', () => {
  it('sends /sponsors?q=x to /patterns?tab=sponsors&q=x', async () => {
    const router = createMemoryRouter(
      [
        { path: '/sponsors', loader: sponsorsRedirectLoader },
        { path: '/patterns', element: <Where /> },
      ],
      { initialEntries: ['/sponsors?q=x&tab=other'] },
    );
    render(<RouterProvider router={router} />);
    const text = (await screen.findByTestId('where')).textContent!;
    const params = new URLSearchParams(text.split('?')[1]);
    expect(text.startsWith('/patterns?')).toBe(true);
    expect(params.get('tab')).toBe('sponsors');
    expect(params.get('q')).toBe('x');
  });
});

describe('SetupGate', () => {
  const renderGate = () => render(
    <AuthProvider><SetupGate><div>app pages</div></SetupGate></AuthProvider>,
  );

  it('mounts no pages and no setup screen until the status call resolves', async () => {
    let resolve!: (s: AuthStatus) => void;
    statusCall = () => new Promise<AuthStatus>((r) => { resolve = r; });
    renderGate();
    expect(screen.queryByText('app pages')).toBeNull();
    expect(screen.queryByText('first run screen')).toBeNull();
    resolve({ passwordSet: false, authenticated: false, setupRequired: true, setupAccess: 'none' });
    expect(await screen.findByText('first run screen')).toBeTruthy();
    expect(screen.queryByText('app pages')).toBeNull();
  });

  it('renders the pages after a grace period when the status call is slow, then swaps to setup if it resolves', async () => {
    vi.useFakeTimers();
    try {
      let resolve!: (s: AuthStatus) => void;
      statusCall = () => new Promise<AuthStatus>((r) => { resolve = r; });
      renderGate();
      expect(screen.queryByText('app pages')).toBeNull();
      await act(async () => { await vi.advanceTimersByTimeAsync(2100); });
      expect(screen.getByText('app pages')).toBeTruthy();
      await act(async () => { resolve({ passwordSet: false, authenticated: false, setupRequired: true, setupAccess: 'none' }); });
      expect(screen.getByText('first run screen')).toBeTruthy();
      expect(screen.queryByText('app pages')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('renders the pages once status says no setup is needed', async () => {
    statusCall = async () => ({ passwordSet: true, authenticated: true, setupRequired: false, setupAccess: null });
    renderGate();
    expect(await screen.findByText('app pages')).toBeTruthy();
  });

  it('still renders the pages when the status call fails', async () => {
    statusCall = async () => { throw new Error('backend down'); };
    vi.spyOn(console, 'error').mockImplementation(() => {});
    renderGate();
    expect(await screen.findByText('app pages')).toBeTruthy();
    expect(screen.queryByText('first run screen')).toBeNull();
  });
});
