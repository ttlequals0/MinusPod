import { useId, useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import DraftNumberInput, { parseOptionalNumber } from '../../../components/DraftNumberInput';
import { DemoDisabled } from '../../../components/DemoDisabled';
import ToggleSwitch from '../../../components/ToggleSwitch';
import { btnBase, btnPrimary } from '../../../components/buttonStyles';
import { invalidFieldBase, labelBase, underToggle } from '../../../components/fieldStyles';
import { subHeading } from '../../../components/pageStyles';
import { useUnsavedChanges } from '../../../hooks/useUnsavedChanges';
import { getErrorMessage } from '../../../api/client';
import {
  CLIENT_SETTINGS_QUERY_KEY, getClientSettings, updateClientSettings, type ClientSettings,
} from '../../../api/clientAdmin';

const MIN_DAYS = 1;
const MAX_DAYS = 365;
const DEFAULT_DAYS = 30;

const validDays = (v: number | null): v is number => v !== null && Number.isInteger(v) && v >= MIN_DAYS && v <= MAX_DAYS;

function ClientRetentionBlock({ enabled = true }: { enabled?: boolean }) {
  const { data: settings, isError } = useQuery({ queryKey: CLIENT_SETTINGS_QUERY_KEY, queryFn: getClientSettings, enabled });
  return (
    <div className="space-y-4">
      <h3 className={subHeading}>Episodes in use</h3>
      {isError ? (
        <p role="alert" className="text-sm text-destructive">Could not load server settings.</p>
      ) : settings && <RetentionForm settings={settings} />}
    </div>
  );
}

function RetentionForm({ settings }: { settings: ClientSettings }) {
  const queryClient = useQueryClient();
  const baseId = useId();
  const daysId = `${baseId}-days`;
  const storedOn = settings.retentionProtectInUse ?? true;
  const storedDays = settings.retentionProtectDays ?? DEFAULT_DAYS;
  // Edits overlay the stored values; undefined means unedited.
  const [onEdit, setOnEdit] = useState<boolean | undefined>(undefined);
  const [daysEdit, setDaysEdit] = useState<number | null | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const on = onEdit ?? storedOn;
  const days = daysEdit === undefined ? storedDays : daysEdit;

  const daysOk = validDays(days);
  const valid = !on || daysOk;
  const dirty = on !== storedOn || days !== storedDays;
  useUnsavedChanges(dirty);

  const mutation = useMutation({
    mutationFn: () => updateClientSettings({ retentionProtectInUse: on, retentionProtectDays: daysOk ? days : storedDays }),
    onSuccess: (next) => {
      setError(null);
      setSaved(true);
      setOnEdit(undefined);
      setDaysEdit(undefined);
      queryClient.setQueryData(CLIENT_SETTINGS_QUERY_KEY, next);
    },
    onError: (e) => setError(getErrorMessage(e, 'Could not save the protection settings.')),
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (valid && dirty && !mutation.isPending) mutation.mutate();
  };

  const showInvalid = on && !daysOk;
  return (
    <form onSubmit={submit} noValidate className="space-y-4">
      <div>
        <label className="flex items-center gap-3 cursor-pointer">
          <DemoDisabled>
            <ToggleSwitch
              checked={on}
              onChange={(v) => { setOnEdit(v); setSaved(false); setError(null); }}
              disabled={mutation.isPending}
              ariaLabel="Protect episodes in use from cleanup"
            />
          </DemoDisabled>
          <span className="text-sm font-medium text-foreground">Protect episodes in use from cleanup</span>
        </label>
        <p className={`mt-2 text-sm text-muted-foreground ${underToggle}`}>
          An episode is in use if it is in any profile&apos;s Up Next, if a profile has partly played it within the number of days below, or if it has a request that is still queued or processing. The cleanup does not remove the processed audio of these episodes.
        </p>
      </div>
      <div className={`min-w-0 sm:max-w-xs ${underToggle}`}>
        <label htmlFor={daysId} className={labelBase}>Partly played within (days)</label>
        <DraftNumberInput
          id={daysId}
          value={days}
          fallback={null}
          parse={parseOptionalNumber}
          onChange={(v) => { setDaysEdit(v); setSaved(false); setError(null); }}
          min={MIN_DAYS}
          max={MAX_DAYS}
          step={1}
          disabled={!on || mutation.isPending}
          ariaInvalid={showInvalid}
          ariaDescribedBy={`${daysId}-help${showInvalid ? ` ${daysId}-error` : ''}`}
          className={`w-full ${invalidFieldBase}`}
        />
        <p id={`${daysId}-help`} className="mt-1 text-sm text-muted-foreground">Used only when protection is on.</p>
        {showInvalid && <p id={`${daysId}-error`} role="alert" className="mt-1 text-sm text-destructive">Enter a whole number from {MIN_DAYS} to {MAX_DAYS}.</p>}
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <DemoDisabled>
          <button type="submit" disabled={mutation.isPending || !valid || !dirty} className={`${btnBase} ${btnPrimary}`}>
            {mutation.isPending ? 'Saving...' : 'Save protection settings'}
          </button>
        </DemoDisabled>
        {saved && !dirty && <span role="status" className="text-sm text-success">Protection settings saved.</span>}
      </div>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    </form>
  );
}

export default ClientRetentionBlock;
