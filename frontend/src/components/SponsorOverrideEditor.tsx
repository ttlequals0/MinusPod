import type { PatternOverride } from '../api/patterns';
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

export function ReadinessWarnings({ warnings }: { warnings: { code: string; message: string }[] }) {
  if (warnings.length === 0) return null;
  return (
    <ul className="text-xs text-warning list-disc pl-5">
      {warnings.map((w) => (
        <li key={w.code}>{w.message}</li>
      ))}
    </ul>
  );
}
