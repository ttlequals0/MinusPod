import type { AdPattern } from '../api/patterns';
import { PATTERN_SOURCE_COMMUNITY } from '../api/patterns';
import { Badge } from './Badge';

type SourcePattern = Pick<AdPattern, 'source' | 'community_id' | 'version' | 'protected_from_sync'>;

// Static chip: the id and protection are in the title and the detail dialog, so it stays badge-sized on touch.
export function PatternSourceBadge({ pattern }: { pattern: SourcePattern }) {
  if (pattern.source === PATTERN_SOURCE_COMMUNITY) {
    const label = `AdSieve${pattern.version ? ` v${pattern.version}` : ''}`;
    const full = [label, pattern.community_id, pattern.protected_from_sync && 'protected'].filter(Boolean).join(' - ');
    return <Badge tone="teal" title={full} className="shrink-0">{label}</Badge>;
  }
  if (pattern.source === 'imported') {
    return <Badge tone="secondary" title="Imported from a pattern file" className="shrink-0">Imported</Badge>;
  }
  return <Badge tone="neutral" title="Created on this instance" className="shrink-0">Local</Badge>;
}
