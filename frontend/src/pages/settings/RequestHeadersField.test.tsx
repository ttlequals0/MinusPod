import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import RequestHeadersField, { type RequestHeadersChange } from './RequestHeadersField';
import ProviderKeyField from './ProviderKeyField';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ApiError } from '../../api/client';

function Harness({ initial = [], onChange }: { initial?: string[]; onChange: RequestHeadersChange }) {
  const [names, setNames] = useState(initial);
  const apply: RequestHeadersChange = async (headers) => {
    await onChange(headers);
    setNames((prev) => {
      let next = [...prev];
      for (const [name, value] of Object.entries(headers)) {
        next = next.filter((n) => n !== name);
        if (value !== null) next.push(name);
      }
      return next.sort();
    });
  };
  return <RequestHeadersField names={names} onChange={apply} />;
}

const open = (user: ReturnType<typeof userEvent.setup>) =>
  user.click(screen.getByRole('button', { name: /^Custom request headers/ }));

describe('RequestHeadersField', () => {
  it('is collapsed by default and shows the count', async () => {
    render(<Harness initial={['CF-Access-Client-Id', 'CF-Access-Client-Secret']} onChange={vi.fn()} />);
    const toggle = screen.getByRole('button', { name: 'Custom request headers (2)' });
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    await userEvent.setup().click(toggle);
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    expect(toggle.getAttribute('aria-controls')).toBe(document.getElementById(toggle.getAttribute('aria-controls')!)?.id);
  });

  it('omits the count when nothing is stored', () => {
    render(<Harness onChange={vi.fn()} />);
    expect(screen.getByRole('button', { name: 'Custom request headers' })).toBeDefined();
  });

  it('lists names only and removes one with a null value', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn().mockResolvedValue(undefined);
    render(<Harness initial={['CF-Access-Client-Id', 'CF-Access-Client-Secret']} onChange={onChange} />);
    await open(user);
    expect(screen.getByText('CF-Access-Client-Secret')).toBeDefined();
    expect(screen.getAllByText('Stored')).toHaveLength(2);
    await user.click(screen.getByRole('button', { name: 'Remove header CF-Access-Client-Id' }));
    expect(onChange).toHaveBeenCalledWith({ 'CF-Access-Client-Id': null });
    await waitFor(() => expect(screen.queryByText('CF-Access-Client-Id')).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Remove header CF-Access-Client-Secret' })));
  });

  it('adds a header, clears the inputs, never renders the value, and refocuses the name', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn().mockResolvedValue(undefined);
    render(<Harness onChange={onChange} />);
    await open(user);
    await user.type(screen.getByLabelText('Header name'), 'CF-Access-Client-Id');
    await user.type(screen.getByLabelText('Value'), 'placeholder-secret-value');
    await user.click(screen.getByRole('button', { name: 'Add' }));
    expect(onChange).toHaveBeenCalledWith({ 'CF-Access-Client-Id': 'placeholder-secret-value' });
    await waitFor(() => expect(screen.getByText('CF-Access-Client-Id')).toBeDefined());
    expect((screen.getByLabelText('Value') as HTMLInputElement).value).toBe('');
    expect(document.body.innerHTML).not.toContain('placeholder-secret-value');
    await waitFor(() => expect(document.activeElement).toBe(screen.getByLabelText('Header name')));
    expect(screen.getByRole('button', { name: 'Custom request headers (1)' })).toBeDefined();
  });

  it('checks for an empty name or value before calling the API', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    await open(user);
    await user.click(screen.getByRole('button', { name: 'Add' }));
    expect(screen.getByRole('alert').textContent).toBe('Enter a header name.');
    await user.type(screen.getByLabelText('Header name'), 'X-Test');
    await user.click(screen.getByRole('button', { name: 'Add' }));
    expect(screen.getByRole('alert').textContent).toBe('Enter a value.');
    expect(onChange).not.toHaveBeenCalled();
  });

  it('shows the API message inline and keeps the typed value', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn().mockRejectedValue(new ApiError('Header name Host controls request framing and cannot be set.', 400));
    render(<Harness onChange={onChange} />);
    await open(user);
    await user.type(screen.getByLabelText('Header name'), 'Host');
    await user.type(screen.getByLabelText('Value'), 'x');
    await user.click(screen.getByRole('button', { name: 'Add' }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toBe('Header name Host controls request framing and cannot be set.');
    expect((screen.getByLabelText('Header name') as HTMLInputElement).value).toBe('Host');
  });

  it('replaces the add row with a limit note at 10 headers', async () => {
    const user = userEvent.setup();
    const names = Array.from({ length: 10 }, (_, i) => `X-Header-${i}`);
    render(<Harness initial={names} onChange={vi.fn()} />);
    await open(user);
    expect(screen.getByText(/the maximum/)).toBeDefined();
    expect(screen.queryByLabelText('Header name')).toBeNull();
    expect(screen.getAllByRole('button', { name: /^Remove header/ })).toHaveLength(10);
  });
});

function withQuery(ui: React.ReactElement) {
  return <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{ui}</QueryClientProvider>;
}

describe('ProviderKeyField header editor', () => {
  const base = {
    provider: 'anthropic' as const, status: { configured: true, source: 'db' as const }, placeholder: 'sk-ant-...',
    onSave: vi.fn(), onClear: vi.fn(), onTest: vi.fn(),
  };

  it('mounts under the key field when a handler is given and crypto is ready', () => {
    render(withQuery(<ProviderKeyField {...base} cryptoReady headerNames={['X-A']} onHeadersChange={vi.fn()} />));
    expect(screen.getByRole('button', { name: 'Custom request headers (1)' })).toBeDefined();
  });

  it('is absent without crypto or without a handler', () => {
    const { unmount } = render(withQuery(<ProviderKeyField {...base} cryptoReady={false} onHeadersChange={vi.fn()} />));
    expect(screen.queryByRole('button', { name: /^Custom request headers/ })).toBeNull();
    unmount();
    render(withQuery(<ProviderKeyField {...base} cryptoReady />));
    expect(screen.queryByRole('button', { name: /^Custom request headers/ })).toBeNull();
  });
});
