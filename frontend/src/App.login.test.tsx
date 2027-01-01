import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { createMemoryRouter, Link, RouterProvider } from 'react-router';
import { AuthProvider } from './context/AuthContext';
import { RootLayout } from './App';

vi.mock('./components/GlobalStatusBar', () => ({ default: () => <div>status bar</div> }));
vi.mock('./components/SetupStepsGate', () => ({ default: ({ children }: { children: React.ReactNode }) => <>{children}</> }));
vi.mock('./api/auth', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./api/auth')>()),
  getAuthStatus: async () => ({ passwordSet: true, authenticated: false, setupRequired: false, setupAccess: 'none' }),
}));

describe('RootLayout', () => {
  it('mounts the status bar only after leaving the sign-in page', async () => {
    const router = createMemoryRouter([
      {
        element: <RootLayout />,
        children: [
          { path: '/login', element: <Link to="/">sign in</Link> },
          { path: '/', element: <div>dashboard</div> },
        ],
      },
    ], { initialEntries: ['/login'] });
    render(
      <AuthProvider>
        <RouterProvider router={router} />
      </AuthProvider>,
    );
    const link = await screen.findByText('sign in');
    expect(screen.queryByText('status bar')).toBeNull();
    fireEvent.click(link);
    await screen.findByText('dashboard');
    expect(screen.getByText('status bar')).toBeTruthy();
  });
});
