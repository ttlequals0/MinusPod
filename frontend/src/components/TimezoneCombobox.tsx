import { useMemo } from 'react';
import { useComboboxNav } from '../hooks/useComboboxNav';
import { inputBase } from './fieldStyles';
import { listTimezones } from '../utils/timezones';

interface TimezoneComboboxProps {
  id?: string;
  value: string;
  onChange: (zone: string) => void;
  describedBy?: string;
  className?: string;
}

const norm = (s: string) => s.trim().toLowerCase().replace(/\s+/g, '_');

function TimezoneCombobox({ id, value, onChange, describedBy, className = '' }: TimezoneComboboxProps) {
  const { open, setOpen, query, setQuery, highlight, setHighlight, rootRef, listRef, listId, close, onKeyDown } = useComboboxNav();

  const zones = useMemo(() => listTimezones(), []);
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
        aria-expanded={open}
        aria-autocomplete="list"
        aria-controls={open ? listId : undefined}
        aria-activedescendant={open && options[highlight] ? `${listId}-${highlight}` : undefined}
        aria-describedby={describedBy}
        value={open ? query : value}
        placeholder="Type a timezone"
        onFocus={() => setOpen(true)}
        onClick={() => setOpen(true)}
        onChange={(e) => {
          setOpen(true);
          setQuery(e.target.value);
        }}
        onKeyDown={(e) => onKeyDown(e, {
          count: options.length,
          homeEnd: true,
          onEnter: (h) => { if (options[h]) commit(options[h]); },
        })}
        className={`${inputBase} w-full`}
      />
      {open && (
        <ul
          ref={listRef}
          id={listId}
          role="listbox"
          className="absolute z-20 mt-1 w-full max-h-72 overflow-y-auto rounded-lg border border-border bg-card shadow-lg"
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
              className={`flex items-center px-3 py-1.5 pointer-coarse:min-h-11 cursor-pointer text-sm break-all ${
                i === highlight ? 'bg-secondary text-secondary-foreground' : 'text-foreground'
              } ${zone === value ? 'font-medium' : ''}`}
            >
              {zone}
            </li>
          ))}
          {options.length === 0 && (
            <li className="px-3 py-2 text-sm text-muted-foreground">No matches</li>
          )}
        </ul>
      )}
    </div>
  );
}

export default TimezoneCombobox;
