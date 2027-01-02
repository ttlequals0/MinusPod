import { inputBase, invalidField, labelBase } from './fieldStyles';
import { URL_PREFIX } from '../urlPrefix';
import type { SetupState } from '../api/setup';

type BaseUrlState = SetupState['baseUrl'];

// A saved, app or environment address wins; otherwise offer the address this page was opened at, including a reverse-proxy prefix.
export function defaultFeedAddress(baseUrl: BaseUrlState): string {
  return baseUrl.source !== 'default' ? baseUrl.value : `${window.location.origin}${URL_PREFIX}`;
}

const FEED_ADDRESS_HINT = 'An address with localhost in it only works for podcast apps on this computer.';
const FEED_ADDRESS_APP_HINT = 'Set by the MinusPod app. Change it only if podcast apps reach MinusPod at a different address.';

interface FeedAddressInputProps {
  id: string;
  value: string;
  onChange: (value: string) => void;
  error: string | null;
  disabled: boolean;
  source: BaseUrlState['source'];
  autoFocus?: boolean;
  label?: string;
  // Name of the environment variable that locks the field.
  envVar?: string;
  hint?: string;
  placeholder?: string;
}

// Editable address, or the read-only value with a note when the BASE_URL environment variable sets it.
export function FeedAddressInput({ id, value, onChange, error, disabled, source, autoFocus, label = 'Feed address', envVar = 'BASE_URL', hint, placeholder }: FeedAddressInputProps) {
  const fromEnv = source === 'env';
  const helpId = `${id}-help`;
  const help = hint ?? (source === 'app' ? FEED_ADDRESS_APP_HINT : FEED_ADDRESS_HINT);
  return (
    <div>
      <label htmlFor={id} className={labelBase}>{label}</label>
      <input
        type="url"
        id={id}
        inputMode="url"
        autoComplete="off"
        spellCheck={false}
        autoFocus={autoFocus && !fromEnv}
        readOnly={fromEnv}
        disabled={disabled}
        value={value}
        placeholder={placeholder}
        onChange={(e) => onChange(e.target.value)}
        aria-invalid={error ? true : undefined}
        aria-describedby={error ? `${helpId} ${id}-error` : helpId}
        className={`${inputBase} ${invalidField} w-full ${fromEnv ? 'bg-muted text-muted-foreground' : ''}`}
      />
      <p id={helpId} className="mt-1 text-sm text-muted-foreground">
        {fromEnv
          ? <>Set by <code className="font-mono text-xs bg-muted px-1 py-0.5 rounded">{envVar}</code> in the environment, so it cannot be changed here.</>
          : help}
      </p>
      {error && <p id={`${id}-error`} role="alert" className="mt-1 text-sm text-destructive">{error}</p>}
    </div>
  );
}
