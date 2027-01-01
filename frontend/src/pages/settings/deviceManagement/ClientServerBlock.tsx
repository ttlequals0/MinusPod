import { useId, useState, type FormEvent } from 'react';
import { ArrowDown, ArrowUp, X } from 'lucide-react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { DemoDisabled } from '../../../components/DemoDisabled';
import { btnBase, btnGhost, btnOutline, btnPrimary, touchTarget } from '../../../components/buttonStyles';
import { focusRing, inputBase, labelBase } from '../../../components/fieldStyles';
import { subHeading } from '../../../components/pageStyles';
import { tableBody, tableCard } from '../../../components/tableStyles';
import { useUnsavedChanges } from '../../../hooks/useUnsavedChanges';
import { getErrorMessage } from '../../../api/client';
import { CLIENT_SETTINGS_QUERY_KEY, getClientSettings, updateClientSettings } from '../../../api/clientAdmin';

const MAX_NAME_LENGTH = 64;

const sameList = (a: string[], b: string[]) => a.length === b.length && a.every((v, i) => v === b[i]);

function ClientServerBlock() {
  const queryClient = useQueryClient();
  const nameId = useId();
  const addressId = useId();
  const { data: settings, isError } = useQuery({ queryKey: CLIENT_SETTINGS_QUERY_KEY, queryFn: getClientSettings });
  const [name, setName] = useState('');
  const [list, setList] = useState<string[]>([]);
  const [draft, setDraft] = useState('');
  // Set after a save that left the list empty: the server then answers with its feed address.
  const [feedAddress, setFeedAddress] = useState<string | null>(null);
  const [nameError, setNameError] = useState<string | null>(null);
  const [addressError, setAddressError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [seeded, setSeeded] = useState(false);

  if (settings && !seeded) {
    setSeeded(true);
    setName(settings.serverName);
    setList(settings.addresses);
  }

  const dirty = seeded && settings !== undefined && (name.trim() !== settings.serverName || !sameList(list, settings.addresses) || draft.trim() !== '');
  useUnsavedChanges(dirty);

  const mutation = useMutation({
    mutationFn: (addresses: string[]) => updateClientSettings({ serverName: name.trim(), addresses }),
    onSuccess: (next, sent) => {
      setNameError(null);
      setAddressError(null);
      setName(next.serverName);
      setFeedAddress(sent.length === 0 ? (next.addresses[0] ?? null) : null);
      setList(sent.length === 0 ? [] : next.addresses);
      setDraft('');
      setSaved(true);
      queryClient.setQueryData(CLIENT_SETTINGS_QUERY_KEY, sent.length === 0 ? { ...next, addresses: [] } : next);
    },
    onError: (e) => {
      const message = getErrorMessage(e, 'Could not save the server settings.');
      const addressProblem = /address/i.test(message);
      setNameError(addressProblem ? null : message);
      setAddressError(addressProblem ? message : null);
    },
  });

  const edit = (next: string[]) => { setList(next); setAddressError(null); setSaved(false); setFeedAddress(null); };
  const move = (i: number, by: number) => {
    const next = [...list];
    [next[i], next[i + by]] = [next[i + by], next[i]];
    edit(next);
  };
  const add = () => {
    const value = draft.trim().replace(/\/+$/, '');
    if (!value) return;
    if (!list.includes(value)) edit([...list, value]);
    setDraft('');
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (mutation.isPending) return;
    if (!name.trim() || name.trim().length > MAX_NAME_LENGTH) {
      setNameError(`Enter 1 to ${MAX_NAME_LENGTH} characters.`);
      return;
    }
    const pending = draft.trim().replace(/\/+$/, '');
    mutation.mutate(pending && !list.includes(pending) ? [...list, pending] : list);
  };

  return (
    <form onSubmit={submit} noValidate className="space-y-4">
      <h3 className={subHeading}>Server</h3>
      {isError ? (
        <p role="alert" className="text-sm text-destructive">Could not load server settings.</p>
      ) : (
        <>
          <div>
            <label htmlFor={nameId} className={labelBase}>Server name</label>
            <input
              id={nameId}
              type="text"
              value={name}
              maxLength={MAX_NAME_LENGTH}
              onChange={(e) => { setName(e.target.value); setNameError(null); setSaved(false); }}
              aria-invalid={nameError ? true : undefined}
              aria-describedby={`${nameId}-help${nameError ? ` ${nameId}-error` : ''}`}
              className={`${inputBase} w-full aria-invalid:border-destructive aria-invalid:ring-2 aria-invalid:ring-destructive`}
            />
            <p id={`${nameId}-help`} className="mt-1 text-sm text-muted-foreground">Apps show this name for the server.</p>
            {nameError && <p id={`${nameId}-error`} role="alert" className="mt-1 text-sm text-destructive">{nameError}</p>}
          </div>

          <div>
            <h4 className="text-sm font-medium text-foreground mb-1">Addresses</h4>
            <p id={`${addressId}-rule`} className="text-sm text-muted-foreground mb-2">
              Apps try these in order and use the first that responds. An address outside the local network must use https.
            </p>
            {list.length === 0 ? (
              <p className="text-sm text-muted-foreground mb-2">
                {feedAddress
                  ? <>The server uses its feed address: <span className="font-mono break-all text-foreground">{feedAddress}</span></>
                  : 'No addresses are set. The server uses its feed address.'}
              </p>
            ) : (
              <ul aria-label="Addresses in order of use" className={`${tableCard} ${tableBody} mb-2`}>
                {list.map((address, i) => (
                  <li key={address} className="flex flex-col gap-1 px-3 py-2 sm:flex-row sm:items-center sm:py-1">
                    <span className="min-w-0 flex-1 break-all font-mono text-sm text-foreground">{address}</span>
                    <span className="flex shrink-0 justify-end gap-1">
                    <button type="button" disabled={i === 0} onClick={() => move(i, -1)} aria-label={`Move ${address} up`}
                      className={`${btnBase} ${btnGhost} ${touchTarget} shrink-0 justify-center`}><ArrowUp className="h-4 w-4" aria-hidden="true" /></button>
                    <button type="button" disabled={i === list.length - 1} onClick={() => move(i, 1)} aria-label={`Move ${address} down`}
                      className={`${btnBase} ${btnGhost} ${touchTarget} shrink-0 justify-center`}><ArrowDown className="h-4 w-4" aria-hidden="true" /></button>
                    <button type="button" onClick={() => edit(list.filter((a) => a !== address))} aria-label={`Remove ${address}`}
                      className={`${btnBase} ${btnGhost} ${touchTarget} shrink-0 justify-center`}><X className="h-4 w-4" aria-hidden="true" /></button>
                    </span>
                  </li>
                ))}
              </ul>
            )}
            <label htmlFor={addressId} className={labelBase}>New address</label>
            <div className="flex flex-wrap items-stretch gap-2">
              <input
                id={addressId}
                type="url"
                value={draft}
                inputMode="url"
                autoCapitalize="none"
                spellCheck={false}
                onChange={(e) => { setDraft(e.target.value); setAddressError(null); }}
                onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); add(); } }}
                placeholder="https://minuspod.example.com"
                aria-invalid={addressError ? true : undefined}
                aria-describedby={`${addressId}-rule${addressError ? ` ${addressId}-error` : ''}`}
                className={`${inputBase} min-w-0 flex-1 basis-48 aria-invalid:border-destructive aria-invalid:ring-2 aria-invalid:ring-destructive`}
              />
              <button type="button" onClick={add} disabled={!draft.trim()} className={`${btnBase} ${btnOutline} ${focusRing}`}>Add address</button>
            </div>
            {addressError && <p id={`${addressId}-error`} role="alert" className="mt-1 text-sm text-destructive">{addressError}</p>}
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <DemoDisabled>
              <button type="submit" disabled={mutation.isPending || !seeded} className={`${btnBase} ${btnPrimary}`}>
                {mutation.isPending ? 'Saving...' : 'Save server settings'}
              </button>
            </DemoDisabled>
            {saved && !dirty && <span role="status" className="text-sm text-success">Server settings saved.</span>}
          </div>
        </>
      )}
    </form>
  );
}

export default ClientServerBlock;
