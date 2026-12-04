import { useRef } from 'react';
import type { PatternOverride, SubmissionBody } from '../api/patterns';
import { PatternExportEditRow } from './PatternExportEditRow';
import { btnBase, btnOutline } from './buttonStyles';

export const MISSING_TAG_HELP = 'A tag names the podcast genre (such as business) or sponsor industry (such as vpn) a sponsor fits. Pick one with Edit sponsor and tags, or on the Sponsors tab.';
const OVERRIDE_NOTE = 'Edits here apply to this submission only. Tags saved on the sponsor, on the Sponsors tab, apply to every pattern of that sponsor.';

export interface SponsorBase {
  sponsor: string;
  aliases: string[];
  tags: string[];
}

// The sponsor, aliases and tags a pattern ships before any edit, read from a check made with no override.
export function useSponsorBases() {
  const bases = useRef(new Map<number, SponsorBase>());
  return {
    remember(id: number, body: SubmissionBody, overridden: boolean) {
      if (overridden) return;
      bases.current.set(id, { sponsor: body.sponsor ?? '', aliases: body.sponsor_aliases ?? [], tags: body.sponsor_tags ?? [] });
    },
    get: (id: number) => bases.current.get(id),
  };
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
        flush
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
