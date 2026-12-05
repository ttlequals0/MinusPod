import type { PatternOverride } from '../api/patterns';
import { PatternExportEditRow } from './PatternExportEditRow';
import { btnBase, btnOutline } from './buttonStyles';

const MISSING_TAG_HELP = 'A tag names the podcast genre (such as business) or sponsor industry (such as vpn) a sponsor fits. Pick one with Edit sponsor and tags, or on the Sponsors tab.';
const OVERRIDE_NOTE = 'Edits here apply to this submission only. Tags saved on the sponsor, on the Sponsors tab, apply to every pattern of that sponsor.';

export interface SponsorBase {
  sponsor: string;
  aliases: string[];
  tags: string[];
}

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
  base: SponsorBase;
  override?: PatternOverride;
  disabled: boolean;
  onChange: (next: PatternOverride | undefined) => void;
}

export function SponsorTagsEditor({ patternId, base, override, disabled, onChange }: EditorProps) {
  return (
    <fieldset disabled={disabled} className="min-w-0 space-y-1">
      <PatternExportEditRow
        patternId={patternId}
        baseSponsor={base.sponsor}
        baseAliases={base.aliases}
        baseTags={base.tags}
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
        <li key={w.code}>
          {w.message}
          {w.code === 'missing_tag' && <span className="block text-muted-foreground">{MISSING_TAG_HELP}</span>}
        </li>
      ))}
    </ul>
  );
}
