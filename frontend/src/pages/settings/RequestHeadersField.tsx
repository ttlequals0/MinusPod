import { useEffect, useId, useRef, useState, type FormEvent } from 'react';
import { getErrorMessage } from '../../api/client';
import ChevronCaret from '../../components/ChevronCaret';
import { DemoDisabled } from '../../components/DemoDisabled';
import SecretInput from '../../components/SecretInput';
import { btnBase, btnGhost, btnOutline, btnPrimary } from '../../components/buttonStyles';
import { inputBase, labelBase } from '../../components/fieldStyles';
import { subCard } from '../../components/pageStyles';

export const MAX_REQUEST_HEADERS = 10;

// One header per call: a string sets or replaces it, null removes it.
export type RequestHeadersChange = (headers: Record<string, string | null>) => Promise<void>;

interface RequestHeadersFieldProps {
  names: string[];
  onChange: RequestHeadersChange;
}

type PendingFocus = { kind: 'input' } | { kind: 'remove'; index: number } | null;

function RequestHeadersField({ names, onChange }: RequestHeadersFieldProps) {
  const uid = useId();
  const panelId = `${uid}-panel`;
  const nameId = `${uid}-name`;
  const valueId = `${uid}-value`;
  const helpId = `${uid}-help`;
  const errorId = `${uid}-error`;
  const [open, setOpen] = useState(false);
  const [name, setName] = useState('');
  const [value, setValue] = useState('');
  const [busy, setBusy] = useState<'add' | 'remove' | null>(null);
  const [removing, setRemoving] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const pendingFocus = useRef<PendingFocus>(null);
  const [focusTick, setFocusTick] = useState(0);
  const nameRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLUListElement>(null);

  useEffect(() => {
    const target = pendingFocus.current;
    if (!target) return;
    pendingFocus.current = null;
    const buttons = listRef.current?.querySelectorAll<HTMLButtonElement>('button') ?? [];
    if (target.kind === 'remove' && buttons.length > 0) {
      buttons[Math.min(target.index, buttons.length - 1)].focus();
    } else {
      nameRef.current?.focus();
    }
  }, [focusTick]);

  async function handleAdd(e: FormEvent) {
    e.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) { setError('Enter a header name.'); nameRef.current?.focus(); return; }
    if (!value) { setError('Enter a value.'); return; }
    setBusy('add'); setError(null);
    try {
      await onChange({ [trimmed]: value });
      setName(''); setValue('');
      pendingFocus.current = { kind: 'input' }; setFocusTick((t) => t + 1);
    } catch (err) {
      setError(getErrorMessage(err, 'Could not save the header.'));
    } finally { setBusy(null); }
  }

  async function handleRemove(header: string, index: number) {
    setBusy('remove'); setRemoving(header); setError(null);
    try {
      await onChange({ [header]: null });
      pendingFocus.current = { kind: 'remove', index }; setFocusTick((t) => t + 1);
    } catch (err) {
      setError(getErrorMessage(err, 'Could not remove the header.'));
    } finally { setBusy(null); setRemoving(null); }
  }

  const atLimit = names.length >= MAX_REQUEST_HEADERS;
  const errorProps = error ? { 'aria-invalid': true, 'aria-describedby': `${helpId} ${errorId}` } : { 'aria-describedby': helpId };

  return (
    <div className="mt-2">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setOpen((o) => !o)}
        className={`${btnBase} ${btnGhost} -ml-3`}
      >
        <ChevronCaret expanded={open} />
        {names.length > 0 ? `Custom request headers (${names.length})` : 'Custom request headers'}
      </button>
      <div id={panelId} hidden={!open} className={`${subCard} mt-1 p-3 space-y-3`}>
        <p id={helpId} className="text-sm text-muted-foreground">
          Headers are sent only with requests that use this key, for example when a gateway requires them. Values are stored encrypted and never shown again. To change a value, add the same name again.
        </p>
        {names.length > 0 && (
          <ul ref={listRef} aria-label="Stored headers" className="space-y-2">
            {names.map((header, index) => (
              <li key={header} className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2">
                <div className="min-w-0 flex-1 basis-40">
                  <span className="block font-mono text-sm text-foreground break-all">{header}</span>
                  <span className="block text-xs text-muted-foreground">Stored</span>
                </div>
                <DemoDisabled>
                  <button
                    type="button"
                    disabled={busy !== null}
                    aria-label={`Remove header ${header}`}
                    onClick={() => handleRemove(header, index)}
                    className={`${btnBase} ${btnOutline}`}
                  >
                    {removing === header ? 'Removing...' : 'Remove'}
                  </button>
                </DemoDisabled>
              </li>
            ))}
          </ul>
        )}
        {atLimit ? (
          <p className="text-sm text-muted-foreground">
            This key has {MAX_REQUEST_HEADERS} headers, the maximum. Remove one to add another.
          </p>
        ) : (
          <form onSubmit={handleAdd} className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_1fr_auto] sm:items-end">
            <div className="min-w-0">
              <label htmlFor={nameId} className={labelBase}>Header name</label>
              <input
                ref={nameRef}
                id={nameId}
                type="text"
                value={name}
                disabled={busy !== null}
                onChange={(e) => setName(e.target.value)}
                placeholder="X-Custom-Header"
                autoComplete="off"
                spellCheck={false}
                className={`${inputBase} w-full font-mono`}
                {...errorProps}
              />
            </div>
            <div className="min-w-0">
              <label htmlFor={valueId} className={labelBase}>Value</label>
              <SecretInput
                id={valueId}
                value={value}
                disabled={busy !== null}
                onChange={(e) => setValue(e.target.value)}
                className={`${inputBase} w-full font-mono`}
              />
            </div>
            <DemoDisabled>
              <button type="submit" disabled={busy !== null} className={`${btnBase} ${btnPrimary} sm:min-h-10`}>
                {busy === 'add' ? 'Adding...' : 'Add'}
              </button>
            </DemoDisabled>
          </form>
        )}
        {error && <p id={errorId} role="alert" className="text-sm text-destructive">{error}</p>}
      </div>
    </div>
  );
}

export default RequestHeadersField;
