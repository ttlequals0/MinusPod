import { useId, useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import DraftNumberInput, { parseOptionalNumber } from '../../../components/DraftNumberInput';
import { DemoDisabled } from '../../../components/DemoDisabled';
import { btnBase, btnPrimary } from '../../../components/buttonStyles';
import { invalidFieldBase, labelBase } from '../../../components/fieldStyles';
import { useUnsavedChanges } from '../../../hooks/useUnsavedChanges';
import { getErrorMessage } from '../../../api/client';
import {
  CLIENT_SETTINGS_QUERY_KEY, getClientSettings, updateClientSettings, type ClientLimits, type ClientSettings,
} from '../../../api/clientAdmin';

type LimitName = keyof ClientLimits;

const LIMIT_FIELDS: { name: LimitName; label: string; help: string; min: number; max: number }[] = [
  { name: 'profiles', label: 'Profiles per server', help: 'Adding a profile fails once this many exist.', min: 1, max: 500 },
  { name: 'devicesPerProfile', label: 'Devices per profile', help: 'Pairing fails when a profile has this many devices.', min: 1, max: 100 },
  { name: 'pairingCodeMinutes', label: 'Pairing code lifetime (minutes)', help: 'How long a pairing code remains valid.', min: 1, max: 60 },
  { name: 'pairingPinAttempts', label: 'Incorrect PINs before a code is void', help: 'A code is void after this many incorrect entries.', min: 3, max: 10 },
  { name: 'itemsPerProfile', label: 'Sync items per profile', help: 'A new item is rejected once a profile has this many.', min: 10_000, max: 2_000_000 },
  {
    name: 'itemBytesPerProfile',
    label: 'Stored item size per profile (bytes)',
    help: "A write that adds data is rejected once a profile's items total this many bytes. The default is 64 MiB.",
    min: 8_388_608,
    max: 1_073_741_824,
  },
  { name: 'statisticsRowsPerProfile', label: 'Statistics rows per profile', help: 'A new statistics row is rejected once a profile has this many.', min: 100_000, max: 10_000_000 },
  { name: 'eventRetentionDays', label: 'Change history retention (days)', help: 'How long the change feed and deletion markers are kept.', min: 1, max: 365 },
  { name: 'requestsPerDay', label: 'Requests per profile per day', help: "Processing requests that one profile can make each day. The day resets at midnight in the server's time zone.", min: 1, max: 1000 },
  { name: 'latestPerRequest', label: 'Latest episodes per request', help: "How many of a show's latest episodes an app can include in a single request.", min: 1, max: 50 },
  {
    name: 'newFeedsPerDay',
    label: 'New feeds per profile per day',
    help: "How many new shows one profile can add each day, not counting shows the server already has. Each profile has a lifetime allowance of 500 new shows that a library match can add outside this limit; after it is used, a match's new shows count against it.",
    min: 1,
    max: 500,
  },
];

type Draft = Record<LimitName, number | null>;

const inRange = (v: number | null, min: number, max: number): v is number => v !== null && Number.isInteger(v) && v >= min && v <= max;
const fromLimits = (limits: ClientLimits) => Object.fromEntries(LIMIT_FIELDS.map((f) => [f.name, limits[f.name]])) as Draft;
const formatRange = (n: number) => n.toLocaleString('en-US');

function ClientLimitsBlock({ enabled = true }: { enabled?: boolean }) {
  const { data: settings, isError } = useQuery({ queryKey: CLIENT_SETTINGS_QUERY_KEY, queryFn: getClientSettings, enabled });
  return (
    <div className="space-y-4">
      <p className="text-sm text-muted-foreground">Lowering a limit does not remove existing profiles or devices.</p>
      {isError ? (
        <p role="alert" className="text-sm text-destructive">Could not load server settings.</p>
      ) : settings && <LimitsForm settings={settings} />}
    </div>
  );
}

function LimitsForm({ settings }: { settings: ClientSettings }) {
  const queryClient = useQueryClient();
  const baseId = useId();
  // Edits overlay the stored limits; null means unedited.
  const [edits, setEdits] = useState<Draft | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const stored = fromLimits(settings.limits);
  const draft = edits ?? stored;

  const valid = LIMIT_FIELDS.every((f) => inRange(draft[f.name], f.min, f.max));
  const dirty = LIMIT_FIELDS.some((f) => draft[f.name] !== stored[f.name]);
  useUnsavedChanges(dirty);

  const mutation = useMutation({
    mutationFn: () => updateClientSettings({ limits: draft as ClientLimits }),
    onSuccess: (next) => {
      setError(null);
      setSaved(true);
      setEdits(null);
      queryClient.setQueryData(CLIENT_SETTINGS_QUERY_KEY, next);
    },
    onError: (e) => setError(getErrorMessage(e, 'Could not save the limits.')),
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (valid && dirty && !mutation.isPending) mutation.mutate();
  };

  return (
    <form onSubmit={submit} noValidate className="space-y-4">
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        {LIMIT_FIELDS.map((f) => {
          const id = `${baseId}-${f.name}`;
          const ok = inRange(draft[f.name], f.min, f.max);
          return (
            <div key={f.name} className="min-w-0">
              <label htmlFor={id} className={labelBase}>{f.label}</label>
              <DraftNumberInput
                id={id}
                value={draft[f.name]}
                fallback={null}
                parse={parseOptionalNumber}
                onChange={(v) => { setEdits({ ...draft, [f.name]: v }); setSaved(false); setError(null); }}
                min={f.min}
                max={f.max}
                step={1}
                ariaInvalid={!ok}
                ariaDescribedBy={`${id}-help${!ok ? ` ${id}-error` : ''}`}
                className={`w-full ${invalidFieldBase}`}
              />
              <p id={`${id}-help`} className="mt-1 text-sm text-muted-foreground">{f.help}</p>
              {!ok && <p id={`${id}-error`} role="alert" className="mt-1 text-sm text-destructive">Enter a whole number from {formatRange(f.min)} to {formatRange(f.max)}.</p>}
            </div>
          );
        })}
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <DemoDisabled>
          <button type="submit" disabled={mutation.isPending || !valid || !dirty} className={`${btnBase} ${btnPrimary}`}>
            {mutation.isPending ? 'Saving...' : 'Save limits'}
          </button>
        </DemoDisabled>
        {saved && !dirty && <span role="status" className="text-sm text-success">Limits saved.</span>}
      </div>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    </form>
  );
}

export default ClientLimitsBlock;
