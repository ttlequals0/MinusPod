import { useEffect, useId, useRef, useState } from 'react';
import { useOutsideClick } from './useOutsideClick';

interface KeyOptions {
  count: number;
  onEnter: (highlight: number) => void;
}

export function selectedIndex<T>(options: readonly T[], isSelected: (o: T) => boolean) {
  const idx = options.findIndex(isSelected);
  return idx >= 0 ? idx : 0;
}

/** Open/query/highlight state, outside-click/blur close, scroll-into-view and list keyboard navigation. */
export function useComboboxNav(initialHighlight = 0) {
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

  useOutsideClick(rootRef, open, close, { touch: true });

  const [lastQuery, setLastQuery] = useState(query);
  const [lastOpen, setLastOpen] = useState(open);
  if (open !== lastOpen) {
    setLastOpen(open);
    setLastQuery(query);
    setHighlight(open && query === '' ? Math.max(0, initialHighlight) : 0);
  } else if (query !== lastQuery) {
    setLastQuery(query);
    setHighlight(0);
  }

  const scrolledRef = useRef<Element | null>(null);
  useEffect(() => {
    if (!open || !listRef.current) {
      scrolledRef.current = null;
      return;
    }
    const el = listRef.current.children[highlight] as HTMLElement | undefined;
    if (el === scrolledRef.current) return;
    scrolledRef.current = el ?? null;
    el?.scrollIntoView?.({ block: 'nearest' });
  }, [highlight, open, query]);

  const onBlur = (e: React.FocusEvent<HTMLElement>) => {
    if (!rootRef.current?.contains(e.relatedTarget as Node | null)) close();
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLInputElement>, { count, onEnter }: KeyOptions) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      setOpen(true);
      if (count === 0) return;
      const step = e.key === 'ArrowDown' ? 1 : -1;
      setHighlight((h) => (h + step + count) % count);
    } else if (open && e.key === 'Home') {
      e.preventDefault();
      setHighlight(0);
    } else if (open && e.key === 'End') {
      e.preventDefault();
      setHighlight(Math.max(0, count - 1));
    } else if (e.key === 'Enter' && open) {
      e.preventDefault();
      onEnter(highlight);
    } else if (e.key === 'Escape' || e.key === 'Tab') {
      close();
    }
  };

  return { open, setOpen, query, setQuery, highlight, setHighlight, rootRef, listRef, listId, close, onBlur, onKeyDown };
}
