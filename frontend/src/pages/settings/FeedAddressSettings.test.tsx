import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import FeedAddressSettings from './FeedAddressSettings';
import { ApiError } from '../../api/client';

const mocks = vi.hoisted(() => ({ getSystemStatus: vi.fn(), saveBaseUrl: vi.fn() }));
vi.mock('../../api/settings', () => ({ getSystemStatus: mocks.getSystemStatus }));
vi.mock('../../api/setup', async (orig) => ({ ...(await orig<typeof import('../../api/setup')>()), saveBaseUrl: mocks.saveBaseUrl }));

const status = (baseUrl: string, baseUrlSource: string) => ({ settings: { baseUrl, baseUrlSource } });
const renderIt = () => render(<QueryClientProvider client={new QueryClient()}><FeedAddressSettings /></QueryClientProvider>);

beforeEach(() => {
  vi.clearAllMocks();
  mocks.saveBaseUrl.mockResolvedValue({ baseUrl: { value: 'https://pods.example.com', source: 'saved' } });
});

describe('FeedAddressSettings', () => {
  it('saves an edited address', async () => {
    mocks.getSystemStatus.mockResolvedValue(status('http://localhost:8000', 'default'));
    const user = userEvent.setup();
    renderIt();
    const input = await screen.findByLabelText('Feed address');
    const save = screen.getByRole('button', { name: 'Save feed address' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    await user.clear(input);
    await user.type(input, 'https://pods.example.com');
    await user.click(save);
    await waitFor(() => expect(mocks.saveBaseUrl).toHaveBeenCalledWith('https://pods.example.com'));
  });

  it('shows the server message when the address is rejected', async () => {
    mocks.getSystemStatus.mockResolvedValue(status('http://localhost:8000', 'default'));
    mocks.saveBaseUrl.mockRejectedValue(new ApiError('Feed address is not valid', 400));
    const user = userEvent.setup();
    renderIt();
    await user.type(await screen.findByLabelText('Feed address'), 'x');
    await user.click(screen.getByRole('button', { name: 'Save feed address' }));
    expect((await screen.findByRole('alert')).textContent).toBe('Feed address is not valid');
  });

  it.each([['an empty object', {}], ['an array', []], ['no baseUrl', { settings: {} }], ['a failed call', null]])(
    'omits the row for %s', async (_name, body) => {
      if (body === null) mocks.getSystemStatus.mockRejectedValue(new Error('down'));
      else mocks.getSystemStatus.mockResolvedValue(body);
      const { container } = renderIt();
      await waitFor(() => expect(mocks.getSystemStatus).toHaveBeenCalled());
      expect(container.querySelector('form')).toBeNull();
    });

  it('stays editable with a help line when the MinusPod app supplies the address', async () => {
    mocks.getSystemStatus.mockResolvedValue(status('http://mac.local:8000', 'app'));
    renderIt();
    const input = (await screen.findByLabelText('Feed address')) as HTMLInputElement;
    expect(input.readOnly).toBe(false);
    expect(screen.getByText('Set by the MinusPod app. Change it only if podcast apps reach MinusPod at a different address.')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Save feed address' })).toBeTruthy();
  });

  it('is read-only with a note when the environment sets it', async () => {
    mocks.getSystemStatus.mockResolvedValue(status('https://env.example.com', 'env'));
    renderIt();
    const input = (await screen.findByLabelText('Feed address')) as HTMLInputElement;
    expect(input.readOnly).toBe(true);
    expect(screen.getByText('BASE_URL').tagName).toBe('CODE');
    expect(screen.queryByRole('button', { name: 'Save feed address' })).toBeNull();
  });
});
