/** AdSieveConsentDialog: asked once, never for a non-null answer, closing counts as Neither. */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import AdSieveConsentDialog from './AdSieveConsentDialog';

const mockGet = vi.fn();
const mockUpdate = vi.fn();

vi.mock('../api/community', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/community')>()),
  getCommunitySyncSettings: (...args: unknown[]) => mockGet(...args),
  updateCommunitySyncSettings: (...args: unknown[]) => mockUpdate(...args),
}));

function renderDialog(enabled = true, { macApp = false } = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  if (macApp) client.setQueryData(['status'], { settings: { baseUrlSource: 'app' } });
  return render(<QueryClientProvider client={client}><AdSieveConsentDialog enabled={enabled} /></QueryClientProvider>);
}

const settings = (overrides = {}) => ({ consent: null, consentPromptMoved: false, cryptoReady: true, ...overrides });

beforeEach(() => {
  vi.clearAllMocks();
  mockGet.mockResolvedValue(settings());
  mockUpdate.mockResolvedValue(settings({ consent: 'receive' }));
});

describe('AdSieveConsentDialog', () => {
  it.each([['receive'], ['contribute'], ['neither'], [undefined]])('is not shown when consent is %s', async (consent) => {
    mockGet.mockResolvedValue(settings({ consent }));
    renderDialog();
    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('does not even ask the server before auth', () => {
    renderDialog(false);
    expect(mockGet).not.toHaveBeenCalled();
  });

  it('preselects nothing and keeps the button disabled until a choice', async () => {
    renderDialog();
    expect(await screen.findByRole('dialog', { name: 'Use AdSieve patterns?' })).toBeDefined();
    expect(screen.getByText('Beta')).toBeDefined();
    const docs = screen.getByRole('link', { name: 'How AdSieve works' });
    expect(docs.getAttribute('target')).toBe('_blank');
    for (const radio of screen.getAllByRole('radio')) expect((radio as HTMLInputElement).checked).toBe(false);
    expect((screen.getByRole('button', { name: 'Save choice' }) as HTMLButtonElement).disabled).toBe(true);
    expect(mockUpdate).not.toHaveBeenCalled();
  });

  it('sends the chosen value', async () => {
    const user = userEvent.setup();
    renderDialog();
    await user.click(await screen.findByRole('radio', { name: /Receive and contribute/ }));
    await user.click(screen.getByRole('button', { name: 'Save choice' }));
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ consent: 'contribute' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('counts Escape as Neither', async () => {
    const user = userEvent.setup();
    renderDialog();
    await screen.findByRole('dialog');
    await user.keyboard('{Escape}');
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ consent: 'neither' }));
  });

  it('counts the close button as Neither', async () => {
    const user = userEvent.setup();
    renderDialog();
    await user.click(await screen.findByRole('button', { name: 'Close dialog' }));
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith({ consent: 'neither' }));
  });

  it('ignores a click on the backdrop', async () => {
    const user = userEvent.setup();
    renderDialog();
    const backdrop = (await screen.findByRole('dialog')).parentElement as HTMLElement;
    await user.click(backdrop);
    expect(screen.getByRole('dialog')).toBeDefined();
    expect(mockUpdate).not.toHaveBeenCalled();
  });

  it('uses the moved wording for a returning user', async () => {
    mockGet.mockResolvedValue(settings({ consentPromptMoved: true }));
    renderDialog();
    expect(await screen.findByRole('dialog', { name: 'AdSieve has a new server' })).toBeDefined();
    expect(screen.getByText(/Patterns you already have keep working/)).toBeDefined();
  });

  it('disables contribute without secret encryption', async () => {
    mockGet.mockResolvedValue(settings({ cryptoReady: false }));
    renderDialog();
    expect(((await screen.findByRole('radio', { name: /Receive and contribute/ })) as HTMLInputElement).disabled).toBe(true);
    expect(screen.getByText(/Set the master passphrase and restart to turn this on\./)).toBeDefined();
  });

  it('uses Mac menu bar wording when secret encryption is unavailable in the Mac app', async () => {
    mockGet.mockResolvedValue(settings({ cryptoReady: false }));
    renderDialog(true, { macApp: true });
    expect(await screen.findByText('Needs secret encryption. Restart MinusPod from the menu bar to finish setting it up.')).toBeDefined();
  });

  it('keeps the dialog open and shows the error when saving fails', async () => {
    mockUpdate.mockRejectedValue(new Error('Server said no'));
    const user = userEvent.setup();
    renderDialog();
    await user.click(await screen.findByRole('radio', { name: /Receive patterns/ }));
    await user.click(screen.getByRole('button', { name: 'Save choice' }));
    expect(await screen.findByText('Server said no')).toBeDefined();
    expect(screen.getByRole('dialog')).toBeDefined();
  });
});
