import { useEffect, useId, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { BookOpen } from 'lucide-react';
import CollapsibleSection from '../../components/CollapsibleSection';
import CulvertDisclosure from '../../components/CulvertDisclosure';
import ExternalLink from '../../components/ExternalLink';
import QueryError from '../../components/QueryError';
import { SkeletonRows } from '../../components/Skeleton';
import ToggleSwitch from '../../components/ToggleSwitch';
import { Badge } from '../../components/Badge';
import { ConfirmModal } from '../../components/Modal';
import { DemoDisabled } from '../../components/DemoDisabled';
import { ApiError, getApiErrorCode, getErrorMessage } from '../../api/client';
import {
  CULVERT_QUERY_KEY,
  disableCulvert,
  enableCulvert,
  invalidateCulvertDependents,
  isRotating,
  resetCulvertAddress,
  rotateCulvertSecret,
  setCulvertServerUrl,
  type CulvertSettings,
} from '../../api/culvert';
import { getSettings } from '../../api/settings';
import { btnBase, btnDestructiveOutline, btnGhost, btnPrimary, btnSecondary, touchTarget } from '../../components/buttonStyles';
import { focusRing, inputBase, invalidField, labelBase } from '../../components/fieldStyles';
import { subCard, subHeading } from '../../components/pageStyles';
import { useCulvertSettings } from '../../hooks/useCulvertSettings';
import { useIsMacApp } from '../../hooks/useIsMacApp';
import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';
import { IS_DEMO } from '../../demo/flag';
import { formatDateTime, formatElapsed } from '../../utils/format';
import { CULVERT_DOCS_URL } from '../../utils/culvertLinks';
import SavedBadge from './SavedBadge';
import { callout } from './syncFormParts';
import { STATE_TEXT, lastErrorText, rotationReasonText } from '../../utils/culvertStatusText';

const docsLink = `${touchTarget} gap-1 text-sm text-primary hover:underline whitespace-nowrap ${focusRing}`;

function actionError(error: unknown, fallback: string): string {
  const code = getApiErrorCode(error);
  if (code === 'crypto_unavailable') return 'Secret encryption is not set up, so Culvert cannot store its address.';
  if (code === 'identity_partial' || code === 'identity_unreadable') {
    return 'The stored address is damaged. Reset the address to create a new one.';
  }
  if (error instanceof ApiError && error.status === 429) return 'Too many changes. Try again later.';
  return getErrorMessage(error, fallback);
}

function CryptoMissing() {
  const isMacApp = useIsMacApp();
  return (
    <p role="note" className={callout}>
      {isMacApp ? (
        <>
          Secret encryption is not set up. Restart MinusPod from the menu bar, or open Settings &gt; Data and security &gt; Security to check encryption.{' '}
        </>
      ) : (
        <>
          Culvert needs secret encryption to store its address. Set <code className="font-mono">MINUSPOD_MASTER_PASSPHRASE</code> in
          the container environment and restart MinusPod, then come back here.{' '}
        </>
      )}
      <ExternalLink href={CULVERT_DOCS_URL} className={`underline hover:no-underline ${focusRing}`}>How to set it up</ExternalLink>
    </p>
  );
}

function StatusBlock({ data }: { data: CulvertSettings }) {
  const { status } = data;
  if (status.state === 'disabled') return null;
  const text = STATE_TEXT[status.state];
  const showError = status.lastError && status.state !== 'connected';
  return (
    <div className={`${subCard} p-3 space-y-2`} role="status" aria-label="Culvert connection">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={text.tone}>{text.label}</Badge>
        {status.lastConnectedAt && status.state !== 'connected' && (
          <span className="text-sm text-muted-foreground">Last connected {formatDateTime(status.lastConnectedAt)}</span>
        )}
      </div>
      <p className="text-sm text-foreground">{text.message}</p>
      {showError && <p className="text-sm text-muted-foreground">Last error: {lastErrorText(status.lastError!)}.</p>}
      {status.rotationPending && (
        <p className="text-sm text-muted-foreground">
          A secret rotation is waiting to be settled. MinusPod finishes it the next time it connects.
        </p>
      )}
    </div>
  );
}

function RotationNote({ data }: { data: CulvertSettings }) {
  const rotation = data.status.rotation;
  if (!rotation) return null;
  if (rotation.status !== 'done') return <p role="status" className="text-sm text-muted-foreground">Rotating the secret...</p>;
  const when = formatDateTime(rotation.finishedAt);
  if (rotation.outcome === 'rotated') return <p role="status" className="text-sm text-success">Secret rotated {when}.</p>;
  if (rotation.outcome === 'unknown') {
    return <p role="status" className="text-sm text-warning">The relay may already hold the new secret. The next connection settles it.</p>;
  }
  const lead = rotation.outcome === 'not_connected' ? 'Not connected, so the secret was not changed.' : 'Could not rotate the secret. The old one is still in use.';
  return <p role="alert" className="text-sm text-destructive">{lead}{rotationReasonText(rotation.reason)}</p>;
}

function AddressExpiry({ expiresAt }: { expiresAt: string | null }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 60_000);
    return () => clearInterval(timer);
  }, []);
  const deadline = expiresAt ? Date.parse(expiresAt) : NaN;
  const minutes = Math.ceil((deadline - now) / 60_000);
  const days = Math.floor(minutes / 1440);
  const remainder = minutes % 1440;
  const remaining = days > 0
    ? `${days}d${remainder > 0 ? ` ${formatElapsed(remainder * 60)}` : ''}`
    : formatElapsed(minutes * 60);
  return (
    <p className="text-sm text-muted-foreground" data-testid="culvert-expiry">
      {!Number.isFinite(deadline)
        ? 'Culvert is off. The expiry date is unknown. Turn it on to check whether your address still works.'
        : minutes <= 0
          ? 'Culvert is off. The recorded expiry date has passed. Turn it on to check whether your address still works.'
          : `Culvert is off. The relay keeps your address until ${formatDateTime(expiresAt)}. About ${remaining} remaining. Turn Culvert on before then to keep your remote URLs.`}
    </p>
  );
}

function CulvertForm({ data }: { data: CulvertSettings }) {
  const qc = useQueryClient();
  const urlId = useId();
  const [urlDraft, setUrlDraft] = useState<string | null>(null);
  const [confirmEnable, setConfirmEnable] = useState(false);
  const { data: appSettings } = useQuery({ queryKey: ['settings'], queryFn: getSettings });
  const [confirmReset, setConfirmReset] = useState(false);
  const [serverChange, setServerChange] = useState<string | null>(null);
  const [urlSaved, setUrlSaved] = useState(false);

  const url = urlDraft ?? data.serverUrl;
  useUnsavedChanges(urlDraft !== null && urlDraft !== data.serverUrl);

  // Remote URLs, key-carrying local URLs and sync warnings all depend on this state.
  const changed = (next: CulvertSettings) => {
    qc.setQueryData(CULVERT_QUERY_KEY, next);
    invalidateCulvertDependents(qc);
  };

  const enable = useMutation({ mutationFn: enableCulvert, onSuccess: (d) => { changed(d); setConfirmEnable(false); }, onError: () => setConfirmEnable(false) });
  const disable = useMutation({ mutationFn: disableCulvert, onSuccess: changed });
  const reset = useMutation({ mutationFn: resetCulvertAddress, onSuccess: (d) => { changed(d); setConfirmReset(false); }, onError: () => setConfirmReset(false) });
  const rotate = useMutation({ mutationFn: rotateCulvertSecret, onSuccess: changed });
  const saveUrl = useMutation({
    mutationFn: ({ serverUrl, confirm }: { serverUrl: string; confirm: boolean }) => setCulvertServerUrl(serverUrl, confirm),
    onSuccess: (d) => { changed(d); setUrlDraft(null); setServerChange(null); setUrlSaved(true); },
    onError: (e, vars) => {
      setUrlSaved(false);
      if (getApiErrorCode(e) === 'reset_required' && !vars.confirm) setServerChange(vars.serverUrl);
      else setServerChange(null);
    },
  });

  const rotating = rotate.isPending || isRotating(data.status.rotation);
  const blockedByCrypto = !data.cryptoReady && !data.enabled;
  const toggleError = enable.isError ? actionError(enable.error, 'Could not turn on Culvert.')
    : disable.isError ? actionError(disable.error, 'Could not turn off Culvert.') : null;
  const urlError = saveUrl.isError && !serverChange && getApiErrorCode(saveUrl.error) !== 'reset_required'
    ? actionError(saveUrl.error, 'Could not save the relay server.') : null;
  const backToDefault = serverChange === data.defaultServerUrl;
  const disabledWithAddress = !data.enabled && data.identityExists;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <p className="text-sm text-muted-foreground max-w-prose">
          Culvert gives each feed a public address that podcast apps can use from anywhere. It goes through a relay, so this server needs no open port.
        </p>
        <ExternalLink href={CULVERT_DOCS_URL} className={docsLink}>
          <BookOpen className="w-4 h-4" aria-hidden="true" />
          Culvert docs
        </ExternalLink>
      </div>

      {IS_DEMO ? (
        <p role="note" className="text-sm text-muted-foreground">Culvert is not available in the demo. It needs a running server that stays online.</p>
      ) : blockedByCrypto && <CryptoMissing />}

      <div>
        <label className="flex items-center gap-3 cursor-pointer">
          <DemoDisabled>
            <ToggleSwitch
              checked={data.enabled}
              disabled={disable.isPending || enable.isPending || blockedByCrypto}
              onChange={(on) => (on ? setConfirmEnable(true) : disable.mutate())}
              ariaLabel="Use Culvert"
            />
          </DemoDisabled>
          <span className="text-sm font-medium text-foreground">Use Culvert</span>
        </label>
        <p className="mt-2 text-sm text-muted-foreground">
          Turning it off keeps your address. Remote URLs stop working until you turn it back on.
        </p>
        {toggleError && <p role="alert" className="mt-2 text-sm text-destructive">{toggleError}</p>}
        {enable.isSuccess && enable.data.feedAuthTurnedOn && (
          <p role="status" className="mt-2 text-sm text-muted-foreground">
            Authenticated feeds were turned on. Local feed URLs now carry a key.
          </p>
        )}
      </div>

      {disabledWithAddress && <AddressExpiry expiresAt={data.status.expiresAt} />}

      {data.enabled && <StatusBlock data={data} />}

      <div className="pt-3 border-t border-border space-y-2">
        <label htmlFor={urlId} className={labelBase}>Relay server</label>
        <div className="flex flex-wrap items-center gap-2">
          <input
            id={urlId}
            type="url"
            aria-invalid={!!urlError}
            aria-describedby={urlError ? `${urlId}-error ${urlId}-help` : `${urlId}-help`}
            className={`${inputBase} ${invalidField} min-w-[14rem] flex-1 max-w-md`}
            value={url}
            onChange={(e) => { setUrlSaved(false); saveUrl.reset(); setUrlDraft(e.target.value); }}
          />
          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <DemoDisabled>
              <button
                type="button"
                className={`${btnBase} ${btnPrimary} shrink-0`}
                disabled={saveUrl.isPending || url.trim() === '' || url.trim() === data.serverUrl}
                onClick={() => saveUrl.mutate({ serverUrl: url.trim(), confirm: false })}
              >
                {saveUrl.isPending ? 'Saving...' : 'Save server'}
              </button>
            </DemoDisabled>
            <DemoDisabled>
              <button
                type="button"
                className={`${btnBase} ${btnSecondary} shrink-0`}
                disabled={saveUrl.isPending || !data.cryptoReady || data.serverUrl === data.defaultServerUrl}
                onClick={() => {
                  setUrlSaved(false);
                  saveUrl.reset();
                  saveUrl.mutate({ serverUrl: data.defaultServerUrl, confirm: false });
                }}
              >
                Reset to default
              </button>
            </DemoDisabled>
            {urlSaved && urlDraft === null && <SavedBadge />}
          </div>
        </div>
        {urlError && <p id={`${urlId}-error`} role="alert" className="text-sm text-destructive">{urlError}</p>}
        <p id={`${urlId}-help`} className="text-sm text-muted-foreground">
          Changing to a different relay server creates a new address, so every remote URL changes.
        </p>
      </div>

      {data.identityExists && (
        <div className="pt-3 border-t border-border space-y-3">
          <h4 className={subHeading}>Address</h4>
          <div className="flex flex-wrap items-center gap-2">
            <DemoDisabled>
              <button type="button" className={`${btnBase} ${btnDestructiveOutline}`} disabled={reset.isPending} onClick={() => setConfirmReset(true)}>
                {reset.isPending ? 'Resetting...' : 'Reset address'}
              </button>
            </DemoDisabled>
            {data.enabled && (
              <DemoDisabled>
                <button
                  type="button"
                  className={`${btnBase} ${btnGhost}`}
                  disabled={rotating || data.status.state !== 'connected'}
                  onClick={() => rotate.mutate()}
                >
                  {rotating ? 'Rotating secret...' : 'Rotate secret'}
                </button>
              </DemoDisabled>
            )}
          </div>
          <p className="text-sm text-muted-foreground">
            Reset address creates a new address and changes every remote URL. Rotate secret replaces the secret this server uses to prove it owns the address. Remote URLs stay the same.
          </p>
          {reset.isError && <p role="alert" className="text-sm text-destructive">{actionError(reset.error, 'Could not reset the address.')}</p>}
          {rotate.isError && <p role="alert" className="text-sm text-destructive">{actionError(rotate.error, 'Could not start a rotation.')}</p>}
          {data.enabled && <RotationNote data={data} />}
        </div>
      )}

      {confirmEnable && (
        <ConfirmModal
          title="Turn on Culvert?"
          confirmLabel="Turn on Culvert"
          busyLabel="Turning on..."
          destructive={false}
          pending={enable.isPending}
          onCancel={() => setConfirmEnable(false)}
          onConfirm={() => enable.mutate()}
        >
          <CulvertDisclosure
            feedAuthWillTurnOn={!data.feedAuthEnabled}
            officialRelay={data.serverUrl === data.defaultServerUrl}
            reviewLinksOn={!!appSettings?.reviewLinksInNotes?.value}
          />
        </ConfirmModal>
      )}
      {confirmReset && (
        <ConfirmModal
          title="Reset the Culvert address?"
          confirmLabel="Reset address"
          busyLabel="Resetting..."
          pending={reset.isPending}
          onCancel={() => setConfirmReset(false)}
          onConfirm={() => reset.mutate()}
        >
          <p>Every remote feed URL changes. Podcast apps that use a remote URL stop updating until you add the feeds again, for example from a remote OPML export.</p>
          <p>Local feed URLs do not change.</p>
        </ConfirmModal>
      )}
      {serverChange && (
        <ConfirmModal
          title={backToDefault ? 'Reset the relay server to the default?' : 'Change the relay server?'}
          confirmLabel={backToDefault ? 'Reset server' : 'Change server'}
          busyLabel="Saving..."
          pending={saveUrl.isPending}
          onCancel={() => setServerChange(null)}
          onConfirm={() => saveUrl.mutate({ serverUrl: serverChange, confirm: true })}
        >
          <p>
            {backToDefault ? 'The default relay server needs a new address, so every remote feed URL changes.' : 'A different relay server needs a new address, so every remote feed URL changes.'}
            {' '}Podcast apps that use a remote URL stop updating until you add the feeds again.
          </p>
          <p>The old server forgets the old address on its own.</p>
        </ConfirmModal>
      )}
    </div>
  );
}

function CulvertSection() {
  const { data, isPending, isError, isFetching, refetch } = useCulvertSettings();
  return (
    <CollapsibleSection
      title="Culvert (feed relay)"
      subtitle="Reach your feeds from anywhere without opening a port"
      anchorId="culvert"
      headerRight={<Badge tone="primary">Beta</Badge>}
    >
      {isError ? (
        <QueryError title="Could not load Culvert settings." onRetry={() => void refetch()} retrying={isFetching} />
      ) : isPending || !data ? (
        <SkeletonRows count={3} />
      ) : (
        <CulvertForm data={data} />
      )}
    </CollapsibleSection>
  );
}

export default CulvertSection;
