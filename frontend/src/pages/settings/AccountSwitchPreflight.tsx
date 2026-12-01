import { useEffect } from 'react';
import { useQuery } from '@tanstack/react-query';
import { getAffectedRuns, type PendingAccountChange } from '../../api/providers';
import { LLM_PROVIDER_LABELS, SLOT_LABELS, type AffectedRunsAction, type LlmProvider, type ProviderSlot } from '../../api/types';
import SegmentedToggle from '../../components/SegmentedToggle';
import { affectedRunsKey } from './accountSwitch';

const ACTION_OPTIONS = [
  { value: 'requeue' as const, label: 'Requeue jobs' },
  { value: 'cancel' as const, label: 'Cancel jobs' },
];

interface AccountSwitchPreflightProps {
  slot: ProviderSlot;
  /** The form's endpoint differs from what is saved. */
  changed: boolean;
  /** The values the save would write, so the list matches what the save acts on. */
  pending: PendingAccountChange;
  action: AffectedRunsAction;
  onActionChange: (action: AffectedRunsAction) => void;
}

const stateLabel = (state: string) => (state === 'cancel_requested' ? 'cancelling' : state);

// A slot's endpoint changing moves in-flight work to another account, so the jobs bound to the old one are
// shown before Save and the operator picks what happens to them. Nothing renders when no job is bound.
function AccountSwitchPreflight({ slot, changed, pending, action, onActionChange }: AccountSwitchPreflightProps) {
  const { data, isLoading, isError } = useQuery({
    queryKey: affectedRunsKey(slot, pending),
    queryFn: () => getAffectedRuns(slot, pending),
    enabled: changed,
    retry: false,
  });
  const gone = !changed || isError || (data !== undefined && data.count === 0);

  // A choice made for a dialog that is gone must not carry into the next one.
  useEffect(() => {
    if (gone && action !== 'requeue') onActionChange('requeue');
  }, [gone, action, onActionChange]);

  if (!changed) return null;
  if (isLoading) {
    return <p className="text-sm text-muted-foreground">Checking for work on the current account...</p>;
  }
  if (isError) {
    return (
      <p className="text-sm text-muted-foreground">
        Could not list the jobs on the current account. They are requeued when you save.
      </p>
    );
  }
  if (!data || data.count === 0) return null;

  return (
    <div className="rounded-lg border border-warning/50 bg-warning/10 p-4">
      <p className="text-sm font-medium text-foreground">
        {data.count} {data.count === 1 ? 'job is' : 'jobs are'} still bound to the current {SLOT_LABELS[slot]} account
      </p>
      <ul className="mt-2 space-y-2 text-xs text-muted-foreground">
        {data.runs.map((run) => (
          <li key={run.runId} className="break-words">
            <span className="text-foreground">{run.podcastTitle}: {run.title}</span>
            <br />
            {stateLabel(run.state)}
            {run.provider ? `, ${LLM_PROVIDER_LABELS[run.provider as LlmProvider] ?? run.provider}` : ''}
          </li>
        ))}
      </ul>
      {data.runs.length < data.count && (
        <p className="mt-1 text-xs text-muted-foreground">
          {data.count - data.runs.length} more not listed.
        </p>
      )}
      <div className="mt-3">
        <SegmentedToggle
          options={ACTION_OPTIONS}
          value={action}
          onChange={onActionChange}
          ariaLabel={`What to do with jobs on the old ${SLOT_LABELS[slot]} account`}
        />
      </div>
      <p className="mt-2 text-xs text-muted-foreground">
        Requeue jobs sends each job back to the queue at its next model request. Cancel jobs stops each job now.
      </p>
    </div>
  );
}

export default AccountSwitchPreflight;
