import { useState, type ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient, type UseMutationResult } from '@tanstack/react-query';
import CollapsibleSection from '../../components/CollapsibleSection';
import { SkeletonRows } from '../../components/Skeleton';
import Checkbox from '../../components/Checkbox';
import NumberInput from '../../components/NumberInput';
import ToggleSwitch from '../../components/ToggleSwitch';
import QueryError from '../../components/QueryError';
import { DemoDisabled } from '../../components/DemoDisabled';
import { ApiError, getErrorMessage } from '../../api/client';
import {
  GPODDER_DEVICES_QUERY_KEY,
  GPODDER_FULL_CHECK_RANGE,
  GPODDER_MAX_TARGET_DEVICES,
  GPODDER_QUERY_KEY,
  GPODDER_SETTLE_RANGE,
  getGpodderDevices,
  getGpodderSettings,
  syncGpodderNow,
  testGpodderConnection,
  updateGpodderSettings,
  type GpodderBlockedReason,
  type GpodderSettings,
  type GpodderSettingsUpdate,
  type GpodderSyncResult,
  type GpodderWritable,
} from '../../api/gpodder';
import { btnBase, btnGhost, btnPrimary, btnSecondary } from '../../components/buttonStyles';
import { inputBase, labelBase } from '../../components/fieldStyles';
import { subHeading } from '../../components/pageStyles';
import { formatTimeAgo, plural } from '../../utils/format';
import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';
import SavedBadge from './SavedBadge';
import ConnectionTestButton from './ConnectionTestButton';

const callout = 'rounded-md border border-warning/40 bg-warning/10 p-3 text-sm text-warning';

const BASE_URL_TEXT = 'Set BASE_URL to the public address of this server. Feeds cannot be pushed with a local address.';

const BLOCKED_TEXT: Record<GpodderBlockedReason, string> = {
  not_configured: 'Enter the server URL, username and password.',
  password_unreadable: 'The saved password cannot be read. Enter it again.',
  base_url_unset: BASE_URL_TEXT,
  base_url_loopback: BASE_URL_TEXT,
  invalid_server_url: 'The server URL is not valid.',
};

export function detailText(code: string): string {
  if (code in BLOCKED_TEXT) return BLOCKED_TEXT[code as GpodderBlockedReason];
  if (code === 'disabled') return 'gPodder sync is off.';
  if (code === 'credentials_refused') return 'The server refused the username or password.';
  if (code === 'server_unreachable') return 'The server could not be reached. MinusPod will try again.';
  if (code === 'server_redirected') return 'The server redirected the request. Use the final URL, for example https instead of http.';
  if (code === 'bad_request') return 'The server rejected the request.';
  if (code.startsWith('device_not_found:')) return `Device ${code.slice('device_not_found:'.length)} was not found on the server.`;
  return code;
}

const DEVICE_NAME_RE = /^[\w.-]{1,64}$/;

function statusLine(status: GpodderSettings['status']): string {
  if (status.lastError) return detailText(status.lastError);
  if (!status.lastSuccessAt) return 'Never synced';
  const counts = Object.values(status.pushed);
  const feeds = counts.length ? Math.max(...counts) : 0;
  return `Last sync ${formatTimeAgo(status.lastSuccessAt)}, ${plural(feeds, 'feed')} on ${plural(counts.length, 'device')}`;
}

function syncErrorText(e: unknown): string {
  if (e instanceof ApiError && e.status === 409) return 'A sync is already running.';
  return getErrorMessage(e, 'Could not start a sync.');
}

function syncResultText(r: GpodderSyncResult): string {
  if (r.ok) {
    const all = Object.values(r.devices);
    const added = all.reduce((n, d) => n + d.added, 0);
    const removed = all.reduce((n, d) => n + d.removed, 0);
    return added || removed ? `Sync finished. ${added} added, ${removed} removed.` : 'Already up to date.';
  }
  const deviceError = Object.values(r.devices).find((d) => d.error)?.error;
  return detailText(r.ran ? deviceError || r.detail : r.detail);
}

// The defaults block names exactly the writable fields.
const writableKeys = (d: GpodderSettings) => Object.keys(d.defaults) as (keyof GpodderWritable)[];

function pickWritable(d: GpodderSettings): GpodderWritable {
  return Object.fromEntries(writableKeys(d).map((k) => [k, d[k]])) as unknown as GpodderWritable;
}

function normalizeUrl(raw: string): string {
  const text = raw.trim();
  try {
    const u = new URL(text);
    return `${u.origin}${u.pathname.replace(/\/+$/, '')}`;
  } catch {
    return text;
  }
}

const sameValue = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

interface TextFieldProps {
  id: string;
  label: string;
  value: string;
  onChange: (v: string) => void;
  type?: string;
  autoComplete?: string;
  placeholder?: string;
  className?: string;
  error?: string | null;
  children?: ReactNode;
}

function TextField({ id, label, value, onChange, type = 'text', autoComplete = 'off', placeholder, className = '', error, children }: TextFieldProps) {
  return (
    <div>
      <label htmlFor={id} className={labelBase}>{label}</label>
      <input
        id={id}
        type={type}
        autoComplete={autoComplete}
        placeholder={placeholder}
        className={`${inputBase} w-full ${className}`}
        value={value}
        aria-invalid={!!error}
        aria-describedby={error ? `${id}-error` : undefined}
        onChange={(e) => onChange(e.target.value)}
      />
      {error && <p id={`${id}-error`} role="alert" className="mt-1 text-sm text-destructive">{error}</p>}
      {children}
    </div>
  );
}

interface NumberRowProps {
  id: string;
  label: string;
  value: number;
  range: [number, number];
  fallback: number;
  onCommit: (v: number) => void;
  help?: string;
}

function NumberRow({ id, label, value, range, fallback, onCommit, help }: NumberRowProps) {
  return (
    <div className="space-y-1">
      <div className="flex items-center justify-between gap-3">
        <label htmlFor={id} className="text-sm text-foreground flex-1 min-w-0">{label}</label>
        <NumberInput
          id={id}
          className="w-24 shrink-0"
          value={value}
          min={range[0]}
          max={range[1]}
          fallback={fallback}
          step={1}
          parse={parseInt}
          ariaDescribedBy={help ? `${id}-help` : undefined}
          onCommit={onCommit}
        />
      </div>
      {help && <p id={`${id}-help`} className="text-sm text-muted-foreground">{help}</p>}
    </div>
  );
}

type SyncNote = { tone: 'success' | 'warning' | 'error'; text: string };
const NOTE_CLASS: Record<SyncNote['tone'], string> = { success: 'text-success', warning: 'text-warning', error: 'text-destructive' };

type SaveMutation = UseMutationResult<GpodderSettings, Error, GpodderSettingsUpdate>;

function GpodderForm({ data, save }: { data: GpodderSettings; save: SaveMutation }) {
  const qc = useQueryClient();
  const [draft, setDraft] = useState<GpodderWritable>(() => pickWritable(data));
  const [password, setPassword] = useState('');
  const [clearPassword, setClearPassword] = useState(false);
  const [syncNote, setSyncNote] = useState<SyncNote | null>(null);
  const set = <K extends keyof GpodderWritable>(key: K, value: GpodderWritable[K]) =>
    setDraft((d) => ({ ...d, [key]: value }));

  const changed = writableKeys(data).filter((k) => !sameValue(draft[k], data[k]));
  const passwordChange = clearPassword ? '' : password ? password : null;
  const dirty = changed.length > 0 || passwordChange !== null;
  const connectionMoved = (!!draft.serverUrl.trim() && normalizeUrl(draft.serverUrl) !== normalizeUrl(data.serverUrl))
    || (!!draft.username.trim() && draft.username.trim() !== data.username);
  const passwordRequired = connectionMoved && !password.trim()
    ? 'Enter the password again to change the server or username.' : null;
  const connectionDirty = dirty && (changed.some((k) => k === 'serverUrl' || k === 'username') || passwordChange !== null);
  useUnsavedChanges(dirty);

  const configured = !!(data.serverUrl && data.username && data.passwordConfigured);
  const devicesQuery = useQuery({
    queryKey: GPODDER_DEVICES_QUERY_KEY,
    queryFn: getGpodderDevices,
    enabled: configured,
    retry: false,
    refetchOnWindowFocus: false,
    staleTime: 5 * 60_000, // the form remounts on every save; only a connection change or Refresh list reloads
  });
  const serverDevices = (devicesQuery.data?.devices ?? []).filter((d) => d.id !== data.deviceId && d.id !== draft.deviceId);
  const known = new Set(serverDevices.map((d) => d.id));
  const missing = devicesQuery.data ? draft.targetDevices.filter((id) => !known.has(id) && id !== data.deviceId) : [];
  const targetOptions: { id: string; label: string }[] = [
    ...serverDevices.map((d) => ({ id: d.id, label: d.caption && d.caption !== d.id ? `${d.caption} (${d.id})` : d.id })),
    ...(devicesQuery.data ? missing.map((id) => ({ id, label: `${id} (not found)` })) : draft.targetDevices.map((id) => ({ id, label: id }))),
  ];
  const targetsFull = draft.targetDevices.length >= GPODDER_MAX_TARGET_DEVICES;
  const toggleTarget = (id: string, on: boolean) =>
    set('targetDevices', on ? [...draft.targetDevices, id] : draft.targetDevices.filter((t) => t !== id));

  const syncNow = useMutation({
    mutationFn: syncGpodderNow,
    onSuccess: (r) => {
      setSyncNote({ tone: !r.ran ? 'warning' : r.ok ? 'success' : 'error', text: syncResultText(r) });
      qc.invalidateQueries({ queryKey: GPODDER_QUERY_KEY });
    },
    onError: (e: unknown) => setSyncNote({ tone: 'error', text: syncErrorText(e) }),
  });

  const { status } = data;
  const blockedText = status.state === 'blocked' && status.blockedReason ? detailText(status.blockedReason) : null;
  const showPlainHttp = draft.serverUrl.trim().toLowerCase().startsWith('http://');
  const usernameError = draft.username.includes(':') ? 'The username cannot contain a colon.'
    : draft.username.trim().length > 256 ? 'The username can be at most 256 characters.' : null;
  const deviceError = DEVICE_NAME_RE.test(draft.deviceId) ? null : 'Use 1 to 64 letters, digits, underscores, dots or hyphens.';
  const invalid = !!(usernameError || deviceError || passwordRequired);
  const canSync = data.enabled && status.state !== 'blocked' && !dirty;

  return (
    <div className="space-y-4">
      <div>
        <label className="flex items-center gap-3 cursor-pointer">
          <ToggleSwitch checked={draft.enabled} onChange={(v) => set('enabled', v)} ariaLabel="Enable gPodder sync" />
          <span className="text-sm font-medium text-foreground">Enable gPodder sync</span>
        </label>
      </div>

      {data.feedAuthEnabled && (
        <p role="alert" className={callout}>
          Authenticated feeds are on. Each pushed URL contains your feed key, so the sync server and every synced app will hold it.
        </p>
      )}
      {blockedText && <p role="alert" className={callout}>{blockedText}</p>}

      <div className="pt-3 border-t border-border space-y-3">
        <TextField
          id="gpodder-server-url"
          label="Server URL"
          type="url"
          placeholder="https://sync.example.com"
          className="max-w-md"
          value={draft.serverUrl}
          onChange={(v) => set('serverUrl', v)}
        >
          {showPlainHttp && (
            <p role="alert" className="mt-2 text-sm text-warning">This connection is not encrypted. The password is sent in clear text.</p>
          )}
        </TextField>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 max-w-md">
          <TextField id="gpodder-username" label="Username" value={draft.username} onChange={(v) => set('username', v)} error={usernameError} />
          <TextField
            id="gpodder-password"
            label="Password"
            type="password"
            autoComplete="new-password"
            placeholder={data.passwordConfigured && !clearPassword ? 'Saved' : ''}
            value={password}
            onChange={(v) => { setPassword(v); setClearPassword(false); }}
            error={passwordRequired}
          >
            {data.passwordConfigured && (
              <button
                type="button"
                className={`${btnBase} ${btnGhost} -ml-3 mt-1`}
                aria-pressed={clearPassword}
                onClick={() => { setClearPassword((v) => !v); setPassword(''); }}
              >
                {clearPassword ? 'Keep saved password' : 'Clear password'}
              </button>
            )}
          </TextField>
        </div>
        <TextField id="gpodder-device-id" label="Device name" className="max-w-md" value={draft.deviceId} onChange={(v) => set('deviceId', v)} error={deviceError} />
        <ConnectionTestButton
          key={`${data.serverUrl}|${data.username}|${data.passwordConfigured}`}
          onTest={testGpodderConnection}
          disabled={!configured || connectionDirty}
          disabledReason={connectionDirty ? 'Save your changes before testing.' : 'Enter the server URL, username and password first.'}
        />
      </div>

      <div className="pt-3 border-t border-border space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h4 className={subHeading}>Also push to these devices</h4>
          <button
            type="button"
            className={`${btnBase} ${btnSecondary}`}
            disabled={!configured || devicesQuery.isFetching}
            onClick={() => void devicesQuery.refetch()}
          >
            {devicesQuery.isFetching ? 'Refreshing...' : 'Refresh list'}
          </button>
        </div>
        {devicesQuery.isError && (
          <p role="alert" className="text-sm text-destructive">{getErrorMessage(devicesQuery.error, 'Could not load the device list.')}</p>
        )}
        {targetOptions.length > 0 && (
          <div className="flex flex-col">
            {targetOptions.map((o) => (
              <Checkbox
                key={o.id}
                checked={draft.targetDevices.includes(o.id)}
                onChange={(v) => toggleTarget(o.id, v)}
                disabled={targetsFull && !draft.targetDevices.includes(o.id)}
                label={<span className="min-w-0 break-all">{o.label}</span>}
              />
            ))}
          </div>
        )}
        <p className="text-sm text-muted-foreground">
          Some servers, such as gpodder.net, keep one list per device. Tick the devices your apps use.
          {targetsFull && ` At most ${GPODDER_MAX_TARGET_DEVICES} devices can be ticked.`}
        </p>
      </div>

      <div className="pt-3 border-t border-border space-y-2">
        <h4 className={subHeading}>Feeds to sync</h4>
        <div className="flex flex-col">
          <Checkbox checked={draft.syncSubscribed} onChange={(v) => set('syncSubscribed', v)} label="Subscribed" />
          <Checkbox checked={draft.syncYoutube} onChange={(v) => set('syncYoutube', v)} label="YouTube" />
          <Checkbox checked={draft.syncLocal} onChange={(v) => set('syncLocal', v)} label="Local" />
          <Checkbox checked={draft.syncRecents} onChange={(v) => set('syncRecents', v)} label="Recents" />
        </div>
        <label className="flex items-center gap-3 cursor-pointer">
          <ToggleSwitch
            checked={draft.replaceOriginals}
            onChange={(v) => set('replaceOriginals', v)}
            ariaLabel="Remove the original feed when adding the MinusPod one"
          />
          <span className="text-sm text-foreground">Remove the original feed when adding the MinusPod one</span>
        </label>
        <p className="text-sm text-muted-foreground">Best effort. The original is removed only when the server holds exactly the same URL. On servers that keep one list per account, it is removed for every device.</p>
      </div>

      <div className="pt-3 border-t border-border space-y-3">
        <NumberRow
          id="gpodder-settle"
          label="Wait after a change (seconds)"
          value={draft.settleSeconds}
          range={GPODDER_SETTLE_RANGE}
          fallback={data.defaults.settleSeconds}
          onCommit={(v) => set('settleSeconds', v)}
        />
        <NumberRow
          id="gpodder-full-check"
          label="Full check every (hours)"
          value={draft.fullCheckHours}
          range={GPODDER_FULL_CHECK_RANGE}
          fallback={data.defaults.fullCheckHours}
          onCommit={(v) => set('fullCheckHours', v)}
          help="0 turns the full check off. Sync then runs only when a feed changes."
        />
      </div>

      <div className="pt-3 border-t border-border space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p data-testid="gpodder-status" className={`text-sm min-w-0 break-words ${status.lastError ? 'text-destructive' : 'text-muted-foreground'}`}>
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
                const body: GpodderSettingsUpdate = {};
                for (const k of changed) (body as Record<string, unknown>)[k] = draft[k];
                if (passwordChange !== null) body.password = passwordChange;
                save.mutate(body, { onSuccess: () => { setPassword(''); setClearPassword(false); } });
              }}
            >
              {save.isPending ? 'Saving...' : 'Save'}
            </button>
          </DemoDisabled>
          {save.isSuccess && !dirty && <SavedBadge />}
        </div>
        {save.isError && (
          <p role="alert" className="text-sm text-destructive">{getErrorMessage(save.error, 'Could not save gPodder sync settings.')}</p>
        )}
      </div>
    </div>
  );
}

// Remounts when saved values change so drafts reset from the server; status polls do not.
function formKey(d: GpodderSettings): string {
  return JSON.stringify([pickWritable(d), d.passwordConfigured]);
}

function GpodderSyncSection() {
  const qc = useQueryClient();
  const save = useMutation({
    mutationFn: (body: GpodderSettingsUpdate) => updateGpodderSettings(body),
    onSuccess: (updated, body) => {
      qc.setQueryData(GPODDER_QUERY_KEY, updated);
      if ('serverUrl' in body || 'username' in body || 'password' in body) {
        qc.invalidateQueries({ queryKey: GPODDER_DEVICES_QUERY_KEY });
      }
    },
  });
  const { data, isPending, isError, isFetching, refetch } = useQuery({
    queryKey: GPODDER_QUERY_KEY,
    queryFn: getGpodderSettings,
    refetchInterval: (q) => (q.state.data?.status.state === 'pending' ? 5_000 : false),
  });
  return (
    <CollapsibleSection title="gPodder sync" subtitle="Push your MinusPod feeds to a gPodder server" anchorId="gpodder-sync">
      {isError ? (
        <QueryError title="Could not load gPodder sync settings." onRetry={() => void refetch()} retrying={isFetching} />
      ) : isPending || !data ? (
        <SkeletonRows count={4} />
      ) : (
        <GpodderForm key={formKey(data)} data={data} save={save} />
      )}
    </CollapsibleSection>
  );
}

export default GpodderSyncSection;
