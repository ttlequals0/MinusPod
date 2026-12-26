import type { ProcessingHistoryEntry } from '../api/types';

const OUTCOME_LABELS: Record<string, string> = {
  completed: 'completed',
  abandoned: 'stopped early',
  waiting: 'waiting',
  failed: 'failed',
};

// "Stream: completed, 1.4x" for a stream history row; null for every other mode.
export function streamRunNote(entry: Pick<ProcessingHistoryEntry, 'mode' | 'streamOutcome' | 'streamSpeed'>): string | null {
  if (entry.mode !== 'stream') return null;
  const parts = [
    entry.streamOutcome ? OUTCOME_LABELS[entry.streamOutcome] ?? entry.streamOutcome : null,
    entry.streamSpeed != null ? `${entry.streamSpeed.toFixed(1)}x` : null,
  ].filter((p): p is string => !!p);
  return parts.length ? `Stream: ${parts.join(', ')}` : 'Stream';
}
