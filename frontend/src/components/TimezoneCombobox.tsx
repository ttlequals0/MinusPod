import { useMemo } from 'react';
import { useComboboxNav } from '../hooks/useComboboxNav';
import { inputBase } from './fieldStyles';
import { listTimezones } from '../utils/timezones';

interface TimezoneComboboxProps {
  id?: string;
  value: string;
  onChange: (zone: string) => void;
  describedBy?: string;
  disabled?: boolean;
  className?: string;
}

const norm = (s: string) => s.trim().toLowerCase().replace(/\s+/g, '_');

function TimezoneCombobox({ id, value, onChange, describedBy, disabled = false, className = '' }: TimezoneComboboxProps) {
  const zones = useMemo(() => listTimezones(), []);
  const selectedIndex = useMemo(() => {
    const idx = zones.indexOf(value);
    return idx >= 0 ? idx : 0;
  }, [zones, value]);
  const { open, setOpen, query, setQuery, highlight, setHighlight, rootRef, listRef, listId, close, onBlur, onKeyDown } = useComboboxNav(selectedIndex);

  const options = useMemo(() => {
    const q = norm(query);
    return q ? zones.filter((z) => z.toLowerCase().includes(q)) : zones;
  }, [zones, query]);

  const commit = (zone: string) => {
    onChange(zone);
    close();
  };

  return (
    <div ref={rootRef} className={`relative ${className}`}>
      <input
        id={id}
        type="text"
        role="combobox"
        disabled={disabled}
        aria-expanded={open}
        aria-autocomplete="list"
        aria-controls={open ? listId : undefined}
        aria-activedescendant={open && options[highlight] ? `${listId}-${highlight}` : undefined}
        aria-describedby={describedBy}
        value={open ? query : value}
        placeholder="Type a timezone"
        onFocus={() => { if (!disabled) setOpen(true); }}
        onClick={() => { if (!disabled) setOpen(true); }}
        onBlur={onBlur}
        onChange={(e) => {
          if (disabled) return;
          setOpen(true);
          setQuery(e.target.value);
        }}
        onKeyDown={(e) => onKeyDown(e, {
          count: options.length,
          onEnter: (h) => { if (options[h]) commit(options[h]); },
        })}
        className={`${inputBase} w-full`}
      />
      {open && (
        <ul
          ref={listRef}
          id={listId}
          role="listbox"
          aria-label="Timezones"
          className="absolute z-40 mt-1 w-full max-h-72 overflow-y-auto rounded-lg border border-border bg-card shadow-lg"
        >
          {options.map((zone, i) => (
            <li
              key={zone}
              id={`${listId}-${i}`}
              role="option"
              aria-selected={zone === value}
              onMouseEnter={() => setHighlight(i)}
              onMouseDown={(e) => {
                e.preventDefault();
                commit(zone);
              }}
              className={`flex items-center px-3 py-1.5 cursor-pointer text-sm break-all ${
                i === highlight ? 'bg-secondary text-secondary-foreground' : 'text-foreground'
              } ${zone === value ? 'font-medium' : ''}`}
            >
              {zone}
            </li>
          ))}
          {options.length === 0 && (
            <li className="px-3 py-2 text-sm text-muted-foreground">No matches.</li>
          )}
        </ul>
      )}
    </div>
  );
}

export default TimezoneCombobox;
