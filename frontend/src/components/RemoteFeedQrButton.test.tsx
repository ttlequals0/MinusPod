import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import RemoteFeedQrButton from './RemoteFeedQrButton';

const mocks = vi.hoisted(() => ({ copyText: vi.fn(), qr: vi.fn(), addPage: false }));
vi.mock('../hooks/useCulvertSettings', () => ({
  useCulvertSettings: () => ({ data: { status: { addPage: mocks.addPage } } }),
}));
vi.mock('../utils/clipboard', () => ({ copyText: mocks.copyText }));
vi.mock('qrcode.react', () => ({
  QRCodeSVG: (props: { value: string; title: string }) => {
    mocks.qr(props);
    return <svg role="img" aria-label={props.title} data-value={props.value} />;
  },
}));

const REMOTE = 'https://relay.example.com/t/example-podcast/feed.xml?key=abc123';

function renderButton(remoteUrl: string | null | undefined) {
  return render(<RemoteFeedQrButton feed={{ title: 'The Daily Tech Show', remoteFeedUrl: remoteUrl }} />);
}

describe('RemoteFeedQrButton', () => {
  beforeEach(() => {
    mocks.copyText.mockReset().mockResolvedValue(true);
    mocks.qr.mockReset();
    mocks.addPage = false;
  });

  it.each([null, undefined, ''])('renders no control without a remote address (%s)', (remote) => {
    renderButton(remote);
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('opens a platform choice from the QR button', async () => {
    const user = userEvent.setup();
    renderButton(REMOTE);
    await user.click(screen.getByRole('button', { name: 'Show QR code for the remote feed' }));
    const dialog = screen.getByRole('dialog', { name: 'Add to your phone' });
    expect(within(dialog).getByRole('button', { name: 'iPhone or iPad' })).toBeTruthy();
    expect(within(dialog).getByRole('button', { name: 'Android' })).toBeTruthy();
    expect(mocks.qr).not.toHaveBeenCalled();
  });

  it('encodes the plain https address for iPhone or iPad and the nested pcast link for Android', async () => {
    const user = userEvent.setup();
    renderButton(REMOTE);
    await user.click(screen.getByRole('button', { name: 'Show QR code for the remote feed' }));
    await user.click(screen.getByRole('button', { name: 'iPhone or iPad' }));
    expect(screen.getByRole('img').getAttribute('data-value')).toBe(REMOTE);
    expect(screen.getByText(/copy the address from the browser, or tap Copy link/)).toBeTruthy();
    expect(screen.getByText(/Follow a Show by URL/)).toBeTruthy();
    expect(screen.getByText(/contain the feed key/)).toBeTruthy();
    const dialog = screen.getByRole('dialog', { name: 'Add to your phone' });
    const footer = dialog.lastElementChild as HTMLElement;
    expect(within(footer).getByRole('button', { name: 'Switch to Android' })).toBeTruthy();
    expect(within(footer).getByRole('button', { name: 'Copy link' })).toBeTruthy();

    await user.click(screen.getByRole('button', { name: 'Switch to Android' }));
    expect(screen.getByRole('img').getAttribute('data-value')).toBe(`pcast://${REMOTE}`);
    expect(screen.getByText(/Scan with your phone's camera, then open the link/)).toBeTruthy();
    expect(screen.queryByText(/Follow a Show by URL/)).toBeNull();
    expect(screen.getByRole('button', { name: 'Switch to iPhone or iPad' })).toBeTruthy();
  });

  it('keeps the podcast:// link for iPhone or iPad on an http address', async () => {
    const user = userEvent.setup();
    renderButton('http://relay.example.com/f?key=abc123');
    await user.click(screen.getByRole('button', { name: 'Show QR code for the remote feed' }));
    await user.click(screen.getByRole('button', { name: 'iPhone or iPad' }));
    expect(screen.getByRole('img').getAttribute('data-value')).toBe('podcast://relay.example.com/f?key=abc123');
    expect(screen.queryByText(/Follow a Show by URL/)).toBeNull();
  });

  it('copies the remote link as a fallback and confirms it', async () => {
    const user = userEvent.setup();
    renderButton(REMOTE);
    await user.click(screen.getByRole('button', { name: 'Show QR code for the remote feed' }));
    await user.click(screen.getByRole('button', { name: 'Android' }));
    await user.click(screen.getByRole('button', { name: 'Copy link' }));
    expect(mocks.copyText).toHaveBeenCalledWith(REMOTE);
    expect(await screen.findByRole('button', { name: 'Copied' })).toBeTruthy();
  });

  it('shows a failure when the copy is refused', async () => {
    mocks.copyText.mockResolvedValue(false);
    const user = userEvent.setup();
    renderButton(REMOTE);
    await user.click(screen.getByRole('button', { name: 'Show QR code for the remote feed' }));
    await user.click(screen.getByRole('button', { name: 'Android' }));
    await user.click(screen.getByRole('button', { name: 'Copy link' }));
    expect(await screen.findByRole('button', { name: /^Copy failed/ })).toBeTruthy();
  });

  it('closes and starts at the platform choice next time', async () => {
    const user = userEvent.setup();
    renderButton(REMOTE);
    const open = screen.getByRole('button', { name: 'Show QR code for the remote feed' });
    await user.click(open);
    await user.click(screen.getByRole('button', { name: 'Android' }));
    await user.click(screen.getByRole('button', { name: 'Close dialog' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    await user.click(open);
    expect(screen.getByRole('button', { name: 'iPhone or iPad' })).toBeTruthy();
  });

  describe('with the relay add page', () => {
    const ADD = 'https://relay.example.com/add#' + REMOTE;

    it('skips the platform step and shows one code holding the add-page link', async () => {
      mocks.addPage = true;
      const user = userEvent.setup();
      renderButton(REMOTE);
      await user.click(screen.getByRole('button', { name: 'Show QR code for the remote feed' }));
      const dialog = screen.getByRole('dialog', { name: 'Add to your phone' });
      expect(within(dialog).queryByRole('button', { name: 'iPhone or iPad' })).toBeNull();
      expect(within(dialog).queryByRole('button', { name: /^Switch to/ })).toBeNull();
      expect(within(dialog).getByRole('img').getAttribute('data-value')).toBe(ADD);
      expect(within(dialog).getByText("Scan with your phone's camera, then pick your podcast app.")).toBeTruthy();
      expect(within(dialog).getByText(/contain the feed key/)).toBeTruthy();
      const footer = dialog.lastElementChild as HTMLElement;
      expect(within(footer).getByRole('button', { name: 'Copy link' })).toBeTruthy();
    });

    it('still copies the plain remote feed address', async () => {
      mocks.addPage = true;
      const user = userEvent.setup();
      renderButton(REMOTE);
      await user.click(screen.getByRole('button', { name: 'Show QR code for the remote feed' }));
      await user.click(screen.getByRole('button', { name: 'Copy link' }));
      expect(mocks.copyText).toHaveBeenCalledWith(REMOTE);
    });

    it('never uses the add page for an http address', async () => {
      mocks.addPage = true;
      const user = userEvent.setup();
      renderButton('http://relay.example.com/f?key=abc123');
      await user.click(screen.getByRole('button', { name: 'Show QR code for the remote feed' }));
      expect(screen.getByRole('button', { name: 'iPhone or iPad' })).toBeTruthy();
      expect(mocks.qr).not.toHaveBeenCalled();
    });

    it('keeps the platform step when the relay has no add page', async () => {
      const user = userEvent.setup();
      renderButton(REMOTE);
      await user.click(screen.getByRole('button', { name: 'Show QR code for the remote feed' }));
      expect(screen.getByRole('button', { name: 'Android' })).toBeTruthy();
    });
  });
});
