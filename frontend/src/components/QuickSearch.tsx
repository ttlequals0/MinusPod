import { useEffect, useRef } from 'react';
import { useNavigate, Link } from 'react-router';
import { modalBackdrop, modalPanel, useEscape, useFocusTrap } from './Modal';
import { btnBase, btnSecondary } from './buttonStyles';
import { focusRing } from './fieldStyles';
import CloseButton from './CloseButton';
import SearchResults from './SearchResults';
import type { SearchResultRow } from './SearchResults';
import { useUnifiedSearch } from '../hooks/useUnifiedSearch';

interface Props {
  // Character that opened the palette, so the first keystroke is not lost.
  // null means the palette is closed.
  seed: string | null;
  onClose: () => void;
}

const EDITABLE = 'input,textarea,select,[contenteditable="true"]';

// Global search uses a modifier so ordinary typing keeps its native behavior.
export function useQuickSearchHotkey(onOpen: (seed: string) => void) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.isComposing || e.defaultPrevented || e.repeat || e.altKey) return;
      const palette = (e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k';
      if (!palette) return;
      const target = e.target as HTMLElement | null;
      if (target?.closest(EDITABLE) || document.querySelector('[role="dialog"]')) return;
      e.preventDefault();
      onOpen('');
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onOpen]);
}

function Palette({ seed, onClose }: { seed: string; onClose: () => void }) {
  const panelRef = useRef<HTMLDivElement>(null);
  const navigate = useNavigate();
  const { query, setQuery, debounced, ready, rows, current, setActive, onKeyDown, loading, isError, refetch } = useUnifiedSearch(seed);

  useEscape(onClose, true, panelRef);
  useFocusTrap(panelRef);

  const go = (row: SearchResultRow) => { onClose(); navigate(row.to); };

  return (
    <div className={`${modalBackdrop} items-start pt-[12vh]`} onMouseDown={onClose}>
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-label="Quick search"
        data-split
        className={`${modalPanel} w-full max-w-xl ${focusRing}`}
        onMouseDown={(e) => e.stopPropagation()}
      >
        <div className="shrink-0 relative flex items-center border-b border-border pr-2">
          <svg className="pointer-events-none absolute left-4 top-1/2 h-5 w-5 -translate-y-1/2 text-muted-foreground" fill="none" viewBox="0 0 24 24" stroke="currentColor" aria-hidden="true">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z" />
          </svg>
          <input
            role="combobox"
            aria-label="Search shows, episodes and transcripts"
            aria-expanded={rows.length > 0}
            aria-controls="quick-search-results"
            aria-activedescendant={rows[current]?.key}
            aria-autocomplete="list"
            autoComplete="off"
            spellCheck={false}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => onKeyDown(e, go)}
            placeholder="Search shows, episodes and transcripts"
            className="h-auto min-w-0 flex-1 bg-transparent py-3 pl-12 pr-2 text-base text-foreground placeholder:text-muted-foreground outline-hidden"
          />
          <CloseButton onClick={onClose} label="Close search" />
        </div>
        <ul id="quick-search-results" role="listbox" aria-label="Results" className="min-h-0 flex-1 max-h-[50vh] overflow-y-auto py-1">
          <SearchResults rows={rows} activeIndex={current} onHover={setActive} onSelect={go} ready={ready} loading={loading} failed={isError} />
        </ul>
        {isError && (
          <div className="shrink-0 px-4 pb-3">
            <button type="button" className={`${btnBase} ${btnSecondary}`} onClick={() => void refetch()}>Retry search</button>
          </div>
        )}
        <div className="shrink-0 border-t border-border bg-secondary/50 px-4 py-2 text-sm">
          <Link
            to={ready ? `/search?q=${encodeURIComponent(debounced)}` : '/search'}
            onClick={onClose}
            className={`text-primary hover:underline rounded ${focusRing}`}
          >
            {ready ? 'Advanced search' : 'Open full search'}
          </Link>
        </div>
      </div>
    </div>
  );
}

// Mounting the palette only while open scopes its state and focus trap to one session.
function QuickSearch({ seed, onClose }: Props) {
  if (seed === null) return null;
  return <Palette seed={seed} onClose={onClose} />;
}

export default QuickSearch;
