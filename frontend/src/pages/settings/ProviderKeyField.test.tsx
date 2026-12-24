import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import ProviderKeyField from './ProviderKeyField';

function renderField(mac = false) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  if (mac) qc.setQueryData(['status'], { settings: { baseUrlSource: 'app' } });
  return render(
    <QueryClientProvider client={qc}>
      <ProviderKeyField
        provider="anthropic"
        status={{ configured: false, source: 'none' }}
        cryptoReady={false}
        placeholder="sk-ant-..."
        onSave={vi.fn()}
        onClear={vi.fn()}
        onTest={vi.fn()}
      />
    </QueryClientProvider>,
  );
}

describe('ProviderKeyField', () => {
  it('tells Docker installs to set MINUSPOD_MASTER_PASSPHRASE when crypto is unavailable', () => {
    renderField(false);
    expect(screen.getByText(/MINUSPOD_MASTER_PASSPHRASE/)).toBeDefined();
  });

  it('uses Mac-aware copy when running in the Mac app', () => {
    renderField(true);
    expect(screen.getByText('Setup required: restart MinusPod from the menu bar to finish setting up secret encryption.')).toBeDefined();
    expect(screen.queryByText(/MINUSPOD_MASTER_PASSPHRASE/)).toBeNull();
  });
});
