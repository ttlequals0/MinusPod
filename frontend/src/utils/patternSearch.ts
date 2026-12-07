import type { AdPattern } from '../api/patterns';
import { sponsorNameMatch, type SponsorMatch } from './sponsorSearch';

type Searchable = Pick<AdPattern, 'id' | 'sponsor' | 'text_template' | 'network_id' | 'dai_platform' | 'podcast_id'>;

const SPONSOR_RANK: Record<SponsorMatch, number> = { exact: 0, prefix: 1, contains: 2 };

// Rank 0 exact sponsor or id, 1 sponsor prefix, 2 sponsor contains, 3 other field; null when nothing matches.
// The query must already be trimmed, lowercased and non-empty.
export function patternSearchRank(p: Searchable, query: string): number | null {
  if (p.id.toString() === query) return 0;
  const sponsor = p.sponsor ? sponsorNameMatch(p.sponsor, query) : null;
  if (sponsor) return SPONSOR_RANK[sponsor];
  const hit = [p.id.toString(), p.text_template, p.network_id, p.dai_platform, p.podcast_id]
    .some((v) => v?.toLowerCase().includes(query));
  return hit ? 3 : null;
}
