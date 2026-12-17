import { useState } from 'react';
import { useMutation, useQuery, useQueryClient, type UseMutationResult } from '@tanstack/react-query';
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
import { callout, NOTE_CLASS, NumberRow, normalizeUrl, sameValue, syncErrorText, TextField, type SyncNote } from './syncFormParts';

const BLOCKED_TEXT: Record<AudiobookshelfBlockedReason, string> = {
  not_configured: 'Enter the server URL and API key, then choose a library and folder.',
  invalid_server_url: 'The server URL is not valid.',
  base_url_unset: 'Set BASE_URL to the public address of this server. Audiobookshelf cannot fetch feeds without it.',
  token_unreadable: 'The saved API key cannot be read. Enter it again.',
};

const ERROR_TEXT: Record<string, string> = {
  disabled: 'Audiobookshelf sync is off.',
  token_refused: 'Audiobookshelf refused the API key.',
  server_unreachable: 'The server could not be reached. MinusPod will try again.',
  server_redirected: 'The server redirected the request. Use the final URL, for example https instead of http.',
  bad_request: 'The server rejected the request.',
  not_found: 'Audiobookshelf could not find the item. MinusPod will try again.',
  library_missing: 'The chosen library no longer exists. Choose another one.',
  'already running': 'A sync is already running.',
};

export function detailText(code: string): string {
  if (code in BLOCKED_TEXT) return BLOCKED_TEXT[code as AudiobookshelfBlockedReason];
  // Per-feed failures arrive as "<code>:<feed slug>".
  const base = code.split(':')[0];
  return ERROR_TEXT[base] ?? code;
}

function statusLine(status: AudiobookshelfSettings['status']): string {
  if (status.lastError) return detailText(status.lastError);
  if (!status.lastSuccessAt) return 'Never synced';
  const { podcasts, episodes } = status.counts;
  return `Last sync ${formatTimeAgo(status.lastSuccessAt)}, ${plural(podcasts, 'podcast')} and ${plural(episodes, 'episode')} in Audiobookshelf`;
}

function syncResultText(r: AudiobookshelfSyncResult): string {
  if (r.ran && r.ok) {
    const parts = [
      r.created && `${r.created} created`,
      r.pushed && `${r.pushed} queued`,
      r.updated && `${r.updated} updated`,
      r.removed && `${r.removed} removed`,
    ].filter(Boolean);
    return parts.length ? `Sync finished. ${parts.join(', ')}.` : 'Already up to date.';
  }
  return detailText(r.detail);
}

const writableKeys = (d: AudiobookshelfSettings) => Object.keys(d.defaults) as (keyof AudiobookshelfWritable)[];

function pickWritable(d: AudiobookshelfSettings): AudiobookshelfWritable {
  return Object.fromEntries(writableKeys(d).map((k) => [k, d[k]])) as unknown as AudiobookshelfWritable;
}

type SaveMutation = UseMutationResult<AudiobookshelfSettings, Error, AudiobookshelfSettingsUpdate>;

function AudiobookshelfForm({ data, save }: { data: AudiobookshelfSettings; save: SaveMutation }) {
  const qc = useQueryClient();
  const [draft, setDraft] = useState<AudiobookshelfWritable>(() => pickWritable(data));
  const [apiKey, setApiKey] = useState('');
  const [clearKey, setClearKey] = useState(false);
  const [syncNote, setSyncNote] = useState<SyncNote | null>(null);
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
  // A library with one folder needs no choice, so it is picked for the operator.
  const effective: AudiobookshelfWritable = { ...draft, folderId: draft.folderId || soleFolder?.id || '' };
  const pickLibrary = (id: string) => {
    const folders = libraries.find((l) => l.id === id)?.folders ?? [];
    setDraft((d) => ({ ...d, libraryId: id, folderId: folders.length === 1 ? folders[0].id : '' }));
  };

  const changed = writableKeys(data).filter((k) => !sameValue(effective[k], data[k]));
  const keyChange: string | null = clearKey ? '' : apiKey ? apiKey : null;
  const dirty = changed.length > 0 || keyChange !== null;
  const serverMoved = !!effective.serverUrl.trim() && normalizeUrl(effective.serverUrl) !== normalizeUrl(data.serverUrl);
  const keyRequired = serverMoved && !apiKey.trim() ? 'Enter the API key again when changing the server.' : null;
  const connectionDirty = serverMoved || keyChange !== null;
  const invalid = !!keyRequired;
  useUnsavedChanges(dirty);

  const syncNow = useMutation({
    mutationFn: syncAudiobookshelfNow,
    onSuccess: (r) => {
      setSyncNote({ tone: !r.ran ? 'warning' : r.ok ? 'success' : 'error', text: syncResultText(r) });
      qc.invalidateQueries({ queryKey: AUDIOBOOKSHELF_QUERY_KEY });
    },
    onError: (e: unknown) => setSyncNote({ tone: 'error', text: syncErrorText(e) }),
  });

  const { status } = data;
  const blockedText = status.state === 'blocked' && status.blockedReason ? detailText(status.blockedReason) : null;
  const showPlainHttp = draft.serverUrl.trim().toLowerCase().startsWith('http://');
  const canSync = data.enabled && status.state !== 'blocked' && !dirty;
  const libraryMissing = !!librariesQuery.data && !!draft.libraryId && !chosenLibrary;
  const mustSaveFirst = 'Save the server URL and API key to load your libraries.';

  return (
    <div className="space-y-4">
      <p className="text-sm text-muted-foreground">
        MinusPod creates each podcast in Audiobookshelf when its next episode finishes, then queues finished episodes for download.
        Episodes processed before this is turned on are not pushed. Audiobookshelf must be able to reach the feed address of this server.
      </p>

      <label className="flex items-center gap-3 cursor-pointer">
        <ToggleSwitch checked={draft.enabled} onChange={(v) => set('enabled', v)} ariaLabel="Enable Audiobookshelf sync" />
        <span className="text-sm font-medium text-foreground">Enable Audiobookshelf sync</span>
      </label>

      {data.feedAuthEnabled && (
        <p role="alert" className={callout}>
          Authenticated feeds are on, so each feed URL in Audiobookshelf contains your feed key. Changing the key updates them automatically.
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
            <p role="alert" className="mt-2 text-sm text-warning">This connection is not encrypted. The API key is sent in clear text.</p>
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
          <p className="text-sm text-muted-foreground">{mustSaveFirst}</p>
        ) : librariesQuery.isPending ? (
          <SkeletonRows count={1} />
        ) : librariesQuery.isError ? (
          <p role="alert" className="text-sm text-destructive">{getErrorMessage(librariesQuery.error, 'Could not load the libraries.')}</p>
        ) : libraries.length === 0 ? (
          <p className="text-sm text-muted-foreground">No podcast libraries found. Create one in Audiobookshelf, then retry.</p>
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
                  value={effective.folderId}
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
              checked={draft.removeOnDelete}
              onChange={(v) => set('removeOnDelete', v)}
              ariaLabel="Also remove the podcast from Audiobookshelf when a feed is deleted"
            />
            <span className="text-sm text-foreground">Also remove the podcast from Audiobookshelf when a feed is deleted</span>
          </label>
          <p className="text-sm text-muted-foreground">Downloaded files are never deleted.</p>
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
              onClick={() => { setSyncNote(null); syncNow.mutate(); }}
            >
              {syncNow.isPending ? 'Syncing...' : 'Sync now'}
            </button>
          </DemoDisabled>
        </div>
        {syncNote && (
          <p role={syncNote.tone === 'error' ? 'alert' : 'status'} className={`text-sm ${NOTE_CLASS[syncNote.tone]}`}>{syncNote.text}</p>
        )}
        <div className="flex flex-wrap items-center gap-2">
          <DemoDisabled>
            <button
              type="button"
              className={`${btnBase} ${btnPrimary}`}
              disabled={!dirty || invalid || save.isPending}
              onClick={() => {
                const body: AudiobookshelfSettingsUpdate = {};
                for (const k of changed) (body as Record<string, unknown>)[k] = effective[k];
                if (keyChange !== null) body.apiKey = keyChange;
                save.mutate(body, { onSuccess: () => { setApiKey(''); setClearKey(false); } });
              }}
            >
              {save.isPending ? 'Saving...' : 'Save'}
            </button>
          </DemoDisabled>
          {save.isSuccess && !dirty && <SavedBadge />}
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
  const save = useMutation({
    mutationFn: (body: AudiobookshelfSettingsUpdate) => updateAudiobookshelfSettings(body),
    onSuccess: (updated, body) => {
      qc.setQueryData(AUDIOBOOKSHELF_QUERY_KEY, updated);
      if ('serverUrl' in body || 'apiKey' in body) {
        qc.invalidateQueries({ queryKey: AUDIOBOOKSHELF_LIBRARIES_QUERY_KEY });
      }
    },
  });
  const { data, isPending, isError, isFetching, refetch } = useQuery({
    queryKey: AUDIOBOOKSHELF_QUERY_KEY,
    queryFn: getAudiobookshelfSettings,
    refetchInterval: (q) => (q.state.data?.status.state === 'pending' ? 5_000 : false),
  });
  return (
    <CollapsibleSection title="Audiobookshelf sync" subtitle="Add your MinusPod podcasts to an Audiobookshelf library" anchorId="audiobookshelf-sync">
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
