import { SAME_AS_DETECTION, SLOT_LABELS, SLOT_PRIMARY, SLOT_SECONDARY } from '../../api/types';
import { selectBase, labelBase } from '../../components/fieldStyles';

interface SlotOption {
  value: string;
  label: string;
  disabled?: boolean;
}

// Secondary is listed only while the secondary provider is configured and enabled.
export function detectionSlotOptions(secondaryEnabled: boolean): SlotOption[] {
  return [
    { value: SLOT_PRIMARY, label: SLOT_LABELS.primary },
    ...(secondaryEnabled ? [{ value: SLOT_SECONDARY, label: SLOT_LABELS.secondary }] : []),
  ];
}

export function inheritedSlotOptions(secondaryEnabled: boolean): SlotOption[] {
  return [{ value: SAME_AS_DETECTION, label: 'Same as detection' }, ...detectionSlotOptions(secondaryEnabled)];
}

interface StageProviderSelectProps {
  id: string;
  label: string;
  value: string;
  options: SlotOption[];
  onChange: (slot: string) => void;
  secondaryEnabled: boolean;
  disabled?: boolean;
  // Spans three rows of a grid parent so label row, control and notes line up with a sibling.
  aligned?: boolean;
}

function StageProviderSelect({ id, label, value, options, onChange, secondaryEnabled, aligned, disabled }: StageProviderSelectProps) {
  // A stage saved on the secondary slot before it was turned off keeps that
  // value; hiding the option would misrepresent what is actually stored.
  const strandedOnSecondary = value === SLOT_SECONDARY && !secondaryEnabled;
  const shownOptions = strandedOnSecondary
    ? [...options, { value: SLOT_SECONDARY, label: `${SLOT_LABELS.secondary} (off)` }]
    : options;
  return (
    <div className={aligned ? 'grid grid-rows-subgrid row-span-3 gap-y-0 max-sm:mb-3' : undefined}>
      <div className={aligned ? 'flex items-center justify-between gap-3 mb-2' : undefined}>
        <label htmlFor={id} className={labelBase}>
          {label}
        </label>
      </div>
      <select
        id={id}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        disabled={disabled}
        className={`w-full min-h-11 sm:min-h-0 ${selectBase} disabled:opacity-50`}
      >
        {shownOptions.map((o) => (
          <option key={o.value} value={o.value} disabled={o.disabled}>{o.label}</option>
        ))}
      </select>
      <div>
        {strandedOnSecondary && (
          <p className="mt-1 text-sm text-warning">
            {SLOT_LABELS.secondary} is off, so this stage runs on {SLOT_LABELS.primary}.
          </p>
        )}
      </div>
    </div>
  );
}

export default StageProviderSelect;
