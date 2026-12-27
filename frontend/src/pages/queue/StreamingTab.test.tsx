import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import StreamingTab from './StreamingTab';
import { STREAM_STATES } from '../../api/streaming';
import type { StreamRun } from '../../api/streaming';

const mockStreams = vi.fn();
vi.mock('../../api/streaming', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../api/streaming')>(),
  getStreamingStreams: (...a: unknown[]) => mockStreams(...a),
}));

const LABELS: Record<string, string> = {
  fetching: 'Starting',
  streaming: 'Streaming',
  waiting: 'Waiting for listener',
  paused: 'Stopped, queued',
  done: 'Finished, queued',
  error: 'Failed',
  cancelled: 'Cancelled',
  unknown: 'Unknown',
};

function run(state: string, overrides: Partial<StreamRun> = {}): StreamRun {
  return {
    episodeId: `ep-${state}`, slug: 'example-podcast', title: `Episode ${state}`, feed: 'Example',
    state, duration: 120, outputSeconds: 30, adsRemoved: 1, adsSeconds: 20, error: null, ...overrides,
  };
}

function renderTab() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <StreamingTab />
      </QueryClientProvider>
    </MemoryRouter>,
  );
}

describe('StreamingTab', () => {
  beforeEach(() => vi.clearAllMocks());

  it('labels every state the API can return', async () => {
    mockStreams.mockResolvedValue({ streams: STREAM_STATES.map((s) => run(s)) });
    renderTab();
    for (const state of STREAM_STATES) {
      expect((await screen.findAllByText(LABELS[state])).length).toBeGreaterThan(0);
    }
  });

  it('labels an unexpected state as unknown', async () => {
    mockStreams.mockResolvedValue({ streams: [run('something-new')] });
    renderTab();
    expect((await screen.findAllByText('Unknown')).length).toBeGreaterThan(0);
  });

  it('prints no null or NaN for missing numbers', async () => {
    mockStreams.mockResolvedValue({ streams: [run('fetching', {
      duration: null, outputSeconds: null, adsRemoved: null, adsSeconds: null,
    })] });
    const { container } = renderTab();
    await screen.findAllByText('Starting');
    expect(container.textContent).not.toMatch(/null|NaN|undefined/);
  });

  it('prints progress and ads when only some numbers are known', async () => {
    mockStreams.mockResolvedValue({ streams: [run('streaming', { duration: null, adsSeconds: null })] });
    const { container } = renderTab();
    await screen.findAllByText('Streaming');
    expect(container.textContent).not.toMatch(/null|NaN|undefined/);
  });

  it('formats progress and ads with the app duration format', async () => {
    mockStreams.mockResolvedValue({ streams: [run('streaming', {
      duration: 3000, outputSeconds: 600, adsRemoved: 3, adsSeconds: 142,
    })] });
    renderTab();
    expect(await screen.findByText('10:00 of 50:00, 3 ads removed (2m 22s)')).toBeDefined();
  });

  it('shows an empty state for an empty list', async () => {
    mockStreams.mockResolvedValue({ streams: [] });
    renderTab();
    expect(await screen.findByText('No streams yet.')).toBeDefined();
  });

  it('shows the failure reason of a failed run', async () => {
    mockStreams.mockResolvedValue({ streams: [run('error', { error: 'download failed' })] });
    renderTab();
    expect((await screen.findAllByText('download failed')).length).toBeGreaterThan(0);
  });

  it('shows the ended timestamp when provided', async () => {
    mockStreams.mockResolvedValue({ streams: [run('done', { endedAt: '2026-12-26T17:58:00Z' })] });
    renderTab();
    expect((await screen.findAllByText(/2026/)).length).toBeGreaterThan(0);
  });

  it('drops the queued suffix when followupQueued is false', async () => {
    mockStreams.mockResolvedValue({
      streams: [
        run('done', { episodeId: 'ep-1', followupQueued: false }),
        run('paused', { episodeId: 'ep-2', followupQueued: false }),
      ],
    });
    renderTab();
    expect((await screen.findAllByText('Finished')).length).toBeGreaterThan(0);
    expect((await screen.findAllByText('Stopped')).length).toBeGreaterThan(0);
    expect(screen.queryByText('Finished, queued')).toBeNull();
    expect(screen.queryByText('Stopped, queued')).toBeNull();
  });
});
