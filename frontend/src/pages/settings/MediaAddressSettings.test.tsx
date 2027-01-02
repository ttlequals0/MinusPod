import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import MediaAddressSettings from './MediaAddressSettings';
import { ApiError } from '../../api/client';

const mocks = vi.hoisted(() => ({ get: vi.fn(), save: vi.fn(), test: vi.fn() }));
vi.mock('../../api/mediaAddress', async (orig) => ({
  ...(await orig<typeof import('../../api/mediaAddress')>()),
  getMediaAddress: mocks.get, saveMediaAddress: mocks.save, testMediaAddress: mocks.test,
}));

const state = (value: string | null, source: string, sendFeedKeys = false) => ({ mediaAddress: { value, source }, sendFeedKeys });
const renderIt = () => render(<QueryClientProvider client={new QueryClient()}><MediaAddressSettings /></QueryClientProvider>);

beforeEach(() => {
  vi.clearAllMocks();
  mocks.get.mockResolvedValue(state(null, 'none'));
});

describe('MediaAddressSettings', () => {
  it('saves an edited address and clears it with an empty field', async () => {
    mocks.save.mockResolvedValue(state('https://media.example.com', 'saved'));
    const user = userEvent.setup();
    renderIt();
    const input = await screen.findByLabelText('Media address');
    const save = screen.getByRole('button', { name: 'Save media address' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    await user.type(input, 'https://media.example.com');
    await user.click(save);
    await waitFor(() => expect(mocks.save).toHaveBeenCalledWith({ mediaAddress: 'https://media.example.com' }));
    expect((await screen.findByRole('status')).textContent).toBe('Media address saved.');
    mocks.save.mockResolvedValue(state(null, 'none'));
    await user.clear(input);
    await user.click(screen.getByRole('button', { name: 'Save media address' }));
    await waitFor(() => expect(mocks.save).toHaveBeenLastCalledWith({ mediaAddress: null }));
  });

  it('shows the server message when the address is rejected', async () => {
    mocks.save.mockRejectedValue(new ApiError('mediaAddress must use https', 400));
    const user = userEvent.setup();
    renderIt();
    await user.type(await screen.findByLabelText('Media address'), 'x');
    await user.click(screen.getByRole('button', { name: 'Save media address' }));
    expect((await screen.findByRole('alert')).textContent).toBe('mediaAddress must use https');
  });

  it('is read-only with a note when the environment sets it', async () => {
    mocks.get.mockResolvedValue(state('https://env.example.com', 'env'));
    renderIt();
    const input = await screen.findByLabelText('Media address') as HTMLInputElement;
    expect(input.readOnly).toBe(true);
    expect(input.value).toBe('https://env.example.com');
    expect(screen.getByText('MEDIA_BASE_URL')).toBeDefined();
    expect(screen.queryByRole('button', { name: 'Save media address' })).toBeNull();
  });

  it('asks before sending feed keys and turns the switch off without asking', async () => {
    mocks.get.mockResolvedValue(state('https://media.example.com', 'saved', false));
    mocks.save.mockResolvedValueOnce(state('https://media.example.com', 'saved', true)).mockResolvedValueOnce(state('https://media.example.com', 'saved', false));
    const user = userEvent.setup();
    renderIt();
    const sw = await screen.findByRole('switch', { name: 'Send feed keys to the media address' });
    await user.click(sw);
    expect(screen.getByText(/receives every feed key in the links it serves/)).toBeDefined();
    expect(mocks.save).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Send keys' }));
    await waitFor(() => expect(mocks.save).toHaveBeenCalledWith({ sendFeedKeys: true }));
    await waitFor(() => expect(screen.getByRole('switch', { name: 'Send feed keys to the media address' }).getAttribute('aria-checked')).toBe('true'));
    await user.click(screen.getByRole('switch', { name: 'Send feed keys to the media address' }));
    await waitFor(() => expect(mocks.save).toHaveBeenLastCalledWith({ sendFeedKeys: false }));
  });

  it('asks before keys follow a new origin and saves with keys on or off', async () => {
    mocks.get.mockResolvedValue(state('https://media.example.com', 'saved', true));
    mocks.save.mockResolvedValue(state('https://cdn.example.org', 'saved', true));
    const user = userEvent.setup();
    renderIt();
    const input = await screen.findByLabelText('Media address');
    await user.clear(input);
    await user.type(input, 'https://cdn.example.org');
    await user.click(screen.getByRole('button', { name: 'Save media address' }));
    expect(screen.getByText('Send feed keys to cdn.example.org?')).toBeDefined();
    expect(mocks.save).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Send keys' }));
    await waitFor(() => expect(mocks.save).toHaveBeenCalledWith({ mediaAddress: 'https://cdn.example.org', sendFeedKeys: true }));
    await waitFor(() => expect(screen.queryByText('Send feed keys to cdn.example.org?')).toBeNull());

    await user.clear(input);
    await user.type(input, 'https://other.example.net');
    await user.click(screen.getByRole('button', { name: 'Save media address' }));
    await user.click(screen.getByRole('button', { name: 'Save with keys off' }));
    await waitFor(() => expect(mocks.save).toHaveBeenLastCalledWith({ mediaAddress: 'https://other.example.net', sendFeedKeys: false }));
  });

  it('cancelling the host confirmation saves nothing', async () => {
    mocks.get.mockResolvedValue(state('https://media.example.com', 'saved', true));
    const user = userEvent.setup();
    renderIt();
    const input = await screen.findByLabelText('Media address');
    await user.clear(input);
    await user.type(input, 'https://cdn.example.org');
    await user.click(screen.getByRole('button', { name: 'Save media address' }));
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(mocks.save).not.toHaveBeenCalled();
    expect((input as HTMLInputElement).value).toBe('https://cdn.example.org');
  });

  it.each([
    ['a path-only change', 'https://media.example.com/cdn', { mediaAddress: 'https://media.example.com/cdn' }],
    ['clearing the address', '', { mediaAddress: null }],
  ])('saves without asking for %s', async (_name, typed, payload) => {
    mocks.get.mockResolvedValue(state('https://media.example.com', 'saved', true));
    mocks.save.mockResolvedValue(state(typed || null, 'saved', true));
    const user = userEvent.setup();
    renderIt();
    const input = await screen.findByLabelText('Media address');
    await user.clear(input);
    if (typed) await user.type(input, typed);
    await user.click(screen.getByRole('button', { name: 'Save media address' }));
    await waitFor(() => expect(mocks.save).toHaveBeenCalledWith(payload));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('saves without asking when keys are off, whatever the host', async () => {
    mocks.get.mockResolvedValue(state('https://media.example.com', 'saved', false));
    mocks.save.mockResolvedValue(state('https://cdn.example.org', 'saved', false));
    const user = userEvent.setup();
    renderIt();
    const input = await screen.findByLabelText('Media address');
    await user.clear(input);
    await user.type(input, 'https://cdn.example.org');
    await user.click(screen.getByRole('button', { name: 'Save media address' }));
    await waitFor(() => expect(mocks.save).toHaveBeenCalledWith({ mediaAddress: 'https://cdn.example.org' }));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('names the current host when turning the switch on', async () => {
    mocks.get.mockResolvedValue(state('https://media.example.com', 'saved', false));
    const user = userEvent.setup();
    renderIt();
    await user.click(await screen.findByRole('switch', { name: 'Send feed keys to the media address' }));
    expect(screen.getByText(/Feed keys will be sent to media\.example\.com\./)).toBeDefined();
  });

  it('disables the switch until an address is saved', async () => {
    renderIt();
    const sw = await screen.findByRole('switch', { name: 'Send feed keys to the media address' });
    expect(sw.getAttribute('aria-disabled')).toBe('true');
    expect(screen.getByText(/Save a media address first\./)).toBeDefined();
  });

  it('tests the address and reports each result', async () => {
    mocks.get.mockResolvedValue(state('https://media.example.com', 'saved'));
    const user = userEvent.setup();
    renderIt();
    const button = await screen.findByRole('button', { name: 'Test media address' });
    const cases: Array<[object, string]> = [
      [{ result: 'ok', differs: [] }, 'Both addresses return the same status, type, and length.'],
      [{ result: 'mismatch', differs: ['status', 'length'] }, 'The addresses answer differently: status, length.'],
      [{ result: 'unreachable', unreachable: 'media' }, 'The media address did not answer.'],
      [{ result: 'unreachable', unreachable: 'server' }, 'The feed address did not answer from this server.'],
      [{ result: 'no_file' }, 'No processed episode has a transcript or chapters file to test with.'],
    ];
    for (const [answer, text] of cases) {
      mocks.test.mockResolvedValueOnce(answer);
      await user.click(button);
      await waitFor(() => expect(screen.getByText(text)).toBeDefined());
    }
  });

  it('disables the test without an address', async () => {
    renderIt();
    const button = await screen.findByRole('button', { name: 'Test media address' }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
  });

  it('omits the block when the call fails', async () => {
    mocks.get.mockRejectedValue(new Error('down'));
    const { container } = renderIt();
    await waitFor(() => expect(mocks.get).toHaveBeenCalled());
    expect(container.querySelector('form')).toBeNull();
  });
});
