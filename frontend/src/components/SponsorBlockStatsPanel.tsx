import { Link } from 'react-router';
import StatTile from './StatTile';
import { TILE_GRID } from './pageStyles';
import { BreakdownList, Group } from './StatsParts';
import type { SponsorBlockStats } from '../api/stats';
import { formatElapsed, plural } from '../utils/format';
import { SB_VOTE_REASON_TEXT } from '../utils/sponsorBlock';
import { segmentCategoryLabel } from '../utils/segmentCategory';

const SETTINGS_LINK = '/settings#youtube';

export function SponsorBlockStatsPanel({ stats }: { stats: SponsorBlockStats }) {
  const { submissions, votes } = stats;
  if (!stats.hasData) {
    return (
      <p className="text-sm text-muted-foreground">
        No YouTube episode has used SponsorBlock yet, so there is nothing to show.{' '}
        <Link to={SETTINGS_LINK} className="text-primary underline underline-offset-2">Open YouTube settings</Link>.
      </p>
    );
  }
  return (
    <div className="space-y-6">
      <Group title="What SponsorBlock did for you">
        <div className={TILE_GRID}>
          <StatTile label="Episodes with marks" value={stats.episodesWithMarks.toLocaleString()} />
          <StatTile label="Segments cut" value={stats.segmentsUsed.toLocaleString()} hint="from SponsorBlock marks" />
          <StatTile label="Time removed" value={formatElapsed(stats.secondsRemoved)} hint="of audio cut" />
        </div>
        {stats.segmentsByCategory.length === 0
          ? <p className="text-sm text-muted-foreground">No SponsorBlock segment has been cut yet.</p>
          : <BreakdownList label="SponsorBlock segments by category" items={stats.segmentsByCategory.map((r) => ({
            key: r.category, label: segmentCategoryLabel(r.category), value: r.segments,
            text: `${plural(r.segments, 'segment')}, ${formatElapsed(r.seconds)}`,
          }))} />}
      </Group>

      <Group title="Lookups">
        <div className={TILE_GRID}>
          <StatTile label="Waiting for marks" value={stats.episodesWaiting.toLocaleString()} />
          <StatTile label="Watching" value={stats.episodesWatching.toLocaleString()} hint="checked on the watch interval" />
          <StatTile label="Gave up" value={stats.episodesExhausted.toLocaleString()} hint="no marks at the watch ceiling" />
        </div>
      </Group>

      <Group title="Sent to SponsorBlock">
        <div className={TILE_GRID}>
          <StatTile label="Segments submitted" value={(submissions.submitted + submissions.duplicate).toLocaleString()}
            hint={submissions.duplicate > 0 ? `${submissions.duplicate} already on SponsorBlock` : 'accepted'} />
          <StatTile label="Submissions failed" value={submissions.failed.toLocaleString()} tone={submissions.failed > 0 ? 'warning' : 'default'} />
          <StatTile label="Votes cast" value={(votes.up + votes.down).toLocaleString()} hint={`${votes.up} up, ${votes.down} down`} />
        </div>
        {votes.failed > 0 && (
          <p className="text-sm text-warning">{plural(votes.failed, 'vote')} could not be sent.</p>
        )}
        {!stats.votingEnabled && stats.voteBlockReason && (
          <p className="text-sm text-muted-foreground">
            {SB_VOTE_REASON_TEXT[stats.voteBlockReason]}{' '}
            <Link to={SETTINGS_LINK} className="text-primary underline underline-offset-2">Open YouTube settings</Link>.
          </p>
        )}
      </Group>
    </div>
  );
}
