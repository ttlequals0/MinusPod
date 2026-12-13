import { Badge } from './Badge';

// Shown while no run is in flight: a queued or processing episode already says so in its status badge.
export function showAudioRemoved(episode: { audioRemoved?: boolean; jobState?: string }): boolean {
  return !!episode.audioRemoved && (episode.jobState === undefined || episode.jobState === 'idle');
}

// Sits after the status badge of an episode whose processed audio was purged.
export default function AudioRemovedBadge({ className }: { className?: string }) {
  return (
    <Badge tone="pink" title="The processed audio was removed by retention or Delete" className={className}>
      Audio removed
    </Badge>
  );
}

// Quiet reason line for the episode page; a local feed has no publisher to fetch from, so it names only the action.
export function AudioRemovedNote({ local, actionLabel }: { local: boolean; actionLabel: string }) {
  return (
    <p role="note" className="mt-4 pt-4 text-sm text-muted-foreground">
      The processed audio was removed.{' '}
      {local
        ? `Use ${actionLabel} to process it again.`
        : `It is processed again when a podcast app requests it, or use ${actionLabel}.`}
    </p>
  );
}
