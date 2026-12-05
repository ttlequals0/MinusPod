import type { PatternOverride } from '../api/patterns';
import { inputBase } from './fieldStyles';

interface Props {
  patternId: number;
  baseSponsor: string;
  baseAliases: string[];
  override?: PatternOverride;
  className?: string;
  onChange: (next: PatternOverride | undefined) => void;
}

function chips(value: string): string[] {
  return value
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);
}

export function PatternExportEditRow({
  patternId,
  baseSponsor,
  baseAliases,
  override,
  className = '',
  onChange,
}: Props) {
  const sponsor = override?.sponsor ?? baseSponsor;
  const aliases = override?.sponsor_aliases ?? baseAliases;

  function update(next: Partial<PatternOverride>) {
    const merged: PatternOverride = {
      sponsor: override?.sponsor ?? undefined,
      sponsor_aliases: override?.sponsor_aliases ?? undefined,
      ...next,
    };
    // Sort before comparison so reordering aliases (with no
    // semantic change) does not light the "override" badge.
    const sameList = (a: string[] | undefined, b: string[]) =>
      a === undefined || JSON.stringify([...a].sort()) === JSON.stringify([...b].sort());
    // The backend treats an empty / whitespace-only sponsor override as
    // "no override" and falls back to the DB name. Mirror that here so the
    // UI badge does not lie when the contributor clears the field.
    const trimmedSponsor = (merged.sponsor ?? '').trim();
    const sameSponsor =
      merged.sponsor === undefined ||
      trimmedSponsor === '' ||
      merged.sponsor === baseSponsor;
    const same = sameSponsor && sameList(merged.sponsor_aliases, baseAliases);
    onChange(same ? undefined : merged);
  }

  const inputClass =
    `flex-1 min-w-0 ${inputBase}`;

  return (
    <div className={`${className} p-3 rounded border border-border bg-muted/30 space-y-2 text-xs`}>
      <div className="flex flex-col sm:flex-row sm:items-center gap-2">
        <label
          className="w-24 shrink-0 text-muted-foreground"
          htmlFor={`sponsor-${patternId}`}
        >
          Sponsor
        </label>
        <input
          id={`sponsor-${patternId}`}
          type="text"
          className={inputClass}
          value={sponsor}
          onChange={(e) => update({ sponsor: e.target.value })}
        />
      </div>
      <div className="flex flex-col sm:flex-row sm:items-center gap-2">
        <label
          className="w-24 shrink-0 text-muted-foreground"
          htmlFor={`aliases-${patternId}`}
        >
          Aliases
        </label>
        <input
          id={`aliases-${patternId}`}
          type="text"
          placeholder="comma-separated"
          className={inputClass}
          value={aliases.join(', ')}
          onChange={(e) => update({ sponsor_aliases: chips(e.target.value) })}
        />
      </div>
    </div>
  );
}
