import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import CopyButton from './CopyButton';
import { copyText } from '../utils/clipboard';

vi.mock('../utils/clipboard', () => ({ copyText: vi.fn().mockResolvedValue(true) }));

describe('CopyButton', () => {
  it('is a plain button, so clicking it inside a form does not submit the form', () => {
    const onSubmit = vi.fn((e: React.FormEvent) => e.preventDefault());
    render(<form onSubmit={onSubmit}><CopyButton text="abc" label="Copy key" /></form>);
    const button = screen.getByRole('button', { name: 'Copy key' });
    expect(button.getAttribute('type')).toBe('button');
    fireEvent.click(button);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('stays a plain button without a remote address', () => {
    render(<CopyButton text="local" remoteText={null} label="Copy URL" />);
    expect(screen.getByRole('button', { name: 'Copy URL' }).getAttribute('aria-haspopup')).toBeNull();
  });

  it('offers a local and a remote copy when the feed has a remote address', async () => {
    const user = userEvent.setup();
    render(<CopyButton text="https://local.example.com/feed" remoteText="https://relay.example.com/r/token/hash" label="Copy URL" />);
    await user.click(screen.getByRole('button', { name: /Copy URL/ }));
    expect(screen.getAllByRole('menuitem').map((i) => i.textContent)).toEqual([
      'Copy local feedFor apps on your network',
      'Copy remote feedWorks anywhere through Culvert',
    ]);
    await user.click(screen.getByRole('menuitem', { name: /Copy remote feed/ }));
    await waitFor(() => expect(copyText).toHaveBeenCalledWith('https://relay.example.com/r/token/hash'));
    expect((await screen.findAllByText('Copied')).length).toBeGreaterThan(0);
  });

  it('copies the local address from the menu', async () => {
    const user = userEvent.setup();
    render(<CopyButton text="https://local.example.com/feed" remoteText="https://relay.example.com/r/token/hash" />);
    await user.click(screen.getByRole('button', { name: /Copy URL/ }));
    await user.click(screen.getByRole('menuitem', { name: /Copy local feed/ }));
    await waitFor(() => expect(copyText).toHaveBeenCalledWith('https://local.example.com/feed'));
  });

  it('renders the primary variant with the brand fill, no icon, and still reports copied and failed', async () => {
    const user = userEvent.setup();
    render(<CopyButton text="abc" label="Copy link" variant="primary" hideIcon />);
    const button = screen.getByRole('button', { name: 'Copy link' });
    expect(button.className).toContain('bg-primary');
    expect(button.className).not.toContain('bg-secondary');
    expect(button.querySelector('svg')).toBeNull();
    await user.click(button);
    expect((await screen.findAllByText('Copied')).length).toBeGreaterThan(0);
    expect(button.querySelector('svg')).toBeNull();
    vi.mocked(copyText).mockResolvedValueOnce(false);
    await user.click(button);
    expect((await screen.findAllByText('Copy failed. Try again.')).length).toBeGreaterThan(0);
  });

  it('keeps the icon on the primary variant unless it is hidden', () => {
    render(<CopyButton text="abc" label="Copy link" variant="primary" />);
    expect(screen.getByRole('button', { name: 'Copy link' }).querySelector('svg')).not.toBeNull();
  });
});
