import type { ReactNode } from 'react';
import { DemoDisabled } from './DemoDisabled';
import { btnBase, btnDestructive, btnSecondary } from './buttonStyles';

interface Props {
  title: ReactNode;
  note: string;
  error: string | null;
  pending: boolean;
  onDownvote: () => void;
  onDone: () => void;
}

// Shared body of the downvote offers; nothing is sent unless Downvote is pressed.
export function DownvoteOfferBanner({ title, note, error, pending, onDownvote, onDone }: Props) {
  return (
    <div role="status" className="mb-3 flex flex-wrap items-center justify-between gap-x-4 gap-y-2 rounded-lg border border-border bg-card p-3 text-sm">
      <div className="min-w-0 space-y-1">
        <p className="text-foreground">{title}</p>
        <p className="text-xs text-muted-foreground">{note}</p>
        {error && <p role="alert" className="text-destructive">{error}</p>}
      </div>
      <div className="flex w-full shrink-0 items-center gap-2 max-sm:[&>*]:flex-1 sm:w-auto">
        <DemoDisabled>
          <button type="button" onClick={onDownvote} disabled={pending} className={`${btnBase} ${btnDestructive}`}>
            {pending ? 'Sending...' : 'Downvote'}
          </button>
        </DemoDisabled>
        <button type="button" onClick={onDone} disabled={pending} className={`${btnBase} ${btnSecondary}`}>
          Not now
        </button>
      </div>
    </div>
  );
}
