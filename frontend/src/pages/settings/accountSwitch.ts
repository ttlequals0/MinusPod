import type { AffectedRuns, PendingAccountChange } from '../../api/providers';
import type { AffectedRunsAction, ProviderSlot } from '../../api/types';

export const affectedRunsKey = (slot: ProviderSlot, pending: PendingAccountChange) =>
  ['affected-runs', slot, pending] as const;

export interface SlotChoice {
  slot: ProviderSlot;
  /** The slot's dialog can be on screen: its endpoint changed and it is rendered. */
  changed: boolean;
  /** The preflight answer for this exact pending change, if it has arrived. */
  runs: AffectedRuns | undefined;
  action: AffectedRunsAction;
}

export const ACCOUNT_PREFLIGHT_DEBOUNCE_MS = 400;

// Cancel goes only to the runs a dialog listed where the operator chose it, so no run is cancelled unseen.
// Every other stranded run is requeued, the server default.
export function cancelRunIds(choices: SlotChoice[]): string[] {
  const ids = choices
    .filter((c) => c.changed && c.action === 'cancel')
    .flatMap((c) => (c.runs?.runs ?? []).map((run) => run.runId));
  return [...new Set(ids)];
}

const jobs = (n: number) => `${n} ${n === 1 ? 'job' : 'jobs'}`;

// What a save did to the runs its endpoint change stranded, from the response.
export function accountChangeNote(affected: AffectedRuns | undefined): string | null {
  if (!affected || affected.count === 0) return null;
  const cancelled = affected.runs.filter((run) => run.action === 'cancel').length;
  const requeued = affected.count - cancelled;
  const parts = [];
  if (cancelled > 0) parts.push(`${jobs(cancelled)} cancelled`);
  if (requeued > 0) parts.push(`${jobs(requeued)} requeued`);
  return `${parts.join(', ')}.`;
}
