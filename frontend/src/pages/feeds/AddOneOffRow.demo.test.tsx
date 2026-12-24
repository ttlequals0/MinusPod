import { describe, it, expect, vi } from 'vitest';
import { MemoryRouter } from 'react-router';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import AddOneOffRow from './AddOneOffRow';

vi.mock('../../demo/flag', () => ({ IS_DEMO: true }));

describe('AddOneOffRow in the demo', () => {
  it('disables the field without the YouTube-off notice and keeps the tooltip', () => {
    const { container } = render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter><AddOneOffRow slug="one-offs" youtubeOff={false} title="Read-only demo" /></MemoryRouter>
      </QueryClientProvider>,
    );
    expect((screen.getByLabelText('Add a YouTube link') as HTMLInputElement).disabled).toBe(true);
    expect(screen.queryByText(/YouTube feeds are turned off/)).toBeNull();
    expect(screen.getByRole('note').textContent).toBe('Adding videos is disabled in the demo.');
    expect(container.querySelector('form')?.getAttribute('title')).toBe('Read-only demo');
  });

  it('shows no notice even when YouTube is also off', () => {
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter><AddOneOffRow slug="one-offs" youtubeOff /></MemoryRouter>
      </QueryClientProvider>,
    );
    expect(screen.queryByText(/YouTube feeds are turned off/)).toBeNull();
  });
});
