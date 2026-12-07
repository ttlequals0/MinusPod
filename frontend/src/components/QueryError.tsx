import { btnSecondary, touchTarget } from './buttonStyles';
import { focusRing } from './fieldStyles';

export default function QueryError({ title, onRetry, retrying = false, retryLabel }: {
  title: string;
  // Names the button when a page shows more than one of these.
  retryLabel?: string;
  onRetry: () => void;
  retrying?: boolean;
}) {
  return (
    <div role="alert" className="rounded-lg border border-destructive/40 bg-card p-4 space-y-3">
      <p className="text-destructive">{title}</p>
      <button type="button" onClick={onRetry} disabled={retrying} aria-label={retrying ? undefined : retryLabel}
        className={`${btnSecondary} ${touchTarget} ${focusRing} rounded px-3 py-2 text-sm disabled:opacity-50`}>
        {retrying ? 'Retrying...' : 'Retry'}
      </button>
    </div>
  );
}
