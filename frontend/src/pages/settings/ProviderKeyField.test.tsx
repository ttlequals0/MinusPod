import { describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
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

  describe('auto-test after save', () => {
    function renderSaved(over: { testOnSave?: boolean; source?: 'db' | 'env' | 'none'; onSave?: () => Promise<void>; onTest?: () => Promise<{ ok: boolean; detail?: string; error?: string }>; onClear?: () => Promise<void> } = {}) {
      const onSave = vi.fn(over.onSave ?? (async () => {}));
      const onTest = vi.fn(over.onTest ?? (async () => ({ ok: true, detail: 'Key works' })));
      const onClear = vi.fn(over.onClear ?? (async () => {}));
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      render(
        <QueryClientProvider client={qc}>
          <ProviderKeyField
            provider="anthropic"
            status={{ configured: true, source: over.source ?? 'db' }}
            cryptoReady
            placeholder="sk-ant-..."
            testOnSave={over.testOnSave}
            onSave={onSave}
            onClear={onClear}
            onTest={onTest}
          />
        </QueryClientProvider>,
      );
      return { onSave, onTest, onClear };
    }

    async function typeAndSave(user: ReturnType<typeof userEvent.setup>) {
      await user.type(screen.getByLabelText('API key'), 'sk-example');
      await user.click(screen.getByRole('button', { name: 'Save' }));
    }

    it('tests once after a successful save and shows the result', async () => {
      const user = userEvent.setup();
      const { onTest } = renderSaved();
      await typeAndSave(user);
      expect(await screen.findByText('Key works')).toBeDefined();
      expect(screen.getByText('Key saved.')).toBeDefined();
      expect(onTest).toHaveBeenCalledTimes(1);
      expect(screen.getByText('Key works').className).toContain('text-success');
      expect(screen.getByText('Key works').getAttribute('role')).toBe('status');
    });

    it('shows the failure text while the save still reads as saved', async () => {
      const user = userEvent.setup();
      const msg = 'The API is reachable but rejected the saved key (HTTP 401). Check the key.';
      const { onTest } = renderSaved({ onTest: async () => ({ ok: false, error: msg }) });
      await typeAndSave(user);
      const el = await screen.findByText(msg);
      expect(el.className).toContain('text-destructive');
      expect(screen.getByText('Key saved.')).toBeDefined();
      expect(screen.queryByRole('alert')).toBeNull();
      expect(onTest).toHaveBeenCalledTimes(1);
    });

    it('reports the save as successful when the test request rejects', async () => {
      const user = userEvent.setup();
      renderSaved({ onTest: async () => { throw new Error('network down'); } });
      await typeAndSave(user);
      await waitFor(() => expect(screen.getByText('network down')).toBeDefined());
      expect(screen.getByText('Key saved.')).toBeDefined();
      expect(screen.queryByRole('alert')).toBeNull();
    });

    it('does not test when the save fails', async () => {
      const user = userEvent.setup();
      const { onTest } = renderSaved({ onSave: async () => { throw new Error('boom'); } });
      await typeAndSave(user);
      expect(await screen.findByRole('alert')).toBeDefined();
      expect(onTest).not.toHaveBeenCalled();
    });

    it('does not test when the key is cleared', async () => {
      const user = userEvent.setup();
      const { onTest, onClear } = renderSaved();
      await user.click(screen.getByRole('button', { name: 'Clear' }));
      await user.click(await screen.findByRole('button', { name: 'Remove key' }));
      await waitFor(() => expect(onClear).toHaveBeenCalledTimes(1));
      expect(onTest).not.toHaveBeenCalled();
    });

    it('skips the test after save when testOnSave is false', async () => {
      const user = userEvent.setup();
      const { onSave, onTest } = renderSaved({ testOnSave: false });
      await typeAndSave(user);
      expect(await screen.findByText('Key saved.')).toBeDefined();
      expect(onSave).toHaveBeenCalledTimes(1);
      expect(onTest).not.toHaveBeenCalled();
      expect((screen.getByRole('button', { name: 'Test' }) as HTMLButtonElement).disabled).toBe(false);
      expect((screen.getByLabelText('API key') as HTMLInputElement).disabled).toBe(false);
    });

    it('shows the saved notice and test result on a first save while status is still unset', async () => {
      const user = userEvent.setup();
      renderSaved({ source: 'none' });
      await typeAndSave(user);
      expect(await screen.findByText('Key works')).toBeDefined();
      expect(screen.getByText('Key saved.')).toBeDefined();
    });

    it('manual Test still runs one test', async () => {
      const user = userEvent.setup();
      const { onTest } = renderSaved();
      await user.click(screen.getByRole('button', { name: 'Test' }));
      expect(await screen.findByText('Key works')).toBeDefined();
      expect(onTest).toHaveBeenCalledTimes(1);
    });
  });
});
