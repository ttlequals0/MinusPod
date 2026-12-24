import { useMemo } from 'react';
import { WHISPER_LANGUAGES, labelForLanguage } from '../utils/whisperLanguages';
import { useComboboxNav } from '../hooks/useComboboxNav';
import { inputBase } from './fieldStyles';

interface LanguageComboboxProps {
  id?: string;
  value: string;
  onChange: (code: string) => void;
  className?: string;
}

interface Option {
  code: string;
  label: string;
  sub?: string;
}

const PINNED: Option[] = [
  { code: 'en', label: 'English', sub: 'default' },
  { code: 'auto', label: 'Auto-detect', sub: 'multilingual' },
];

const CUSTOM_CODE = /^[a-z]{2,3}(-[a-z0-9]{2,4})?$/i;

function normalize(s: string) {
  return s.trim().toLowerCase();
}

const ALL_OPTIONS: Option[] = [
  ...PINNED,
  ...WHISPER_LANGUAGES
    .filter((l) => l.code !== 'en')
    .map<Option>((l) => ({ code: l.code, label: l.name, sub: l.code })),
];

function LanguageCombobox({ id, value, onChange, className = '' }: LanguageComboboxProps) {
  const normalizedValue = (value || 'en').toLowerCase();
  const selectedIndex = useMemo(() => {
    const idx = ALL_OPTIONS.findIndex((o) => o.code === normalizedValue);
    return idx >= 0 ? idx : 0;
  }, [normalizedValue]);
  const { open, setOpen, query, setQuery, highlight, setHighlight, rootRef, listRef, listId, close, onBlur, onKeyDown } = useComboboxNav(selectedIndex);

  const display = labelForLanguage(value);

  const options: Option[] = useMemo(() => {
    const q = normalize(query);
    if (!q) return ALL_OPTIONS;
    return ALL_OPTIONS.filter(
      (o) => o.code.toLowerCase().includes(q) || o.label.toLowerCase().includes(q),
    );
  }, [query]);

  const canUseCustom = options.length === 0 && CUSTOM_CODE.test(query.trim());

  const commit = (code: string) => {
    onChange(code.toLowerCase());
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
        aria-activedescendant={open && (options[highlight] || canUseCustom) ? `${listId}-${highlight}` : undefined}
        value={open ? query : display}
        placeholder="Type a language or code"
        onFocus={() => setOpen(true)}
        onClick={() => setOpen(true)}
        onBlur={onBlur}
        onChange={(e) => {
          setOpen(true);
          setQuery(e.target.value);
        }}
        onKeyDown={(e) => onKeyDown(e, {
          count: options.length + (canUseCustom ? 1 : 0),
          onEnter: (h) => {
            if (canUseCustom && h === options.length) commit(query.trim());
            else if (options[h]) commit(options[h].code);
          },
        })}
        className={`${inputBase} w-full`}
      />
      {open && (
        <ul
          ref={listRef}
          id={listId}
          role="listbox"
          aria-label="Languages"
          className="absolute z-40 mt-1 w-full max-h-72 overflow-y-auto rounded-lg border border-border bg-card shadow-lg"
        >
          {options.map((opt, i) => {
            const selected = opt.code === normalizedValue;
            const active = i === highlight;
            return (
              <li
                key={opt.code}
                id={`${listId}-${i}`}
                role="option"
                aria-selected={selected}
                onMouseEnter={() => setHighlight(i)}
                onMouseDown={(e) => {
                  e.preventDefault();
                  commit(opt.code);
                }}
                className={`flex items-center justify-between px-3 py-1.5 cursor-pointer text-sm ${
                  active ? 'bg-secondary text-secondary-foreground' : 'text-foreground'
                }`}
              >
                <span className={selected ? 'font-medium' : ''}>{opt.label}</span>
                {opt.sub && <span className="ml-3 text-xs text-muted-foreground">{opt.sub}</span>}
              </li>
            );
          })}
          {canUseCustom && (
            <li
              id={`${listId}-${options.length}`}
              role="option"
              aria-selected={false}
              onMouseEnter={() => setHighlight(options.length)}
              onMouseDown={(e) => {
                e.preventDefault();
                commit(query.trim());
              }}
              className={`flex items-center px-3 py-1.5 cursor-pointer text-sm ${
                highlight === options.length ? 'bg-secondary text-secondary-foreground' : 'text-foreground'
              }`}
            >
              Use "{query.trim()}" as a custom code
            </li>
          )}
          {options.length === 0 && !canUseCustom && (
            <li className="px-3 py-2 text-sm text-muted-foreground">No matches.</li>
          )}
        </ul>
      )}
    </div>
  );
}

export default LanguageCombobox;
