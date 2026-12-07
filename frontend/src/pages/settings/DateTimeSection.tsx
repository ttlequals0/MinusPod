import { useEffect, useRef } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import CollapsibleSection from '../../components/CollapsibleSection';
import { getSettings, updateSettings } from '../../api/settings';
import { getErrorMessage } from '../../api/client';
import type { UpdateSettingsPayload } from '../../api/types';
import { selectBase, labelBase } from '../../components/fieldStyles';
import { DemoDisabled } from '../../components/DemoDisabled';
import {
  getDisplayPrefs, normalizeDisplayPrefs, setDisplayPrefs, useDisplayPrefs,
  type DateFormatPref, type TimeFormatPref, type WeekStartPref,
} from '../../utils/displayPrefs';

const DATE_FORMAT_LABELS: Record<DateFormatPref, string> = {
  auto: 'Automatic (browser)', mdy: 'MM/DD/YYYY', dmy: 'DD/MM/YYYY', iso: 'YYYY-MM-DD',
};
const TIME_FORMAT_LABELS: Record<TimeFormatPref, string> = {
  auto: 'Automatic', '12h': '12-hour', '24h': '24-hour',
};
const WEEK_START_LABELS: Record<WeekStartPref, string> = {
  auto: 'Automatic', sunday: 'Sunday', monday: 'Monday', saturday: 'Saturday', friday: 'Friday',
};

interface FieldProps<T extends string> {
  id: string;
  label: string;
  help: string;
  value: T;
  labels: Record<T, string>;
  onChange: (value: T) => void;
  disabled: boolean;
}

function PrefSelect<T extends string>({ id, label, help, value, labels, onChange, disabled }: FieldProps<T>) {
  return (
    <div>
      <label htmlFor={id} className={labelBase}>{label}</label>
      <DemoDisabled>
        <select
          id={id}
          value={value}
          disabled={disabled}
          onChange={(e) => onChange(e.target.value as T)}
          aria-describedby={`${id}-help`}
          className={`w-full ${selectBase}`}
        >
          {(Object.keys(labels) as T[]).map((key) => <option key={key} value={key}>{labels[key]}</option>)}
        </select>
      </DemoDisabled>
      <p id={`${id}-help`} className="mt-2 text-sm text-muted-foreground">{help}</p>
    </div>
  );
}

// Global display preferences. Each select saves on change, like the other single-field global settings, and
// is applied to the display store at once so the page reflects it before the settings refetch lands.
function DateTimeSection() {
  const queryClient = useQueryClient();
  const prefs = useDisplayPrefs();
  const settings = useQuery({ queryKey: ['settings'], queryFn: getSettings });
  const save = useMutation({
    mutationFn: (payload: UpdateSettingsPayload) => updateSettings(payload),
    onMutate: async (payload) => {
      // A refetch already in flight could answer with the old value and undo the change below.
      await queryClient.cancelQueries({ queryKey: ['settings'] });
      const previous = getDisplayPrefs();
      setDisplayPrefs(normalizeDisplayPrefs({ ...previous, ...payload }));
      return { previous };
    },
    // The server kept the old values, so put the store and its cache back.
    onError: (_error, _payload, context) => {
      if (context) setDisplayPrefs(context.previous);
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: ['settings'] }),
  });
  // One save at a time, so a late refetch cannot overwrite a newer pick and a failed save cannot undo it.
  const disabled = !settings.data || save.isPending;
  // A disabled select loses focus, so hand it back to the one that was changed once the save settles.
  const changedId = useRef<string | null>(null);
  useEffect(() => {
    if (save.isPending || !changedId.current) return;
    document.getElementById(changedId.current)?.focus();
    changedId.current = null;
  }, [save.isPending]);
  const change = (id: string, payload: UpdateSettingsPayload) => {
    changedId.current = id;
    save.mutate(payload);
  };

  return (
    <CollapsibleSection title="Date and time" subtitle="How dates and times are shown, and the first day of the week">
      <div className="space-y-4">
        <PrefSelect id="dateFormat" label="Date format" value={prefs.dateFormat} labels={DATE_FORMAT_LABELS}
            disabled={disabled} onChange={(dateFormat) => change('dateFormat', { dateFormat })}
            help="Automatic follows your browser's language." />
        <PrefSelect id="timeFormat" label="Time format" value={prefs.timeFormat} labels={TIME_FORMAT_LABELS}
            disabled={disabled} onChange={(timeFormat) => change('timeFormat', { timeFormat })}
            help="Automatic follows your browser's language." />
        <PrefSelect id="weekStart" label="First day of week" value={prefs.weekStart} labels={WEEK_START_LABELS}
            disabled={disabled} onChange={(weekStart) => change('weekStart', { weekStart })}
            help="Sets which day the week starts on in the stats charts. Automatic follows your browser's region." />
        {save.isError && <p role="alert" className="text-sm text-destructive">{getErrorMessage(save.error)}</p>}
        <p className="text-sm text-muted-foreground">Times always use this browser's time zone.</p>
      </div>
    </CollapsibleSection>
  );
}

export default DateTimeSection;
