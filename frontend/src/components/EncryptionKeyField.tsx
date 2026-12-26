import { useCallback, useState } from 'react';
import { getEncryptionKey } from '../api/setup';
import { getErrorMessage } from '../api/client';
import CopyButton from './CopyButton';
import { focusRing } from './fieldStyles';

// The key lives only in this hook's state, so it is gone when the component using it unmounts.
export function useEncryptionKey() {
  const [key, setKey] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const load = useCallback(() => {
    setError(null);
    setLoading(true);
    getEncryptionKey()
      .then((k) => { setKey(k); setError(null); })
      .catch((e) => setError(getErrorMessage(e, 'Could not load the encryption key.')))
      .finally(() => setLoading(false));
  }, []);

  return { key, error, loading, load, hide: () => setKey(null) };
}

export function EncryptionKeyDisplay({ keyText }: { keyText: string }) {
  return (
    <div className="flex flex-col sm:flex-row sm:items-center gap-2">
      <div
        role="textbox"
        aria-readonly="true"
        aria-label="Encryption key"
        tabIndex={0}
        className={`flex-1 min-w-0 px-3 py-2 rounded-lg border border-border bg-background font-mono text-sm break-all select-all ${focusRing}`}
      >
        {keyText}
      </div>
      <CopyButton text={keyText} label="Copy key" variant="secondary" className="shrink-0 w-full sm:w-auto justify-center px-3 py-2 min-h-10" />
    </div>
  );
}
