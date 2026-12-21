import { useState } from 'react';
import { useQuery, useQueryClient, type UseMutationResult } from '@tanstack/react-query';
import CollapsibleSection from '../../components/CollapsibleSection';
import { SkeletonRows } from '../../components/Skeleton';
import Checkbox from '../../components/Checkbox';
import ToggleSwitch from '../../components/ToggleSwitch';
import QueryError from '../../components/QueryError';
import { DemoDisabled } from '../../components/DemoDisabled';
import { getErrorMessage } from '../../api/client';
import {
  AUDIOBOOKSHELF_LIBRARIES_QUERY_KEY,
  AUDIOBOOKSHELF_MAX_EPISODES_RANGE,
  AUDIOBOOKSHELF_QUERY_KEY,
  getAudiobookshelfLibraries,
  getAudiobookshelfSettings,
  syncAudiobookshelfNow,
  testAudiobookshelfConnection,
  updateAudiobookshelfSettings,
  type AudiobookshelfBlockedReason,
  type AudiobookshelfSettings,
  type AudiobookshelfSettingsUpdate,
  type AudiobookshelfSyncResult,
  type AudiobookshelfWritable,
} from '../../api/audiobookshelf';
import { btnBase, btnGhost, btnPrimary, btnSecondary } from '../../components/buttonStyles';
import { labelBase, selectBase } from '../../components/fieldStyles';
import { subHeading } from '../../components/pageStyles';
import { formatTimeAgo, plural } from '../../utils/format';
import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';
import SavedBadge from './SavedBadge';
import ConnectionTestButton from './ConnectionTestButton';
import SyncAddressChoice from './SyncAddressChoice';
import { callout, COMMON_DETAIL_TEXT, NumberRow, normalizeUrl, sameValue, SyncNoteLine, TextField } from './syncFormParts';
import { pickWritable, useSyncNow, useSyncSettings, writableKeys } from './syncSettingsHooks';

const BLOCKED_TEXT: Record<Exclude<AudiobookshelfBlockedReason, 'invalid_server_url'>, string> = {
  not_configured: 'Enter the server URL and API key and choose a library.',
  base_url_unset: 'Set BASE_URL to the public address of this server.',
  token_unreadable: 'The saved API key cannot be read. Enter it again.',
};

const ERROR_TEXT: Record<string, string> = {
  disabled: 'Audiobookshelf sync is off.',
  token_refused: 'Audiobookshelf refused the API key.',
  not_found: 'Audiobookshelf could not find the item. Retrying.',
  library_missing: 'The library no longer exists. Choose another.',
  'already running': 'A sync is already running.',
  trim_failed: 'Could not apply the episode limit to a podcast. Retrying.',
  trim_refused: 'Audiobookshelf refused to delete an episode. The API key user needs the delete permission.',
};

const UPDATE_MAX_EPISODES_LABEL = 'Update the limit on existing podcasts';
const ENFORCE_LIMIT_LABEL = 'Apply the episode limit to synced episodes';
const REMOVE_ON_DELETE_LABEL = 'Remove from Audiobookshelf when a feed is deleted';

export function detailText(code: string): string {
  if (code in BLOCKED_TEXT) return BLOCKED_TEXT[code as keyof typeof BLOCKED_TEXT];
  // Per-feed failures arrive as "<code>:<feed slug>".
  const base = code.split(':')[0];
  return ERROR_TEXT[base] ?? COMMON_DETAIL_TEXT[base] ?? code;
}

function statusLine(status: AudiobookshelfSettings['status']): string {
  if (status.lastError) return detailText(status.lastError);
  if (!status.lastSuccessAt) return 'Never synced';
  const { podcasts, episodes } = status.counts;
  return `Last sync ${formatTimeAgo(status.lastSuccessAt)}: ${plural(podcasts, 'podcast')}, ${plural(episodes, 'episode')}`;
}

function syncResultText(r: AudiobookshelfSyncResult): string {
  if (!(r.ran && r.ok)) return detailText(r.detail);
  const parts = [
    r.created && `${plural(r.created, 'podcast')} added`,
    r.pushed && `${plural(r.pushed, 'episode')} sent`,
    r.updated && `${plural(r.updated, 'podcast')} updated`,
    r.removed && `${plural(r.removed, 'podcast')} removed`,
    r.trimmed && `${plural(r.trimmed, 'old episode')} deleted`,
  ].filter(Boolean);
  return parts.length ? `Synced: ${parts.join(', ')}.` : 'Nothing to sync.';
}

type SaveMutation = UseMutationResult<AudiobookshelfSettings, Error, AudiobookshelfSettingsUpdate>;

function AudiobookshelfForm({ data, save }: { data: AudiobookshelfSettings; save: SaveMutation }) {
  const [draft, setDraft] = useState<AudiobookshelfWritable>(() => pickWritable(data));
  const [apiKey, setApiKey] = useState('');
  const [clearKey, setClearKey] = useState(false);
  const set = <K extends keyof AudiobookshelfWritable>(key: K, value: AudiobookshelfWritable[K]) =>
    setDraft((d) => ({ ...d, [key]: value }));

  const configured = !!(data.serverUrl && data.apiKeyConfigured);
  const librariesQuery = useQuery({
    queryKey: AUDIOBOOKSHELF_LIBRARIES_QUERY_KEY,
    queryFn: getAudiobookshelfLibraries,
    enabled: configured,
    retry: false,
    refetchOnWindowFocus: false,
    staleTime: 5 * 60_000, // the form remounts on every save; only a connection change or Retry reloads
  });
  const libraries = librariesQuery.data?.libraries ?? [];
  const chosenLibrary = libraries.find((l) => l.id === draft.libraryId);
  const soleFolder = chosenLibrary?.folders.length === 1 ? chosenLibrary.folders[0] : null;
  // A library with one folder needs no choice: it is the effective folder without tripping the leave-page guard; Save still stores it.
  const effectiveFolderId = draft.folderId || soleFolder?.id || '';
  const pickLibrary = (id: string) => {
    const folders = libraries.find((l) => l.id === id)?.folders ?? [];
    setDraft((d) => ({ ...d, libraryId: id, folderId: folders.length === 1 ? folders[0].id : '' }));
  };

  const changed = writableKeys(data).filter((k) => !sameValue(draft[k], data[k]));
  const keyChange: string | null = clearKey ? '' : apiKey ? apiKey : null;
  const dirty = changed.length > 0 || keyChange !== null;
  const folderPending = effectiveFolderId !== data.folderId;
  const serverMoved = !!draft.serverUrl.trim() && normalizeUrl(draft.serverUrl) !== normalizeUrl(data.serverUrl);
  const keyRequired = serverMoved && !apiKey.trim() ? 'Enter the API key again when changing the server.' : null;
  const connectionDirty = serverMoved || keyChange !== null;
  const invalid = !!keyRequired;
  useUnsavedChanges(dirty);

  const syncNow = useSyncNow(syncAudiobookshelfNow, syncResultText, AUDIOBOOKSHELF_QUERY_KEY);

  const { status } = data;
  const blockedText = status.state === 'blocked' && status.blockedReason ? detailText(status.blockedReason) : null;
  const showPlainHttp = draft.serverUrl.trim().toLowerCase().startsWith('http://');
  const canSync = data.enabled && status.state !== 'blocked' && !dirty && !folderPending;
  const libraryMissing = !!librariesQuery.data && !!draft.libraryId && !chosenLibrary;
  
  return (
    <div className="space-y-4">
      <p className="text-sm text-muted-foreground">
        New episodes are sent to Audiobookshelf when they finish processing. Older episodes are not sent.
        Audiobookshelf must be able to reach your feed address.
      </p>

      <label className="flex items-center gap-3 cursor-pointer">
        <ToggleSwitch checked={draft.enabled} onChange={(v) => set('enabled', v)} ariaLabel="Enable Audiobookshelf sync" />
        <span className="text-sm font-medium text-foreground">Enable Audiobookshelf sync</span>
      </label>

      {data.feedAuthEnabled && (
        <p role="alert" className={callout}>
          Feed URLs in Audiobookshelf include your feed key. Changing the key updates them.
        </p>
      )}
      {blockedText && <p role="alert" className={callout}>{blockedText}</p>}

      <div className="pt-3 border-t border-border space-y-3">
        <TextField
          id="audiobookshelf-server-url"
          label="Server URL"
          type="url"
          placeholder="https://abs.example.com"
          className="max-w-md"
          value={draft.serverUrl}
          onChange={(v) => set('serverUrl', v)}
        >
          {showPlainHttp && (
            <p role="alert" className="mt-2 text-sm text-warning">This connection is not encrypted.</p>
          )}
        </TextField>
        <TextField
          id="audiobookshelf-api-key"
          label="API key"
          type="password"
          autoComplete="new-password"
          className="max-w-md"
          placeholder={data.apiKeyConfigured && !clearKey ? 'Saved' : ''}
          value={apiKey}
          onChange={(v) => { setApiKey(v); setClearKey(false); }}
          error={keyRequired}
        >
          <p className="mt-1 text-sm text-muted-foreground">The key must belong to an Audiobookshelf admin user.</p>
          {data.apiKeyConfigured && (
            <button
              type="button"
              className={`${btnBase} ${btnGhost} -ml-3 mt-1`}
              aria-pressed={clearKey}
              onClick={() => { setClearKey((v) => !v); setApiKey(''); }}
            >
              {clearKey ? 'Keep saved API key' : 'Clear API key'}
            </button>
          )}
        </TextField>
        <ConnectionTestButton
          key={`${data.serverUrl}|${data.apiKeyConfigured}`}
          onTest={testAudiobookshelfConnection}
          disabled={!configured || connectionDirty}
          disabledReason={connectionDirty ? 'Save your changes before testing.' : 'Enter the server URL and API key first.'}
        />
      </div>

      <div className="pt-3 border-t border-border space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h4 className={subHeading}>Library</h4>
          {configured && (librariesQuery.isError || (librariesQuery.data && libraries.length === 0)) && (
            <button
              type="button"
              className={`${btnBase} ${btnSecondary}`}
              disabled={librariesQuery.isFetching}
              onClick={() => void librariesQuery.refetch()}
            >
              {librariesQuery.isFetching ? 'Retrying...' : 'Retry'}
            </button>
          )}
        </div>
        {!configured ? (
          <p className="text-sm text-muted-foreground">Save the server URL and API key first.</p>
        ) : librariesQuery.isPending ? (
          <SkeletonRows count={1} />
        ) : librariesQuery.isError ? (
          <p role="alert" className="text-sm text-destructive">{getErrorMessage(librariesQuery.error, 'Could not load the libraries.')}</p>
        ) : libraries.length === 0 ? (
          <p className="text-sm text-muted-foreground">No podcast libraries found. Create one in Audiobookshelf.</p>
        ) : (
          <div className="space-y-3 max-w-md">
            <div>
              <label htmlFor="audiobookshelf-library" className={labelBase}>Podcast library</label>
              <select
                id="audiobookshelf-library"
                className={`${selectBase} w-full`}
                value={draft.libraryId}
                onChange={(e) => pickLibrary(e.target.value)}
              >
                <option value="">Choose a library</option>
                {libraryMissing && <option value={draft.libraryId}>{draft.libraryId} (not found)</option>}
                {libraries.map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}
              </select>
            </div>
            {chosenLibrary && chosenLibrary.folders.length > 1 && (
              <div>
                <label htmlFor="audiobookshelf-folder" className={labelBase}>Folder</label>
                <select
                  id="audiobookshelf-folder"
                  className={`${selectBase} w-full`}
                  value={effectiveFolderId}
                  onChange={(e) => set('folderId', e.target.value)}
                >
                  <option value="">Choose a folder</option>
                  {chosenLibrary.folders.map((f) => <option key={f.id} value={f.id}>{f.path}</option>)}
                </select>
              </div>
            )}
            {soleFolder && <p className="text-sm text-muted-foreground break-all">Folder: {soleFolder.path}</p>}
          </div>
        )}
      </div>

      <div className="pt-3 border-t border-border space-y-2">
        <h4 className={subHeading}>Feeds to sync</h4>
        <div className="flex flex-col">
          <Checkbox checked={draft.syncSubscribed} onChange={(v) => set('syncSubscribed', v)} label="Subscribed" />
          <Checkbox checked={draft.syncYoutube} onChange={(v) => set('syncYoutube', v)} label="YouTube" />
          <Checkbox checked={draft.syncLocal} onChange={(v) => set('syncLocal', v)} label="Local" />
        </div>
      </div>

      <SyncAddressChoice target="Audiobookshelf" value={draft.address} onChange={(v) => set('address', v)} warning={status.warning} />

      <div className="pt-3 border-t border-border space-y-3">
        <NumberRow
          id="audiobookshelf-max-episodes"
          label="Max episodes to keep in Audiobookshelf"
          value={draft.maxEpisodesToKeep}
          range={AUDIOBOOKSHELF_MAX_EPISODES_RANGE}
          fallback={data.defaults.maxEpisodesToKeep}
          onCommit={(v) => set('maxEpisodesToKeep', v)}
          help="0 keeps all episodes."
        />
        <div className="space-y-1">
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={draft.updateMaxEpisodes}
              onChange={(v) => set('updateMaxEpisodes', v)}
              ariaLabel={UPDATE_MAX_EPISODES_LABEL}
            />
            <span className="text-sm text-foreground">{UPDATE_MAX_EPISODES_LABEL}</span>
          </label>
          <p className="text-sm text-muted-foreground">
            Sends the number to each synced podcast once, and again when you change it. This overwrites limits set in
            Audiobookshelf. Audiobookshelf removes old episodes only after its own scheduled check downloads a new one,
            not after an episode sent by MinusPod.
          </p>
        </div>
        <div className="space-y-1">
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={draft.enforceEpisodeLimit}
              onChange={(v) => set('enforceEpisodeLimit', v)}
              ariaLabel={ENFORCE_LIMIT_LABEL}
            />
            <span className="text-sm text-foreground">{ENFORCE_LIMIT_LABEL}</span>
          </label>
          <p className="text-sm text-muted-foreground">
            Audiobookshelf applies a podcast&apos;s limit only to episodes it finds itself. Turn this on to delete the oldest
            episodes and their files from Audiobookshelf after sync adds new ones, using the limit set on each podcast there.
            The limit counts only episodes MinusPod sent. Other episodes are left alone and are not counted.
          </p>
        </div>
        <div className="space-y-1">
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={draft.removeOnDelete}
              onChange={(v) => set('removeOnDelete', v)}
              ariaLabel={REMOVE_ON_DELETE_LABEL}
            />
            <span className="text-sm text-foreground">{REMOVE_ON_DELETE_LABEL}</span>
          </label>
          <p className="text-sm text-muted-foreground">Removing a podcast never deletes its files.</p>
        </div>
      </div>

      <div className="pt-3 border-t border-border space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p data-testid="audiobookshelf-status" className={`text-sm min-w-0 break-words ${status.lastError ? 'text-destructive' : 'text-muted-foreground'}`}>
            {statusLine(status)}
          </p>
          <DemoDisabled>
            <button
              type="button"
              className={`${btnBase} ${btnSecondary}`}
              disabled={!canSync || syncNow.isPending}
              onClick={syncNow.start}
            >
              {syncNow.isPending ? 'Syncing...' : 'Sync now'}
            </button>
          </DemoDisabled>
        </div>
        <SyncNoteLine note={syncNow.note} />
        <div className="flex flex-wrap items-center gap-2">
          <DemoDisabled>
            <button
              type="button"
              className={`${btnBase} ${btnPrimary}`}
              disabled={!(dirty || folderPending) || invalid || save.isPending}
              onClick={() => {
                const body: AudiobookshelfSettingsUpdate = {};
                for (const k of changed) (body as Record<string, unknown>)[k] = draft[k];
                if (folderPending) body.folderId = effectiveFolderId;
                if (keyChange !== null) body.apiKey = keyChange;
                save.mutate(body, { onSuccess: () => { setApiKey(''); setClearKey(false); } });
              }}
            >
              {save.isPending ? 'Saving...' : 'Save'}
            </button>
          </DemoDisabled>
          {save.isSuccess && !dirty && !folderPending && <SavedBadge />}
        </div>
        {save.isError && (
          <p role="alert" className="text-sm text-destructive">{getErrorMessage(save.error, 'Could not save Audiobookshelf sync settings.')}</p>
        )}
      </div>
    </div>
  );
}

// Remounts when saved values change so drafts reset from the server; status polls do not.
function formKey(d: AudiobookshelfSettings): string {
  return JSON.stringify([pickWritable(d), d.apiKeyConfigured]);
}

function AudiobookshelfSyncSection() {
  const qc = useQueryClient();
  const { query: { data, isPending, isError, isFetching, refetch }, save } = useSyncSettings<AudiobookshelfSettings, AudiobookshelfSettingsUpdate>({
    queryKey: AUDIOBOOKSHELF_QUERY_KEY,
    load: getAudiobookshelfSettings,
    update: updateAudiobookshelfSettings,
    onSaved: (_updated, body) => {
      if ('serverUrl' in body || 'apiKey' in body) qc.invalidateQueries({ queryKey: AUDIOBOOKSHELF_LIBRARIES_QUERY_KEY });
    },
  });
  return (
    <CollapsibleSection title="Audiobookshelf sync" subtitle="Send your MinusPod feeds to an Audiobookshelf library" anchorId="audiobookshelf-sync">
      {isError ? (
        <QueryError title="Could not load Audiobookshelf sync settings." onRetry={() => void refetch()} retrying={isFetching} />
      ) : isPending || !data ? (
        <SkeletonRows count={4} />
      ) : (
        <AudiobookshelfForm key={formKey(data)} data={data} save={save} />
      )}
    </CollapsibleSection>
  );
}

export default AudiobookshelfSyncSection;
