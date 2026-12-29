import type { ReactNode } from 'react';
import { ApiError, getErrorMessage } from '../../api/client';
import NumberInput, { parseInteger } from '../../components/NumberInput';
import { inputBase, labelBase } from '../../components/fieldStyles';
import SecretInput, { PASSWORD_MANAGER_IGNORE } from '../../components/SecretInput';

export const callout = 'rounded-md border border-warning/40 bg-warning/10 p-3 text-sm text-warning-on-tint';

export function syncErrorText(e: unknown): string {
  if (e instanceof ApiError && e.status === 409) return 'A sync is already running.';
  return getErrorMessage(e, 'Could not start a sync.');
}

export function normalizeUrl(raw: string): string {
  const text = raw.trim();
  try {
    const u = new URL(text);
    return `${u.origin}${u.pathname.replace(/\/+$/, '')}`;
  } catch {
    return text;
  }
}

export const sameValue = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

interface TextFieldProps {
  id: string;
  label: string;
  value: string;
  onChange: (v: string) => void;
  type?: string;
  autoComplete?: string;
  ignorePasswordManagers?: boolean;
  placeholder?: string;
  className?: string;
  error?: string | null;
  children?: ReactNode;
}

export function TextField({ id, label, value, onChange, type = 'text', autoComplete = 'off', ignorePasswordManagers = false, placeholder, className = '', error, children }: TextFieldProps) {
  return (
    <div>
      <label htmlFor={id} className={labelBase}>{label}</label>
      {type === 'password' ? (
        <SecretInput
          id={id}
          placeholder={placeholder}
          className={`${inputBase} w-full ${className}`}
          value={value}
          aria-invalid={!!error}
          aria-describedby={error ? `${id}-error` : undefined}
          onChange={(e) => onChange(e.target.value)}
        />
      ) : (
        <input
          id={id}
          type={type}
          autoComplete={autoComplete}
          {...(ignorePasswordManagers ? {
            spellCheck: false,
            autoCorrect: 'off',
            autoCapitalize: 'off',
            ...PASSWORD_MANAGER_IGNORE,
          } : {})}
          placeholder={placeholder}
          className={`${inputBase} w-full ${className}`}
          value={value}
          aria-invalid={!!error}
          aria-describedby={error ? `${id}-error` : undefined}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
      {error && <p id={`${id}-error`} role="alert" className="mt-1 text-sm text-destructive">{error}</p>}
      {children}
    </div>
  );
}

interface NumberRowProps {
  id: string;
  label: string;
  value: number;
  range: [number, number];
  fallback: number;
  onCommit: (v: number) => void;
  help?: string;
}

export function NumberRow({ id, label, value, range, fallback, onCommit, help }: NumberRowProps) {
  return (
    <div className="space-y-1">
      <div className="flex items-center justify-between gap-3">
        <label htmlFor={id} className="text-sm text-foreground flex-1 min-w-0">{label}</label>
        <NumberInput
          id={id}
          className="w-24 shrink-0"
          value={value}
          min={range[0]}
          max={range[1]}
          fallback={fallback}
          step={1}
          parse={parseInteger}
          ariaDescribedBy={help ? `${id}-help` : undefined}
          onCommit={onCommit}
        />
      </div>
      {help && <p id={`${id}-help`} className="text-sm text-muted-foreground">{help}</p>}
    </div>
  );
}

export type SyncNote = { tone: 'success' | 'warning' | 'error'; text: string };
const NOTE_CLASS: Record<SyncNote['tone'], string> = { success: 'text-success', warning: 'text-warning', error: 'text-destructive' };

// Wording both sync panels share; each panel adds its own codes.
export const COMMON_DETAIL_TEXT: Record<string, string> = {
  invalid_server_url: 'The server URL is not valid.',
  server_unreachable: 'Could not reach the server. Retrying.',
  server_redirected: 'The server redirected the request. Use its final URL.',
  bad_request: 'The server rejected the request.',
};

export function SyncNoteLine({ note }: { note: SyncNote | null }) {
  if (!note) return null;
  return <p role={note.tone === 'error' ? 'alert' : 'status'} className={`text-sm ${NOTE_CLASS[note.tone]}`}>{note.text}</p>;
}
