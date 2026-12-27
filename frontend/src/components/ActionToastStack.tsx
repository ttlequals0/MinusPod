import type { ReactNode } from 'react';
import CloseButton from './CloseButton';

interface ActionToastStackProps {
  error: string | null;
  onDismissError: () => void;
  children?: ReactNode;
}

// Bottom-right stack: dismissible error banner above any confirm modal.
export default function ActionToastStack({ error, onDismissError, children }: ActionToastStackProps) {
  return (
    <div className="pointer-events-none *:pointer-events-auto fixed z-50 above-bottom-nav mb-4 left-[max(1rem,env(safe-area-inset-left))] right-[max(1rem,env(safe-area-inset-right))] flex flex-col items-end gap-2">
      {error && (
        <div role="alert" className="max-w-sm rounded-lg border border-destructive bg-card shadow-lg overflow-hidden">
          <div className="bg-destructive/10 text-destructive-on-tint p-4 text-sm flex items-start gap-3">
            <span className="flex-1">{error}</span>
            <CloseButton onClick={onDismissError} label="Dismiss error" className="shrink-0" />
          </div>
        </div>
      )}
      {children}
    </div>
  );
}
