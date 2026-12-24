import { ReactNode, useRef } from 'react';
import { Link } from 'react-router';
import { Episode } from '../api/types';
import { isFailedStatus, isPassthroughEpisode } from '../utils/episodeStatus';
import { stripHtml } from '../utils/stripHtml';
import { formatDate, formatDurationHoursMinutes } from '../utils/format';
import Artwork from './Artwork';
import { episodeThumbSrc } from '../utils/artworkUrl';
import Checkbox from './Checkbox';
import { isActionBlocked } from '../utils/processingStage';
import { sponsorBlockLabel } from '../utils/sponsorBlock';
import StatusBadge from './StatusBadge';
import AudioRemovedBadge, { showAudioRemoved } from './AudioRemovedBadge';
import { focusRing } from './fieldStyles';
import { badgeBase, tint } from './badgeStyles';

interface EpisodeListProps {
  episodes: Episode[];
  feedSlug: string;
  feedArtworkUrl?: string;
  selectedIds?: Set<string>;
  onToggle?: (id: string, shiftKey: boolean) => void;
  onSelectAll?: (checked: boolean) => void;
  renderActions?: (episode: Episode) => ReactNode;
  // One-offs rows show the channel name under the title.
  showAuthor?: boolean;
}

function EpisodeList({
  episodes, feedSlug, feedArtworkUrl, selectedIds, onToggle, onSelectAll, renderActions, showAuthor,
}: EpisodeListProps) {
  if (episodes.length === 0) {
    return (
      <div className="text-center py-8 text-muted-foreground">
        No episodes yet.
      </div>
    );
  }

  const selectableEpisodes = episodes.filter(ep => !isActionBlocked(ep.jobState, false));
  const allSelected = selectedIds && selectableEpisodes.length > 0 &&
    selectableEpisodes.every(ep => selectedIds.has(ep.id));

  return (
    <div className="space-y-2">
      {onSelectAll && selectedIds && (
        <div className="flex items-center gap-2 pl-3 py-2">
          <Checkbox
            ariaLabel="Select all on page"
            checked={!!allSelected}
            onChange={(checked) => onSelectAll(checked)}
          />
          <span className="text-sm text-muted-foreground">Select all on page</span>
        </div>
      )}
      {episodes.map((episode) => (
        <EpisodeRow
          key={episode.id}
          episode={episode}
          feedSlug={feedSlug}
          feedArtworkUrl={feedArtworkUrl}
          selected={selectedIds?.has(episode.id) ?? false}
          onToggle={onToggle}
          renderActions={renderActions}
          showAuthor={showAuthor}
        />
      ))}
    </div>
  );
}

function EpisodeRow({
  episode,
  feedSlug,
  feedArtworkUrl,
  selected,
  onToggle,
  renderActions,
  showAuthor,
}: {
  episode: Episode;
  feedSlug: string;
  feedArtworkUrl?: string;
  selected: boolean;
  onToggle?: (id: string, shiftKey: boolean) => void;
  // Optional per-row control (e.g. a process/reprocess menu) rendered outside
  // the episode Link so it never nests an interactive element inside an <a>.
  renderActions?: (episode: Episode) => ReactNode;
  showAuthor?: boolean;
}) {
  // Rows of the recents feed belong to another feed; link there.
  const rowSlug = episode.feedSlug ?? feedSlug;
  const shiftRef = useRef(false);

  const canSelect = !isActionBlocked(episode.jobState, false);
  const failureReason =
    isFailedStatus(episode.status) && episode.error ? episode.error : undefined;
  const sbLabel = sponsorBlockLabel(episode.sponsorBlock);
  const filterRules = [
    episode.titleSkipped && 'title',
    episode.descriptionSkipped && 'description',
    episode.durationSkipped && 'duration',
  ].filter(Boolean);
  const filterList = filterRules.length > 1
    ? `${filterRules.slice(0, -1).join(', ')} and ${filterRules[filterRules.length - 1]}`
    : filterRules[0];

  return (
    <div className="relative flex sm:items-stretch bg-card rounded-lg border border-border hover:border-primary/50 transition-colors">
      {onToggle && canSelect && (
        // 44x44 tap zone (iOS HIG minimum); Checkbox overlays its input across the full box.
        <div
          onClickCapture={(e) => { if (e.detail > 0 || e.shiftKey) shiftRef.current = e.shiftKey; }}
          onKeyDownCapture={(e) => { if (e.key === ' ') shiftRef.current = e.shiftKey; }}
          onClick={(e) => { e.stopPropagation(); }}
          onTouchEnd={(e) => { e.stopPropagation(); }}
          className="absolute top-0 left-0 z-10 h-11 w-11 flex items-center justify-center"
        >
          <Checkbox
            id={`select-${episode.id}`}
            className="h-full w-full justify-center"
            ariaLabel={selected ? `Deselect ${episode.title}` : `Select ${episode.title}`}
            checked={selected}
            onChange={() => {
              const shift = shiftRef.current;
              shiftRef.current = false;
              onToggle(episode.id, shift);
            }}
          />
        </div>
      )}
      <Link
        to={`/feeds/${rowSlug}/episodes/${episode.id}`}
        className={`sm:flex-1 min-w-0 flex gap-3 p-4 ${onToggle ? 'pl-12' : ''} ${renderActions ? 'max-sm:pr-14' : ''} ${focusRing}`}
      >
        <Artwork
          // A recents row falls back to its source feed's cover, not this feed's.
          src={episodeThumbSrc(rowSlug, episode.id, episode.artworkThumbUrl, episode.artworkUrl, episode.feedSlug ? undefined : feedArtworkUrl)}
          alt=""
          loading="lazy"
          className="w-11 h-11 sm:w-16 sm:h-16 shrink-0 object-cover rounded-md"
        />
        <div className="flex-1 min-w-0">
          <h3 className="font-medium text-foreground line-clamp-2 sm:truncate">{episode.title}</h3>
          {sbLabel && <p className="text-xs text-muted-foreground">{sbLabel}</p>}
          {showAuthor && episode.author && (
            <p className="text-xs text-muted-foreground truncate">{episode.author}</p>
          )}
          {episode.feedTitle && (
            <p className="text-xs text-muted-foreground truncate">{episode.feedTitle}</p>
          )}
          {/* Fixed description and badge slots keep rows aligned; the meta
              line wraps on a narrow phone rather than clipping. */}
          <p className="text-sm text-muted-foreground mt-1 line-clamp-2 sm:min-h-10">
            {episode.description ? stripHtml(episode.description, { collapse: true }) : ''}
          </p>
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 mt-2 min-h-6 text-sm text-muted-foreground">
            <span className="whitespace-nowrap">{formatDate(episode.published)}</span>
            {episode.duration && (
              <>
                <span aria-hidden="true">·</span>
                <span className="whitespace-nowrap">{formatDurationHoursMinutes(episode.duration)}</span>
              </>
            )}
            {episode.ad_count !== undefined && episode.ad_count > 0 && (
              <>
                <span aria-hidden="true">·</span>
                <span className="whitespace-nowrap">{episode.ad_count} ads detected</span>
              </>
            )}
            {episode.pendingReviewCount !== undefined && episode.pendingReviewCount > 0 && (
              <span className={`${badgeBase} ${tint.warning}`}>
                {episode.pendingReviewCount} held
              </span>
            )}
            {episode.awaitingApproval && (
              <span className={`${badgeBase} ${tint.warning}`}>
                awaiting approval
              </span>
            )}
            {isPassthroughEpisode(episode) && (
              <span
                className={`${badgeBase} ${tint.neutral}`}
                title="Served unmodified; ad processing is skipped for this episode"
              >
                Pass-through
              </span>
            )}
            {filterRules.length > 0 && (
              <span
                className={`${badgeBase} ${tint.neutral}`}
                title={`Matches this feed's ${filterList} filter, so automatic processing skips it`}
              >
                Filtered
              </span>
            )}
            <StatusBadge
              status={episode.status}
              jobState={episode.jobState}
              className={failureReason ? 'cursor-help' : undefined}
              title={failureReason}
            />
            {showAudioRemoved(episode) && <AudioRemovedBadge />}
          </div>
        </div>
      </Link>
      {renderActions && (
        <div className="absolute right-1 top-1 flex items-center sm:static sm:pr-4 sm:shrink-0">
          {renderActions(episode)}
        </div>
      )}
    </div>
  );
}

export { EpisodeRow };
export default EpisodeList;
