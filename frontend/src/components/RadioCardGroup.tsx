import type { ReactNode } from 'react';

export interface RadioCardOption<V extends string> {
  value: V;
  label: ReactNode;
  badge?: ReactNode;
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

// Native radios cover the label row so any interactive control inside `note` stays clickable and un-dimmed.
function RadioCardGroup<V extends string>({ name, ariaLabel, value, options, onChange, disabled = false }: Props<V>) {
  return (
    <div role="radiogroup" aria-label={ariaLabel} className="space-y-2">
      {options.map((option) => {
        const off = disabled || option.blocked === true;
        const selected = value === option.value;
        const noteId = option.note ? `${name}-${option.value}-note` : undefined;
        return (
          <div
            key={option.value}
            className={`rounded-lg border transition-colors ${
              selected ? 'border-primary bg-primary/5' : 'border-border'
            } ${off || selected ? '' : 'hover:bg-accent/40'}`}
          >
            <label
              className={`relative flex items-start gap-3 px-3 py-2.5 pointer-coarse:min-h-11 ${
                off ? '' : 'cursor-pointer'
              }`}
            >
              <input
                type="radio"
                name={name}
                value={option.value}
                checked={selected}
                disabled={off}
                onChange={() => onChange(option.value)}
                aria-describedby={noteId}
                className="peer absolute inset-0 m-0 h-full w-full cursor-pointer opacity-0 disabled:cursor-not-allowed"
              />
              <span
                aria-hidden="true"
                className={`mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full border-2 peer-focus-visible:ring-2 peer-focus-visible:ring-ring peer-focus-visible:ring-offset-1 peer-focus-visible:ring-offset-card ${selected ? 'border-primary' : 'border-muted-foreground/70'} ${off ? 'opacity-60' : ''}`}
              >
                {selected && <span className="h-2 w-2 rounded-full bg-primary" />}
              </span>
              <span className={`min-w-0 ${off ? 'opacity-60' : ''}`}>
                <span className={option.badge ? 'flex flex-wrap items-center gap-2 text-sm font-medium text-foreground' : 'block text-sm font-medium text-foreground'}>
                  {option.label}
                  {option.badge}
                </span>
                <span className="block text-sm text-muted-foreground">{option.help}</span>
              </span>
            </label>
            {option.note && (
              <div id={noteId} className="px-3 pb-2.5 pl-10 text-sm text-warning">
                {option.note}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

export default RadioCardGroup;
