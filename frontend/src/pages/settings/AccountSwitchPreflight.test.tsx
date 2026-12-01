import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import AccountSwitchPreflight from './AccountSwitchPreflight';

const mockGetAffectedRuns = vi.fn();
vi.mock('../../api/providers', () => ({
  getAffectedRuns: (...args: unknown[]) => mockGetAffectedRuns(...args),
}));

const PENDING = { openaiBaseUrl: 'https://new.example/v1' };

function renderPreflight({ changed = true, action = 'requeue' as 'requeue' | 'cancel', onActionChange = vi.fn() } = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={qc}>
      <AccountSwitchPreflight
        slot="primary"
        changed={changed}
        pending={PENDING}
        action={action}
        onActionChange={onActionChange}
      />
    </QueryClientProvider>,
  );
  return { ...view, onActionChange };
}

const run = (n: number, extra = {}) => ({
  runId: `r${n}`, slug: 'example-podcast', episodeId: `a1b2c3d4e5f${n}`, title: `Episode ${n}`,
  podcastTitle: 'The Daily Tech Show', state: 'running', slot: 'primary', provider: 'ollama', phases: ['detection'], ...extra,
});

describe('AccountSwitchPreflight', () => {
  beforeEach(() => vi.clearAllMocks());

  it('asks for nothing until the endpoint actually changes', () => {
    renderPreflight({ changed: false });
    expect(mockGetAffectedRuns).not.toHaveBeenCalled();
  });

  it('sends the pending values so the list matches what the save acts on', async () => {
    mockGetAffectedRuns.mockResolvedValue({ count: 0, runs: [] });
    renderPreflight();
    await waitFor(() => expect(mockGetAffectedRuns).toHaveBeenCalledWith('primary', PENDING));
  });

  it('lists podcast, episode, state and provider for each run and defaults to requeue', async () => {
    mockGetAffectedRuns.mockResolvedValue({ count: 2, runs: [run(1), run(2, { state: 'cancel_requested', provider: 'openai-compatible' })] });
    renderPreflight();

    expect(await screen.findByText(/2 jobs are still bound/)).toBeTruthy();
    expect(screen.getByText('The Daily Tech Show: Episode 1')).toBeTruthy();
    expect(screen.getByText(/running, Ollama/)).toBeTruthy();
    expect(screen.getByText(/cancelling, OpenAI Compatible/)).toBeTruthy();
    expect(screen.getByRole('radio', { name: 'Requeue jobs' }).getAttribute('aria-checked')).toBe('true');
  });

  it('says so and blocks nothing when the preflight is unavailable', async () => {
    mockGetAffectedRuns.mockRejectedValue(new Error('404 Not Found'));
    renderPreflight();

    expect(await screen.findByText(/Could not list the jobs on the current account/)).toBeTruthy();
    expect(screen.queryByRole('radiogroup')).toBeNull();
  });

  it('shows no dialog when no run is bound to the account', async () => {
    mockGetAffectedRuns.mockResolvedValue({ count: 0, runs: [] });
    const { container } = renderPreflight();

    await waitFor(() => expect(mockGetAffectedRuns).toHaveBeenCalled());
    await waitFor(() => expect(screen.queryByText(/Checking for work/)).toBeNull());
    expect(container.textContent).toBe('');
  });

  it('drops a leftover Cancel choice when no dialog is shown', async () => {
    mockGetAffectedRuns.mockResolvedValue({ count: 0, runs: [] });
    const { onActionChange } = renderPreflight({ action: 'cancel' });
    await waitFor(() => expect(onActionChange).toHaveBeenCalledWith('requeue'));
  });

  it('keeps a Cancel choice while its dialog is shown', async () => {
    mockGetAffectedRuns.mockResolvedValue({ count: 1, runs: [run(1)] });
    const { onActionChange } = renderPreflight({ action: 'cancel' });
    await screen.findByText(/1 job is still bound/);
    expect(onActionChange).not.toHaveBeenCalled();
  });
});
