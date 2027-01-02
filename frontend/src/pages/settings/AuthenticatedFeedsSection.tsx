import { useState, type ReactNode } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { RefreshCw } from 'lucide-react';
import CollapsibleSection from '../../components/CollapsibleSection';
import ToggleSwitch from '../../components/ToggleSwitch';
import CopyButton from '../../components/CopyButton';
import SubscriberKeysPanel from '../../components/SubscriberKeysPanel';
import AllSubscriberKeys from './AllSubscriberKeys';
import DownloadHistorySettings from './DownloadHistorySettings';
import FeedAddressSettings from './FeedAddressSettings';
import MediaAddressSettings from './MediaAddressSettings';
import { feedDisplayTitle } from '../../utils/feedTitle';
import { sortFeeds } from '../../utils/feedSort';
import { getSettings, updateSettings, regenerateFeedKey } from '../../api/settings';
import { feedsQueryOptions, regenerateAllFeeds } from '../../api/feeds';
import { getApiErrorCode, getErrorMessage } from '../../api/client';
import { CULVERT_QUERY_KEY } from '../../api/culvert';
import { useCulvertSettings } from '../../hooks/useCulvertSettings';
import { GPODDER_QUERY_KEY, getGpodderSettings } from '../../api/gpodder';
import { ConfirmModal } from '../../components/Modal';
import { btnBase, btnSecondary } from '../../components/buttonStyles';
import { selectBase, labelBase } from '../../components/fieldStyles';
import { subHeading } from '../../components/pageStyles';
import { DemoDisabled } from '../../components/DemoDisabled';

const CULVERT_LOCK_TEXT = 'Culvert needs feed keys, so this stays on while Culvert is on.';

function toggleErrorText(error: unknown): string {
  if (getApiErrorCode(error) === 'feed_auth_required_by_culvert') return CULVERT_LOCK_TEXT;
  return getErrorMessage(error, 'Could not update setting.');
}

const GPODDER_KEY_WARNING = 'gPodder sync is on. Changing the feed key changes every feed URL, and synced apps will subscribe again and lose their listening state.';

interface SettingToggleRowProps {
  label: string;
  help: ReactNode;
  checked: boolean;
  onToggle: (checked: boolean) => void;
  pending: boolean;
  error: string | null;
  className?: string;
  // Read-only for a reason shown beside the help text.
  lockedReason?: string;
}

function SettingToggleRow({ label, help, checked, onToggle, pending, error, className, lockedReason }: SettingToggleRowProps) {
  return (
    <div className={className}>
      <label className="flex items-center gap-3 cursor-pointer">
        <DemoDisabled>
          <ToggleSwitch checked={checked} onChange={onToggle} disabled={pending || !!lockedReason} ariaLabel={label} />
        </DemoDisabled>
        <span className="text-sm font-medium text-foreground">
          {label}
        </span>
      </label>
      <p className="mt-2 text-sm text-muted-foreground">
        {help}
        {lockedReason && <> {lockedReason}</>}
      </p>
      {error !== null && (
        <p className="mt-2 text-sm text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}

function AuthenticatedFeedsSection() {
  const queryClient = useQueryClient();

  const { data: settings } = useQuery({
    queryKey: ['settings'],
    queryFn: getSettings,
  });

  const { data: culvert } = useCulvertSettings();
  const culvertOn = culvert?.enabled === true;
  const enabled = settings?.feedAuthEnabled?.value ?? false;
  const allowPublicProcessing = settings?.allowPublicProcessing?.value ?? true;
  const feedAuthKey = settings?.feedAuthKey ?? null;

  // ['episode'] is invalidated too: cached episode detail carries keyed
  // processedUrl/vtt/chapters URLs that go stale on enable/disable/rotate.
  const invalidateKeyedUrls = () => {
    queryClient.invalidateQueries({ queryKey: ['settings'] });
    queryClient.invalidateQueries({ queryKey: ['feeds'] });
    queryClient.invalidateQueries({ queryKey: ['episode'] });
    queryClient.invalidateQueries({ queryKey: ['feed'] });
    queryClient.invalidateQueries({ queryKey: CULVERT_QUERY_KEY });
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
        <MediaAddressSettings />
        <div className="border-t border-border" />
        <SettingToggleRow
          label="Require key in feed URLs"
          help="Every feed and episode URL carries a private key. Requests without it get 401."
          checked={enabled}
          onToggle={(checked) => (gpodderOn ? setConfirmToggle(checked) : toggleMutation.mutate(checked))}
          pending={toggleMutation.isPending}
          error={toggleMutation.isError ? toggleErrorText(toggleMutation.error) : null}
          lockedReason={culvertOn && enabled ? CULVERT_LOCK_TEXT : undefined}
        />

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

        <SettingToggleRow
          className="pt-4 border-t border-border"
          label="Start processing when an episode is played"
          help={<>
            Lets a podcast app start processing by requesting an episode that is not processed yet.
            {enabled && ' No effect while a key is required in feed URLs. A request that carries the key can always start processing.'}
          </>}
          checked={allowPublicProcessing}
          onToggle={(checked) => publicProcessingMutation.mutate(checked)}
          pending={publicProcessingMutation.isPending}
          error={publicProcessingMutation.isError ? getErrorMessage(publicProcessingMutation.error, 'Could not update setting.') : null}
        />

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
          onCancel={() => { regenerateKeyMutation.reset(); setConfirmRegenerate(false); }}
          onConfirm={() => regenerateKeyMutation.mutate(undefined, { onSuccess: () => setConfirmRegenerate(false) })}
        >
          <p>Every subscribed app immediately loses access until it is re-subscribed with the new key.</p>
          {gpodderOn && <p className="mt-2">{GPODDER_KEY_WARNING}</p>}
          {regenerateKeyMutation.isError && (
            <p role="alert" className="text-sm text-destructive">
              {getErrorMessage(regenerateKeyMutation.error, 'Could not regenerate feed key.')}
            </p>
          )}
        </ConfirmModal>
      )}
      {confirmToggle !== null && (
        <ConfirmModal
          title={confirmToggle ? 'Require a key in feed URLs?' : 'Stop requiring a key in feed URLs?'}
          confirmLabel={confirmToggle ? 'Require key' : 'Stop requiring key'}
          busyLabel="Saving..."
          pending={toggleMutation.isPending}
          onCancel={() => { toggleMutation.reset(); setConfirmToggle(null); }}
          onConfirm={() => toggleMutation.mutate(confirmToggle, { onSuccess: () => setConfirmToggle(null) })}
        >
          <p>{GPODDER_KEY_WARNING}</p>
          {toggleMutation.isError && (
            <p role="alert" className="text-sm text-destructive">
              {getErrorMessage(toggleMutation.error, 'Could not update setting.')}
            </p>
          )}
        </ConfirmModal>
      )}
    </CollapsibleSection>
  );
}

export default AuthenticatedFeedsSection;
