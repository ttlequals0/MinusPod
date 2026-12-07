import type { PatternOverride, ReadinessWarning } from '../api/patterns';
import { PatternExportEditRow } from './PatternExportEditRow';
import { btnBase, btnOutline } from './buttonStyles';

const OVERRIDE_NOTE = 'Edits here apply to this submission only.';

export interface SponsorBase {
  sponsor: string;
  aliases: string[];
}

interface ToggleProps {
  open: boolean;
  disabled: boolean;
  onToggle: () => void;
  className?: string;
}

export function SponsorOverrideToggle({ open, disabled, onToggle, className = '' }: ToggleProps) {
  return (
    <button type="button" className={`${btnBase} ${btnOutline} ${className}`} disabled={disabled} aria-expanded={open} onClick={onToggle}>
      {open ? 'Close edit' : 'Edit sponsor'}
    </button>
  );
}

interface EditorProps {
  patternId: number;
  base: SponsorBase;
  override?: PatternOverride;
  disabled: boolean;
  onChange: (next: PatternOverride | undefined) => void;
}

export function SponsorOverrideEditor({ patternId, base, override, disabled, onChange }: EditorProps) {
  return (
    <fieldset disabled={disabled} className="min-w-0 space-y-1">
      <PatternExportEditRow
        patternId={patternId}
        baseSponsor={base.sponsor}
        baseAliases={base.aliases}
        override={override}
        onChange={onChange}
      />
      <p className="text-xs text-muted-foreground">{OVERRIDE_NOTE}</p>
    </fieldset>
  );
}

// The sponsor override the edit field would build: the base name drops it.
export function sponsorOverride(override: PatternOverride | undefined, base: SponsorBase, sponsor: string): PatternOverride | undefined {
  const next: PatternOverride = { ...override, sponsor: sponsor === base.sponsor ? undefined : sponsor };
  return next.sponsor === undefined && next.sponsor_aliases === undefined ? undefined : next;
}

interface WarningsProps {
  warnings: ReadinessWarning[];
  // Passed only where the sponsor is editable; it applies the suggestion through the normal override edit.
  onUseSuggestion?: (suggestion: string) => void;
  disabled?: boolean;
}

export function ReadinessWarnings({ warnings, onUseSuggestion, disabled = false }: WarningsProps) {
  if (warnings.length === 0) return null;
  return (
    <ul className="text-xs text-warning list-disc pl-5 space-y-1">
      {warnings.map((w) => (
        <li key={w.code}>
          <span className="block">{w.message}</span>
          {onUseSuggestion && w.suggestion && (
            <button type="button" disabled={disabled} onClick={() => onUseSuggestion(w.suggestion!)}
              className={`${btnBase} ${btnOutline} mt-1 max-w-full`}>
              <span className="truncate">Use {w.suggestion}</span>
            </button>
          )}
        </li>
      ))}
    </ul>
  );
}
