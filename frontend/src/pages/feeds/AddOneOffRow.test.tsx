import { describe, it, expect, beforeEach, vi } from 'vitest';
import { MemoryRouter } from 'react-router';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import AddOneOffRow from './AddOneOffRow';
import { YouTubeDisabledError } from '../../api/youtube';

const mockAddOneOff = vi.fn();
vi.mock('../../api/youtube', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/youtube')>()),
  addOneOff: (...args: unknown[]) => mockAddOneOff(...args),
}));

function renderRow(youtubeOff = false, pending = false) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <AddOneOffRow slug="one-offs" youtubeOff={youtubeOff} pending={pending} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...view, client };
}

describe('AddOneOffRow', () => {
  beforeEach(() => { mockAddOneOff.mockReset(); });

  it('renders the labelled field and Add video button', () => {
    renderRow();
    expect(screen.getByLabelText('Add a YouTube link')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Add video' })).toBeTruthy();
  });

  it('disables the field and button when YouTube is off', () => {
    renderRow(true);
    expect((screen.getByLabelText('Add a YouTube link') as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: 'Add video' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('disables the field without a notice while the YouTube setting loads', () => {
    renderRow(false, true);
    expect((screen.getByLabelText('Add a YouTube link') as HTMLInputElement).disabled).toBe(true);
    expect(screen.queryByText(/YouTube feeds are turned off/)).toBeNull();
  });

  it('shows the YouTube-off notice with a settings link and describes the field by it', () => {
    renderRow(true);
    expect(screen.getByText(/YouTube feeds are turned off/)).toBeTruthy();
    const link = screen.getByRole('link', { name: 'Settings' });
    expect(link.getAttribute('href')).toBe('/settings#youtube');
    const input = screen.getByLabelText('Add a YouTube link');
    expect(input.getAttribute('aria-describedby')).toBe(screen.getByText(/YouTube feeds are turned off/).id);
  });

  it('shows no notice when YouTube is on', () => {
    renderRow();
    expect(screen.queryByText(/YouTube feeds are turned off/)).toBeNull();
  });

  it('adds a link, clears the field and refreshes the feed queries', async () => {
    const user = userEvent.setup();
    mockAddOneOff.mockResolvedValue({ created: true, feedSlug: 'one-offs', feedCreated: false, episode: { id: 'e1' } });
    const { client } = renderRow();
    const invalidate = vi.spyOn(client, 'invalidateQueries');
    const input = screen.getByLabelText('Add a YouTube link') as HTMLInputElement;
    await user.type(input, 'https://youtu.be/aaaaaaaaaaa');
    await user.click(screen.getByRole('button', { name: 'Add video' }));
    await waitFor(() => expect(mockAddOneOff).toHaveBeenCalledWith('https://youtu.be/aaaaaaaaaaa'));
    await waitFor(() => expect(input.value).toBe(''));
    expect(screen.getByRole('status').textContent).toContain('Episode added.');
    const episodeLink = screen.getByRole('link', { name: 'Open episode' });
    expect(episodeLink.getAttribute('href')).toBe('/feeds/one-offs/episodes/e1');
    expect(episodeLink.className).toContain('focus-visible:ring-2');
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['episodes', 'one-offs'] });
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['feed', 'one-offs'] });
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['feeds'] });
  });

  it('shows the API message inline when the add fails and keeps the link', async () => {
    const user = userEvent.setup();
    mockAddOneOff.mockRejectedValue(new Error('That video is private'));
    renderRow();
    const input = await screen.findByLabelText('Add a YouTube link') as HTMLInputElement;
    await user.type(input, 'https://youtu.be/aaaaaaaaaaa');
    await user.click(screen.getByRole('button', { name: 'Add video' }));
    expect(await screen.findByText('That video is private')).toBeTruthy();
    expect(input.value).toBe('https://youtu.be/aaaaaaaaaaa');
  });

  it('falls back to a clear error message and alerts when YouTube is turned off on submit', async () => {
    const user = userEvent.setup();
    mockAddOneOff.mockRejectedValueOnce('unknown error');
    renderRow();
    const input = await screen.findByLabelText('Add a YouTube link') as HTMLInputElement;
    await user.type(input, 'https://youtu.be/aaaaaaaaaaa');
    await user.click(screen.getByRole('button', { name: 'Add video' }));
    expect((await screen.findByRole('alert')).textContent).toBe('Could not add this video.');

    mockAddOneOff.mockRejectedValueOnce(new YouTubeDisabledError());
    await user.click(screen.getByRole('button', { name: 'Add video' }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('YouTube feeds are turned off');
    expect(alert.className).toContain('text-destructive');
  });

  it('does not submit an empty link', () => {
    renderRow();
    expect((screen.getByRole('button', { name: 'Add video' }) as HTMLButtonElement).disabled).toBe(true);
  });
});
