import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { ChevronDown, Plus } from 'lucide-react';
import { useOutsideClick } from '../../hooks/useOutsideClick';
import { inputBase } from '../fieldStyles';
import { sponsorNameMatch } from '../../utils/sponsorSearch';

export interface SponsorOption {
  id: number;
  name: string;
}

interface Props {
  id?: string;
  ariaLabel?: string;
  value: string;
  onChange: (next: string) => void;
  sponsors: SponsorOption[];
  placeholder?: string;
  inputClassName?: string;
  disabled?: boolean;
}

// Controlled sponsor combobox. The dropdown renders in the React tree (not a native <datalist>) so a
// suggestion click inside a modal does not bubble past its stopPropagation boundary and dismiss it.
// Selection uses onMouseDown, not onClick: onBlur fires before onClick and would collapse the menu first.
export function SponsorInput({ id, ariaLabel, value, onChange, sponsors, placeholder, inputClassName = '', disabled = false }: Props) {
  const listboxId = useId();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState(value);
  const wrapperRef = useRef<HTMLDivElement | null>(null);

  // Keep local input in sync if the parent updates `value` externally
  // (e.g. resolve to a canonical sponsor name post-save).
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setQuery(value);
  }, [value]);

  // Close the menu on outside click (so a click on the modal chrome but
  // outside this input does not leave a stray dropdown). target: window
  // preserves this component's original listener target.
  useOutsideClick(wrapperRef, open, () => setOpen(false), { touch: true, target: window });

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return sponsors.slice(0, 8);
    return sponsors.filter((s) => sponsorNameMatch(s.name, q) !== null).slice(0, 8);
  }, [query, sponsors]);

  const exactMatch = filtered.some(
    (s) => sponsorNameMatch(s.name, query.trim()) === 'exact'
  );
  const trimmed = query.trim();

  const commit = (next: string) => {
    setQuery(next);
    onChange(next);
    setOpen(false);
  };

  const showList = open && (filtered.length > 0 || (!exactMatch && trimmed.length > 0));

  return (
    <div ref={wrapperRef} className="relative">
      <input
        id={id}
        type="text"
        role="combobox"
        aria-label={ariaLabel}
        aria-controls={showList ? listboxId : undefined}
        value={query}
        disabled={disabled}
        placeholder={placeholder ?? 'e.g. BetterHelp, Squarespace, Progressive'}
        onChange={(e) => {
          setQuery(e.target.value);
          onChange(e.target.value);
          setOpen(true);
        }}
        onFocus={() => { if (!disabled) setOpen(true); }}
        onKeyDown={(e) => {
          if (e.key === 'Escape') {
            e.stopPropagation();
            setOpen(false);
          }
        }}
        className={`w-full pr-8 ${inputBase} ${inputClassName}`}
        aria-autocomplete="list"
        aria-expanded={showList}
      />
      <ChevronDown
        className={`absolute right-2.5 top-1/2 -translate-y-1/2 w-4 h-4 text-muted-foreground pointer-events-none transition-transform ${open ? 'rotate-180' : ''}`}
        aria-hidden
      />
      {showList && (
        <ul
          id={listboxId}
          role="listbox"
          aria-label={ariaLabel ? `${ariaLabel} suggestions` : 'Sponsor suggestions'}
          className="absolute z-20 mt-1 w-full max-h-64 overflow-auto rounded-md border border-border bg-card shadow-lg text-sm"
        >
          {filtered.map((s) => (
            <li
              key={s.id}
              role="option"
              aria-selected={s.name === query}
              onMouseDown={(e) => {
                e.preventDefault();
                commit(s.name);
              }}
              className="px-3 py-1.5 flex items-center cursor-pointer hover:bg-accent text-foreground"
            >
              {s.name}
            </li>
          ))}
          {!exactMatch && trimmed.length > 0 && (
            <li
              role="option"
              aria-selected={false}
              onMouseDown={(e) => {
                e.preventDefault();
                commit(trimmed);
              }}
              className="px-3 py-1.5 flex items-center cursor-pointer hover:bg-accent text-primary border-t border-border"
            >
              <Plus className="inline w-4 h-4 mr-1 align-text-bottom" aria-hidden="true" />
              Add <strong className="font-semibold">{trimmed}</strong>
            </li>
          )}
        </ul>
      )}
    </div>
  );
}
