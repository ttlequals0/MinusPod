import { Link } from 'react-router';
import { Feed } from '../api/types';
import { DORMANT_TITLE, feedDisplayTitle, feedHasUpstream } from '../utils/feedTitle';
import { followerLabel, formatDate } from '../utils/format';
import Artwork from './Artwork';
import FeedArtworkLink from './FeedArtworkLink';
import { feedArtworkSrc } from '../utils/artworkUrl';
import CopyButton from './CopyButton';
import RemoteFeedQrButton from './RemoteFeedQrButton';
import FeedStatusSummary from './FeedStatusSummary';
import FeedTypeBadge from './FeedTypeBadge';
import PodpingBadge from './PodpingBadge';
import { FeedRefreshMenu, FeedDeleteButton } from './FeedRowActions';
import { focusRing } from './fieldStyles';
import { cardTitle, cardPad } from './pageStyles';

interface FeedCardProps {
  feed: Feed;
  onRefresh: (slug: string, options?: { force?: boolean }) => void;
  onDelete: (slug: string) => void;
  isRefreshing?: boolean;
}

function FeedCard({ feed, onRefresh, onDelete, isRefreshing }: FeedCardProps) {
  const followers = followerLabel(feed.followerCount);
  const artworkUrl = feedArtworkSrc(feed.slug, feed.artworkUrl);
  const hasUpstream = feedHasUpstream(feed);
  const total = feed.episodeCount;
  const processed = Math.min(total, feed.statusCounts?.completed ?? feed.processedCount ?? 0);
  const percent = total > 0 ? (processed / total) * 100 : 0;

  return (
    <div className="bg-card rounded-lg border border-border h-full flex flex-col">
      <div className="flex flex-1">
        <FeedArtworkLink
          slug={feed.slug}
          className="block w-20 h-20 min-[600px]:max-md:w-16 min-[600px]:max-md:h-16 md:w-24 md:h-24 shrink-0 overflow-hidden rounded-tl-lg cursor-pointer"
        >
          <Artwork
            src={artworkUrl}
            alt={feed.title}
            className="w-full h-full object-cover"
          />
        </FeedArtworkLink>
        <div className={`flex-1 ${cardPad} min-w-0 flex flex-col`}>
          <div className="flex items-center gap-2 min-w-0">
            <Link
              to={`/feeds/${feed.slug}`}
              className={`${cardTitle} hover:text-primary truncate block ${focusRing}`}
            >
              {feedDisplayTitle(feed)}
            </Link>
            <FeedTypeBadge feedType={feed.feedType} />
          </div>
          <p className="text-sm text-muted-foreground mt-1">
            {feed.episodeCount} episodes
            {followers && (
              <span className="ml-2">{followers}</span>
            )}
            {(feed.awaitingApprovalCount ?? 0) > 0 && (
              <span className="ml-2 text-warning">{feed.awaitingApprovalCount} awaiting approval</span>
            )}
          </p>
          {/* Every slot below always renders so cards share one height. */}
          <p className="text-xs text-muted-foreground mt-1 truncate">
            {feed.lastRefreshed ? `Updated ${formatDate(feed.lastRefreshed)}` : 'Not refreshed yet'}
            {feed.dormant && (
              <span className="text-foreground ml-2" title={DORMANT_TITLE}>
                Dormant
              </span>
            )}
          </p>
          {hasUpstream && feed.lastRefreshError && <details className="text-xs text-warning mt-1">
            <summary className="cursor-pointer">Refresh failed</summary>
            <p className="break-words mt-1">{feed.lastRefreshError}</p>
          </details>}
          <div className="h-4 mt-1">
            <PodpingBadge
              coverage={feed.podpingCoverage}
              lastPodpingAt={feed.lastPodpingAt}
              compact
              className="text-xs block truncate"
            />
          </div>
          {/* Two chip rows (20px each + 4px gap) so wrapping never shifts the lines below in a grid row. */}
          <div className="mt-2 min-h-[1.375rem] min-[600px]:min-h-[2.75rem]">
            <FeedStatusSummary counts={feed.statusCounts} />
          </div>
          <div className="mt-auto pt-2">
            <p className="text-xs text-muted-foreground">{processed} of {total} processed</p>
            <div
              role="progressbar"
              aria-label="Episodes processed"
              aria-valuemin={0}
              aria-valuemax={Math.max(total, 1)}
              aria-valuenow={processed}
              className="h-1.5 rounded-full bg-secondary overflow-hidden mt-1"
            >
              <div className="h-full bg-primary" style={{ width: `${percent}%` }} />
            </div>
          </div>
        </div>
      </div>
      <div className="px-3 md:px-4 py-3 bg-secondary/50 border-t border-border rounded-b-lg flex justify-between items-center gap-1.5 md:gap-2">
        <div className="flex items-center gap-1.5 md:gap-2">
          <CopyButton
            text={feed.feedUrl}
            remoteText={feed.remoteFeedUrl}
            className={feed.remoteFeedUrl && hasUpstream ? 'h-8 px-1 md:px-2' : 'h-8 px-2'}
            labelClassName={feed.remoteFeedUrl && hasUpstream ? 'max-md:sr-only' : undefined}
          />
          <RemoteFeedQrButton feed={feed} className="h-8 w-8" />
        </div>
        <div className="flex gap-1.5 md:gap-2">
          {hasUpstream && (
            <FeedRefreshMenu slug={feed.slug} onRefresh={onRefresh} isRefreshing={isRefreshing} />
          )}
          <FeedDeleteButton
            slug={feed.slug}
            onDelete={onDelete}
            iconClassName="w-4 h-4 md:hidden"
            labelClassName="hidden md:inline"
          />
        </div>
      </div>
    </div>
  );
}

export default FeedCard;
