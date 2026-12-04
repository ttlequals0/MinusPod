import type { PatternOverride } from '../api/patterns';
import { PatternExportEditRow } from './PatternExportEditRow';
import { btnBase, btnOutline } from './buttonStyles';

export const MISSING_TAG_HELP = 'A tag names the podcast genre (such as business) or sponsor industry (such as vpn) a sponsor fits. Add one with Edit sponsor and tags, or on the Sponsors tab.';
const OVERRIDE_NOTE = 'Edits here apply to this submission only. The sponsor on the Sponsors tab is not changed.';

interface ToggleProps {
  open: boolean;
  disabled: boolean;
  onToggle: () => void;
  className?: string;
}

export function SponsorTagsToggle({ open, disabled, onToggle, className = '' }: ToggleProps) {
  return (
    <button type="button" className={`${btnBase} ${btnOutline} ${className}`} disabled={disabled} aria-expanded={open} onClick={onToggle}>
      {open ? 'Close edit' : 'Edit sponsor and tags'}
    </button>
  );
}

interface EditorProps {
  patternId: number;
  baseSponsor: string;
  override?: PatternOverride;
  disabled: boolean;
  onChange: (next: PatternOverride | undefined) => void;
}

export function SponsorTagsEditor({ patternId, baseSponsor, override, disabled, onChange }: EditorProps) {
  return (
    <fieldset disabled={disabled}>
      <PatternExportEditRow
        patternId={patternId}
        baseSponsor={baseSponsor}
        baseAliases={[]}
        baseTags={[]}
        override={override}
        onChange={onChange}
      />
      <p className="text-xs text-muted-foreground sm:ml-6">{OVERRIDE_NOTE}</p>
    </fieldset>
  );
}

export function ReadinessWarnings({ warnings }: { warnings: { code: string; message: string }[] }) {
  if (warnings.length === 0) return null;
  return (
    <ul className="text-xs text-warning list-disc pl-5">
      {warnings.map((w) => (
        <li key={w.code}>
          {w.message}
          {w.code === 'missing_tag' && <span className="block text-muted-foreground">{MISSING_TAG_HELP}</span>}
        </li>
      ))}
    </ul>
  );
}
