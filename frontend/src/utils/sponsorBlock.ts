import type { Episode, SbVoteBlockReason } from '../api/types';

export const SB_VOTE_REASON_TEXT: Record<SbVoteBlockReason, string> = {
  disabled: 'SponsorBlock voting is off. Turn it on in Settings under YouTube.',
  no_user_id: 'Save a SponsorBlock user ID in Settings under YouTube first.',
};

function relativeTime(iso: string | null, now: number): string {
  const ms = iso ? Date.parse(iso) - now : 0;
  const minutes = Math.round(ms / 60000);
  if (!(minutes > 0)) return 'now';
  if (minutes < 60) return `in ${minutes} min`;
  const hours = Math.round(minutes / 60);
  if (hours < 48) return `in ${hours} h`;
  return `in ${Math.round(hours / 24)} days`;
}

export function sponsorBlockSubmitLabel(sb: Episode['sponsorBlock'] | undefined): string | null {
  const subs = sb?.submissions;
  if (!subs || subs.length === 0) return null;
  const n = (c: number) => `${c} segment${c === 1 ? '' : 's'}`;
  const count = (s: string) => subs.filter((x) => x.status === s).length;
  const failed = subs.find((x) => ['rejected', 'rate_limited', 'error'].includes(x.status));
  if (failed) return `SponsorBlock submission ${failed.status.replace('_', ' ')}${failed.detail ? `: ${failed.detail}` : ''}`;
  if (count('submitted')) return `Submitted to SponsorBlock: ${n(count('submitted'))}`;
  return `Already on SponsorBlock: ${n(count('duplicate'))}`;
}

type SponsorBlockInfo = NonNullable<Episode['sponsorBlock']>;

export function sponsorBlockLabel(
  sb: Pick<SponsorBlockInfo, 'state' | 'attempts' | 'nextCheckAt' | 'segmentCount' | 'note' | 'lastError'> | null | undefined,
  probeAttempts?: number,
  now: number = Date.now(),
): string | null {
  if (!sb || !sb.state) return null;
  const flags = sb.note?.split(',') ?? [];
  let label: string;
  switch (sb.state) {
    case 'waiting':
    case 'probing':
      if (sb.nextCheckAt == null) {
        label = 'Waiting for SponsorBlock, queued';
        break;
      }
      label = `Waiting for SponsorBlock, attempt ${sb.attempts}${probeAttempts != null ? ` of ${probeAttempts}` : ''}, next check ${relativeTime(sb.nextCheckAt, now)}`;
      break;
    case 'watching':
      label = `Watching SponsorBlock, next check ${relativeTime(sb.nextCheckAt, now)}`;
      break;
    case 'done':
      label = `SponsorBlock: ${sb.segmentCount} segment${sb.segmentCount === 1 ? '' : 's'}`;
      if (sb.nextCheckAt) label += `, next re-check ${relativeTime(sb.nextCheckAt, now)}`;
      break;
    case 'exhausted':
      if (flags.includes('passthrough')) return null;
      if (flags.includes('early_patterns')) return 'No SponsorBlock marks, served with known ads cut';
      if (flags.includes('no_captions')) return 'No marks and no captions, served unmodified';
      if (flags.includes('no_marks')) return 'No SponsorBlock marks, served unmodified';
      if (flags.includes('lookup_failed')) return 'SponsorBlock lookup failed at the watch ceiling, served unmodified';
      label = 'SponsorBlock timed out, processed with LLM';
      break;
    case 'llm':
      label = 'No SponsorBlock marks, processed with LLM';
      break;
    default:
      return null;
  }
  if (flags.includes('early_patterns')) label += ', known ads already cut';
  if (flags.includes('full')) label += ', marked whole video as sponsored';
  if (flags.includes('no_captions')) label += ', no captions (transcription off)';
  if (sb.lastError) label += ', last check failed';
  return label;
}
