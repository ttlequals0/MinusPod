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

// Cancel goes only to slots whose dialog listed runs and where the operator chose it, so no run is cancelled
// unseen. Everything else is requeued, the server default.
export function cancelSlots(choices: SlotChoice[]): ProviderSlot[] {
  return choices
    .filter((c) => c.changed && (c.runs?.count ?? 0) > 0 && c.action === 'cancel')
    .map((c) => c.slot);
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
