import { useEffect, useMemo, useRef, useState } from 'react';
import { useOutsideClick } from '../hooks/useOutsideClick';
import { inputBase } from './fieldStyles';

interface TimezoneComboboxProps {
  id?: string;
  value: string;
  onChange: (zone: string) => void;
  describedBy?: string;
  className?: string;
}

const FALLBACK_ZONES = [
  'UTC', 'America/New_York', 'America/Chicago', 'America/Denver', 'America/Los_Angeles',
  'Europe/London', 'Europe/Paris', 'Asia/Tokyo', 'Australia/Sydney',
];

export function listTimezones(): string[] {
  const intl = Intl as unknown as { supportedValuesOf?: (key: string) => string[] };
  let zones: string[];
  try {
    zones = intl.supportedValuesOf?.('timeZone') ?? [];
  } catch {
    zones = [];
  }
  if (zones.length === 0) return FALLBACK_ZONES;
  return zones.includes('UTC') ? zones : ['UTC', ...zones];
}

const norm = (s: string) => s.trim().toLowerCase().replace(/\s+/g, '_');

function TimezoneCombobox({ id, value, onChange, describedBy, className = '' }: TimezoneComboboxProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [highlight, setHighlight] = useState(0);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const listRef = useRef<HTMLUListElement | null>(null);

  const options = useMemo(() => {
    const zones = listTimezones();
    const q = norm(query);
    return q ? zones.filter((z) => z.toLowerCase().includes(q)) : zones;
  }, [query]);

  useOutsideClick(rootRef, open, () => { setOpen(false); setQuery(''); }, { touch: false });

  const [lastQuery, setLastQuery] = useState(query);
  const [lastOpen, setLastOpen] = useState(open);
  if (query !== lastQuery || open !== lastOpen) {
    setLastQuery(query);
    setLastOpen(open);
    setHighlight(0);
  }

  useEffect(() => {
    if (!open || !listRef.current) return;
    const el = listRef.current.children[highlight] as HTMLElement | undefined;
    el?.scrollIntoView?.({ block: 'nearest' });
  }, [highlight, open]);

  const commit = (zone: string) => {
    onChange(zone);
    setOpen(false);
    setQuery('');
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    const max = options.length;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      setOpen(true);
      if (max === 0) return;
      const step = e.key === 'ArrowDown' ? 1 : -1;
      setHighlight((h) => (h + step + max) % max);
    } else if (e.key === 'Home' && open) {
      e.preventDefault();
      setHighlight(0);
    } else if (e.key === 'End' && open) {
      e.preventDefault();
      setHighlight(Math.max(0, max - 1));
    } else if (e.key === 'Enter') {
      e.preventDefault();
      if (options[highlight]) commit(options[highlight]);
    } else if (e.key === 'Escape' || e.key === 'Tab') {
      setOpen(false);
      setQuery('');
    }
  };

  return (
    <div ref={rootRef} className={`relative ${className}`}>
      <input
        id={id}
        type="text"
        role="combobox"
        aria-expanded={open}
        aria-autocomplete="list"
        aria-controls={id ? `${id}-listbox` : undefined}
        aria-describedby={describedBy}
        value={open ? query : value}
        placeholder="Type a timezone"
        onFocus={() => setOpen(true)}
        onChange={(e) => {
          setOpen(true);
          setQuery(e.target.value);
        }}
        onKeyDown={onKeyDown}
        className={`${inputBase} w-full`}
      />
      {open && (
        <ul
          ref={listRef}
          id={id ? `${id}-listbox` : undefined}
          role="listbox"
          className="absolute z-20 mt-1 w-full max-h-72 overflow-y-auto rounded-lg border border-border bg-card shadow-lg"
        >
          {options.map((zone, i) => (
            <li
              key={zone}
              role="option"
              aria-selected={zone === value}
              onMouseEnter={() => setHighlight(i)}
              onMouseDown={(e) => {
                e.preventDefault();
                commit(zone);
              }}
              className={`px-3 py-1.5 cursor-pointer text-sm ${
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
