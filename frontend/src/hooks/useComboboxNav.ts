import { useEffect, useId, useRef, useState } from 'react';
import { useOutsideClick } from './useOutsideClick';

interface KeyOptions {
  count: number;
  onEnter: (highlight: number) => void;
  // Not every combobox supports Home/End jumps.
  homeEnd?: boolean;
}

/** Open/query/highlight state, outside-click close, scroll-into-view and list keyboard navigation. */
export function useComboboxNav() {
  const listId = useId();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [highlight, setHighlight] = useState(0);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const listRef = useRef<HTMLUListElement | null>(null);

  const close = () => {
    setOpen(false);
    setQuery('');
  };

  useOutsideClick(rootRef, open, close, { touch: false });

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
  }, [highlight, open, query]);

  const onKeyDown = (e: React.KeyboardEvent<HTMLInputElement>, { count, onEnter, homeEnd = false }: KeyOptions) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      setOpen(true);
      if (count === 0) return;
      const step = e.key === 'ArrowDown' ? 1 : -1;
      setHighlight((h) => (h + step + count) % count);
    } else if (homeEnd && open && e.key === 'Home') {
      e.preventDefault();
      setHighlight(0);
    } else if (homeEnd && open && e.key === 'End') {
      e.preventDefault();
      setHighlight(Math.max(0, count - 1));
    } else if (e.key === 'Enter' && open) {
      e.preventDefault();
      onEnter(highlight);
    } else if (e.key === 'Escape' || e.key === 'Tab') {
      close();
    }
  };

  return { open, setOpen, query, setQuery, highlight, setHighlight, rootRef, listRef, listId, close, onKeyDown };
}
