import type { ReactNode } from 'react';

export interface RadioCardOption<V extends string> {
  value: V;
  label: ReactNode;
  help: ReactNode;
  // Shown in the warning tone under the help; with `blocked` it explains why the option is off.
  note?: ReactNode;
  blocked?: boolean;
}

interface Props<V extends string> {
  name: string;
  ariaLabel: string;
  value: V | null;
  options: RadioCardOption<V>[];
  onChange: (value: V) => void;
  disabled?: boolean;
}

// Native radios stretched over their row, so the whole row is the 44 px target.
function RadioCardGroup<V extends string>({ name, ariaLabel, value, options, onChange, disabled = false }: Props<V>) {
  return (
    <div role="radiogroup" aria-label={ariaLabel} className="space-y-2">
      {options.map((option) => {
        const off = disabled || option.blocked === true;
        const selected = value === option.value;
        return (
          <label
            key={option.value}
            className={`relative flex items-start gap-3 rounded-lg border px-3 py-2.5 transition-colors pointer-coarse:min-h-11 ${
              selected ? 'border-primary bg-primary/5' : 'border-border'
            } ${off ? 'opacity-60' : `cursor-pointer${selected ? '' : ' hover:bg-accent/40'}`}`}
          >
            <input
              type="radio"
              name={name}
              value={option.value}
              checked={selected}
              disabled={off}
              onChange={() => onChange(option.value)}
              className="peer absolute inset-0 m-0 h-full w-full cursor-pointer opacity-0 disabled:cursor-not-allowed"
            />
            <span
              aria-hidden="true"
              className={`mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full border-2 peer-focus-visible:ring-2 peer-focus-visible:ring-ring peer-focus-visible:ring-offset-1 peer-focus-visible:ring-offset-card ${selected ? 'border-primary' : 'border-muted-foreground/70'}`}
            >
              {selected && <span className="h-2 w-2 rounded-full bg-primary" />}
            </span>
            <span className="min-w-0">
              <span className="block text-sm font-medium text-foreground">{option.label}</span>
              <span className="block text-sm text-muted-foreground">{option.help}</span>
              {option.note && <span className="block text-sm text-warning">{option.note}</span>}
            </span>
          </label>
        );
      })}
    </div>
  );
}

export default RadioCardGroup;
