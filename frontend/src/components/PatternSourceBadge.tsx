import type { AdPattern } from '../api/patterns';
import { isAdSievePattern, isSponsorBlockPattern } from '../api/patterns';
import { Badge } from './Badge';

type SourcePattern = Pick<AdPattern, 'source' | 'community_id' | 'protected_from_sync'>;

// Static chip: the id and protection are in the title and the detail dialog, so it stays badge-sized on touch.
export function PatternSourceBadge({ pattern }: { pattern: SourcePattern }) {
  if (isAdSievePattern(pattern)) {
    const full = ['AdSieve pattern', pattern.community_id, pattern.protected_from_sync && 'protected'].filter(Boolean).join(' - ');
    return <Badge tone="teal" title={full} className="shrink-0">AdSieve</Badge>;
  }
  if (isSponsorBlockPattern(pattern)) {
    return <Badge tone="blue" title="Learned from SponsorBlock data" className="shrink-0">SponsorBlock</Badge>;
  }
  if (pattern.source === 'imported') {
    return <Badge tone="secondary" title="Imported from a pattern file" className="shrink-0">Imported</Badge>;
  }
  return <Badge tone="neutral" title="Created on this instance" className="shrink-0">Local</Badge>;
}
