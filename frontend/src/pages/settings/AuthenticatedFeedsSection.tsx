import { useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { RefreshCw } from 'lucide-react';
import CollapsibleSection from '../../components/CollapsibleSection';
import ToggleSwitch from '../../components/ToggleSwitch';
import CopyButton from '../../components/CopyButton';
import SubscriberKeysPanel from '../../components/SubscriberKeysPanel';
import AllSubscriberKeys from './AllSubscriberKeys';
import DownloadHistorySettings from './DownloadHistorySettings';
import FeedAddressSettings from './FeedAddressSettings';
import { feedDisplayTitle } from '../../utils/feedTitle';
import { sortFeeds } from '../../utils/feedSort';
import { getSettings, updateSettings, regenerateFeedKey } from '../../api/settings';
import { feedsQueryOptions, regenerateAllFeeds } from '../../api/feeds';
import { getErrorMessage } from '../../api/client';
import { GPODDER_QUERY_KEY, getGpodderSettings } from '../../api/gpodder';
import { ConfirmModal } from '../../components/Modal';
import { btnBase, btnSecondary } from '../../components/buttonStyles';
import { selectBase, labelBase } from '../../components/fieldStyles';
import { subHeading } from '../../components/pageStyles';
import { DemoDisabled } from '../../components/DemoDisabled';

const GPODDER_KEY_WARNING = 'gPodder sync is on. Changing the feed key changes every feed URL, and synced apps will subscribe again and lose their listening state.';

function AuthenticatedFeedsSection() {
  const queryClient = useQueryClient();

  const { data: settings } = useQuery({
    queryKey: ['settings'],
    queryFn: getSettings,
  });

  const enabled = settings?.feedAuthEnabled?.value ?? false;
  const allowPublicProcessing = settings?.allowPublicProcessing?.value ?? true;
  const feedAuthKey = settings?.feedAuthKey ?? null;

  // ['episode'] is invalidated too: cached episode detail carries keyed
  // processedUrl/vtt/chapters URLs that go stale on enable/disable/rotate.
  const invalidateKeyedUrls = () => {
    queryClient.invalidateQueries({ queryKey: ['settings'] });
    queryClient.invalidateQueries({ queryKey: ['feeds'] });
    queryClient.invalidateQueries({ queryKey: ['episode'] });
  };

  const toggleMutation = useMutation({
    mutationFn: (checked: boolean) => updateSettings({ feedAuthEnabled: checked }),
    onSuccess: invalidateKeyedUrls,
  });

  const publicProcessingMutation = useMutation({
    mutationFn: (checked: boolean) => updateSettings({ allowPublicProcessing: checked }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['settings'] }),
  });

  const regenerateKeyMutation = useMutation({
    mutationFn: regenerateFeedKey,
    onSuccess: invalidateKeyedUrls,
  });

  const regenerateFeedsMutation = useMutation({
    mutationFn: regenerateAllFeeds,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['feeds'] });
    },
  });

  const [confirmRegenerate, setConfirmRegenerate] = useState(false);
  const [confirmToggle, setConfirmToggle] = useState<boolean | null>(null);
  const { data: gpodder, isPending: gpodderPending } = useQuery({ queryKey: GPODDER_QUERY_KEY, queryFn: getGpodderSettings, retry: false });
  // Warn while the state is still loading; skip it when the query failed.
  const gpodderOn = gpodderPending || gpodder?.enabled === true;
  const { data: feedsData } = useQuery(feedsQueryOptions);
  const feeds = sortFeeds(feedsData?.feeds ?? [], 'title');
  const [selectedFeed, setSelectedFeed] = useState('');
  const activeFeed = selectedFeed || feeds[0]?.slug || '';

  function handleRegenerateKey() {
    setConfirmRegenerate(true);
  }

  return (
    <CollapsibleSection title="Authenticated feeds" subtitle="Feed address and key in feed URLs" anchorId="authenticated-feeds">
      <div className="space-y-4">
        <FeedAddressSettings />
        <div className="border-t border-border" />
        <div>
          <label className="flex items-center gap-3 cursor-pointer">
            <DemoDisabled>
              <ToggleSwitch
                checked={enabled}
                onChange={(checked) => (gpodderOn ? setConfirmToggle(checked) : toggleMutation.mutate(checked))}
                disabled={toggleMutation.isPending}
                ariaLabel="Require key in feed URLs"
              />
            </DemoDisabled>
            <span className="text-sm font-medium text-foreground">
              Require key in feed URLs
            </span>
          </label>
          <p className="mt-2 text-sm text-muted-foreground">
            Every feed and episode URL carries a private key. Requests without it get 401.
          </p>
          {toggleMutation.isError && (
            <p className="mt-2 text-sm text-destructive">
              {getErrorMessage(toggleMutation.error, 'Could not update setting.')}
            </p>
          )}
        </div>

        {enabled && feedAuthKey && (
          <div className="flex items-center gap-2">
            <div className="flex-1 min-w-0 px-3 py-2 rounded-lg border border-border bg-background font-mono text-sm break-all">
              {feedAuthKey}
            </div>
            <CopyButton text={feedAuthKey} label="Copy key" className="shrink-0 px-2 py-1.5" />
          </div>
        )}

        {enabled && (
          <div className="pt-4 border-t border-border space-y-4">
            <div>
              <DemoDisabled>
                <button
                  type="button"
                  onClick={handleRegenerateKey}
                  disabled={regenerateKeyMutation.isPending}
                  className={`${btnBase} ${btnSecondary}`}
                >
                  {regenerateKeyMutation.isPending ? 'Regenerating key...' : 'Regenerate key'}
                </button>
              </DemoDisabled>
              {regenerateKeyMutation.isSuccess && (
                <p className="mt-2 text-sm text-success">Key regenerated</p>
              )}
              {regenerateKeyMutation.isError && (
                <p className="mt-2 text-sm text-destructive">
                  {getErrorMessage(regenerateKeyMutation.error, 'Could not regenerate key.')}
                </p>
              )}
            </div>

            <div>
              <DemoDisabled>
                <button
                  type="button"
                  onClick={() => regenerateFeedsMutation.mutate()}
                  disabled={regenerateFeedsMutation.isPending}
                  className={`${btnBase} ${btnSecondary}`}
                >
                  <RefreshCw className={`w-4 h-4 ${regenerateFeedsMutation.isPending ? 'animate-spin' : ''}`} />
                  {regenerateFeedsMutation.isPending ? 'Regenerating feeds...' : 'Regenerate feeds'}
                </button>
              </DemoDisabled>
              {regenerateFeedsMutation.isSuccess && regenerateFeedsMutation.data && (
                <p className="mt-2 text-sm text-success">
                  Regenerated {regenerateFeedsMutation.data.feedCount} feed{regenerateFeedsMutation.data.feedCount === 1 ? '' : 's'}
                </p>
              )}
              {regenerateFeedsMutation.isError && (
                <p className="mt-2 text-sm text-destructive">
                  {getErrorMessage(regenerateFeedsMutation.error, 'Could not regenerate feeds.')}
                </p>
              )}
            </div>

            <p className="text-sm text-muted-foreground">
              After enabling or rotating the key, re-add the feeds in your podcast apps or re-import the modified OPML export, which includes the key.
            </p>
          </div>
        )}

        <div className="pt-4 border-t border-border">
          <label className="flex items-center gap-3 cursor-pointer">
            <DemoDisabled>
              <ToggleSwitch
                checked={allowPublicProcessing}
                onChange={(checked) => publicProcessingMutation.mutate(checked)}
                disabled={publicProcessingMutation.isPending}
                ariaLabel="Start processing when an episode is played"
              />
            </DemoDisabled>
            <span className="text-sm font-medium text-foreground">
              Start processing when an episode is played
            </span>
          </label>
          <p className="mt-2 text-sm text-muted-foreground">
            Lets a podcast app start processing by requesting an episode that is not processed yet.
            {enabled && ' No effect while a key is required in feed URLs. A request that carries the key can always start processing.'}
          </p>
          {publicProcessingMutation.isError && (
            <p className="mt-2 text-sm text-destructive">
              {getErrorMessage(publicProcessingMutation.error, 'Could not update setting.')}
            </p>
          )}
        </div>

        <div className="pt-4 border-t border-border">
          <h3 className={`${subHeading} mb-1`}>Subscriber feed URLs</h3>
          <p className="text-sm text-muted-foreground mb-4">Create a separate feed URL for each subscriber. Revoking one URL does not affect other subscribers.</p>
          <AllSubscriberKeys hasFeeds={feeds.length > 0} />
          {feeds.length === 0 ? <p className="mt-4 text-sm text-muted-foreground">Add a feed before creating subscriber keys.</p> : (
            <div className="mt-6 space-y-3">
              <h4 className={subHeading}>Create a subscriber feed</h4>
              <label className={labelBase} htmlFor="subscriberFeed">Feed</label>
              <select id="subscriberFeed" value={activeFeed} onChange={(event) => setSelectedFeed(event.target.value)} className={`${selectBase} w-full`}>
                {feeds.map((feed) => <option key={feed.slug} value={feed.slug}>{feedDisplayTitle(feed)}</option>)}
              </select>
              <SubscriberKeysPanel key={activeFeed} slug={activeFeed} />
            </div>
          )}
        </div>

        <DownloadHistorySettings />
      </div>
      {confirmRegenerate && (
        <ConfirmModal
          title="Regenerate feed key?"
          confirmLabel="Regenerate key"
          busyLabel="Regenerating..."
          pending={regenerateKeyMutation.isPending}
          onCancel={() => setConfirmRegenerate(false)}
          onConfirm={() => { setConfirmRegenerate(false); regenerateKeyMutation.mutate(); }}
        >
          <p>Every subscribed app immediately loses access until it is re-subscribed with the new key.</p>
          {gpodderOn && <p className="mt-2">{GPODDER_KEY_WARNING}</p>}
        </ConfirmModal>
      )}
      {confirmToggle !== null && (
        <ConfirmModal
          title={confirmToggle ? 'Require a key in feed URLs?' : 'Stop requiring a key in feed URLs?'}
          confirmLabel={confirmToggle ? 'Require key' : 'Stop requiring key'}
          busyLabel="Saving..."
          pending={toggleMutation.isPending}
          onCancel={() => setConfirmToggle(null)}
          onConfirm={() => { toggleMutation.mutate(confirmToggle); setConfirmToggle(null); }}
        >
          <p>{GPODDER_KEY_WARNING}</p>
        </ConfirmModal>
      )}
    </CollapsibleSection>
  );
}

export default AuthenticatedFeedsSection;
