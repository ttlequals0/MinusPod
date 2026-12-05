import type { PatternTrust } from '../api/patterns';
import { Badge } from './Badge';
import type { StateItem } from './AdSieveStateBadges';

// The Stale and Unproven state items; 'active' has none because absence of a badge is the default.
export function trustBadgeItem(trust?: PatternTrust): StateItem | null {
  if (trust === 'stale') {
    return { key: 'stale', label: 'Stale', node: (
      <Badge tone="warning" title="Not matched locally in over 90 days and not re-confirmed by AdSieve in over a year">Stale</Badge>
    ) };
  }
  if (trust === 'unproven') {
    return { key: 'unproven', label: 'Unproven', node: (
      <Badge tone="neutral" title="Not yet matched locally; trust builds up as it confirms ads on your feeds">Unproven</Badge>
    ) };
  }
  return null;
}
