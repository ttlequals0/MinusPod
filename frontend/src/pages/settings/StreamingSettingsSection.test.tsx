import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import StreamingSettingsSection from './StreamingSettingsSection';
import type { ProcessingHistoryEntry } from '../../api/types';

const mockHistory = vi.fn();
vi.mock('../../api/history', () => ({
  getProcessingHistory: (...a: unknown[]) => mockHistory(...a),
}));

function row(overrides: Partial<ProcessingHistoryEntry>): ProcessingHistoryEntry {
  return {
    id: 1, podcastId: 1, podcastSlug: 'example-podcast', podcastTitle: 'Example', episodeId: 'a1b2c3d4e5f6',
    episodeTitle: 'Episode', processedAt: '2026-07-24T00:00:00Z', processingDurationSeconds: 10,
    status: 'completed', adsDetected: 0, reprocessNumber: 1, mode: 'stream', streamSpeed: 0.5,
    streamOutcome: 'completed', ...overrides,
  } as ProcessingHistoryEntry;
}

function renderCard(props: Partial<Parameters<typeof StreamingSettingsSection>[0]> = {}) {
  const handlers = {
    onStreamJitEnabledChange: vi.fn(), onStreamFirstChunkSecondsChange: vi.fn(), onStreamBitrateChange: vi.fn(),
    onStreamChunkSecondsChange: vi.fn(), onStreamSlotsChange: vi.fn(), onStreamHoldsPerWorkerChange: vi.fn(),
    onEpisodeStreamPlayerEnabledChange: vi.fn(), onStreamFollowupEnabledChange: vi.fn(),
  };
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <StreamingSettingsSection
        streamJitEnabled
        streamFollowupEnabled
        streamFirstChunkSeconds={0}
        streamBitrate="auto"
        streamChunkSeconds={60}
        streamSlots={1}
        streamHoldsPerWorker={4}
        episodeStreamPlayerEnabled={false}
        {...handlers}
        {...props}
      />
    </QueryClientProvider>,
  );
  return handlers;
}

describe('StreamingSettingsSection', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockHistory.mockResolvedValue({ history: [] });
  });

  it('reports a new slot count and keeps it editable with the switch off', async () => {
    const handlers = renderCard({ streamJitEnabled: false });
    const slots = screen.getByLabelText('Concurrent streams');
    expect((slots as HTMLInputElement).disabled).toBe(false);
    fireEvent.change(slots, { target: { value: '3' } });
    expect(handlers.onStreamSlotsChange).toHaveBeenCalledWith(3);
    expect(screen.getByText('0 turns streaming off.')).toBeDefined();
  });

  it('reports a new listener cap with its approved help text', () => {
    const handlers = renderCard();
    const holds = screen.getByLabelText('Listeners per worker') as HTMLInputElement;
    expect(holds.value).toBe('4');
    expect([holds.min, holds.max]).toEqual(['1', '64']);
    fireEvent.change(holds, { target: { value: '12' } });
    expect(handlers.onStreamHoldsPerWorkerChange).toHaveBeenCalledWith(12);
    expect(screen.getByText('1 to 64. Default 4. Each listener holds one worker thread.')).toBeDefined();
  });

  it('offers Match output setting and shows it selected for auto', async () => {
    const handlers = renderCard({ streamBitrate: 'auto' });
    const select = screen.getByLabelText('Stream bitrate') as HTMLSelectElement;
    expect(select.value).toBe('auto');
    expect(screen.getByRole('option', { name: 'Match output setting' })).toBeDefined();
    await userEvent.setup().selectOptions(select, '96k');
    expect(handlers.onStreamBitrateChange).toHaveBeenCalledWith('96k');
  });

  it('explains background downloads under the main switch', () => {
    renderCard();
    expect(screen.getByText(/Apps that auto-download keep the streamed preview\./)).toBeDefined();
  });

  it('reports the follow-up switch with its help text, even with streaming off', async () => {
    const handlers = renderCard({ streamJitEnabled: false });
    const toggle = screen.getByRole('switch', { name: 'Full process after a stream' });
    expect(toggle.getAttribute('aria-checked')).toBe('true');
    await userEvent.setup().click(toggle);
    expect(handlers.onStreamFollowupEnabledChange).toHaveBeenCalledWith(false);
    expect(screen.getByText('Off keeps the streamed audio and skips the full run. A failed stream still gets one.')).toBeDefined();
  });

  it('warns about slow streams but ignores failed runs', async () => {
    mockHistory.mockResolvedValue({ history: [
      row({ id: 1, streamSpeed: 0.2, streamOutcome: 'failed' }),
      row({ id: 2, streamSpeed: 0.5, streamOutcome: 'abandoned' }),
    ] });
    renderCard();
    expect(await screen.findByText(/Recent streams ran at 0\.50x playback speed/)).toBeDefined();
  });

  it('shows no warning when only failed runs are slow', async () => {
    mockHistory.mockResolvedValue({ history: [row({ streamSpeed: 0.2, streamOutcome: 'failed' })] });
    renderCard();
    await vi.waitFor(() => expect(mockHistory).toHaveBeenCalled());
    expect(screen.queryByText(/Recent streams ran at/)).toBeNull();
  });

  it('does not fetch history while streaming is off', () => {
    renderCard({ streamJitEnabled: false });
    expect(mockHistory).not.toHaveBeenCalled();
  });
});
