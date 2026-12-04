import { useId } from 'react';
import { useQuery } from '@tanstack/react-query';
import { getTagVocabulary } from '../api/community';
import { badgeBase, tint } from './badgeStyles';
import { focusRing } from './fieldStyles';

interface Props {
  selected: string[];
  onToggle: (tag: string) => void;
  // Names the group when no visible label sits beside the picker.
  ariaLabel?: string;
  ariaLabelledBy?: string;
  // A cap such as max-h-60 overflow-y-auto for a dialog that must stay short.
  className?: string;
}

interface Group {
  key: string;
  label?: string;
  tags: { tag: string; description?: string }[];
}

const UNKNOWN_TITLE = 'Not in the tag list. AdSieve rejects it. Select it to remove it.';

// The whole tag vocabulary as toggle chips, grouped by what the tag names.
export function TagPicker({ selected, onToggle, ariaLabel, ariaLabelledBy, className = '' }: Props) {
  const idBase = useId();
  const { data: vocab } = useQuery({
    queryKey: ['tagVocabulary'],
    queryFn: getTagVocabulary,
    staleTime: Infinity,
    gcTime: Infinity,
  });
  const known = new Set(vocab?.all_tags ?? []);
  const grouped = new Set<string>();
  const groups: Group[] = [
    { key: 'genre', label: 'Podcast genre', tags: vocab?.podcast_genres ?? [] },
    { key: 'industry', label: 'Sponsor industry', tags: vocab?.sponsor_industries ?? [] },
    { key: 'special', label: 'Special', tags: vocab?.special_tags ?? [] },
  ].filter((g) => g.tags.length > 0);
  groups.forEach((g) => g.tags.forEach((t) => grouped.add(t.tag)));
  const rest = (vocab?.all_tags ?? []).filter((t) => !grouped.has(t));
  if (rest.length > 0) groups.push({ key: 'rest', tags: rest.map((tag) => ({ tag })) });
  // Tags already on the pattern that the list does not hold stay visible so they can be removed.
  const unknown = vocab ? selected.filter((t) => !known.has(t)) : [];
  if (unknown.length > 0) groups.push({ key: 'unknown', label: 'Not in the list', tags: unknown.map((tag) => ({ tag, description: UNKNOWN_TITLE })) });

  return (
    <div role="group" aria-label={ariaLabel} aria-labelledby={ariaLabelledBy} className={`space-y-2 ${className}`}>
      {groups.map((g) => (
        <div key={g.key} role="group" aria-labelledby={g.label ? `${idBase}-${g.key}` : undefined}>
          {g.label && <p id={`${idBase}-${g.key}`} className="mb-1 text-xs text-muted-foreground">{g.label}</p>}
          <div className="flex flex-wrap gap-1.5" data-chip-set>
            {g.tags.map(({ tag, description }) => {
              const on = selected.includes(tag);
              return (
                <button
                  key={tag}
                  type="button"
                  onClick={() => onToggle(tag)}
                  aria-pressed={on}
                  title={description}
                  className={`${badgeBase} border transition-colors ${
                    on ? `${tint.primary} border-primary/40` : `${tint.neutral} border-border hover:bg-accent`
                  } ${focusRing}`}
                >
                  {tag}
                </button>
              );
            })}
          </div>
        </div>
      ))}
    </div>
  );
}
