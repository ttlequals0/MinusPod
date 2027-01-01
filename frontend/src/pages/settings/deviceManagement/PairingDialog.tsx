import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { QRCodeSVG } from 'qrcode.react';
import { startPairing, type PairingCode } from '../../../api/clientAdmin';
import { getErrorMessage } from '../../../api/client';
import { Modal, dialogFooterBtn } from '../../../components/Modal';
import { btnOutline, btnPrimary } from '../../../components/buttonStyles';

export function formatCountdown(ms: number): string {
  const total = Math.max(0, Math.ceil(ms / 1000));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`;
}

function PairingDialog({ profileId, profileName, onClose }: { profileId: number; profileName: string; onClose: () => void }) {
  const titleId = useId();
  const [code, setCode] = useState<PairingCode | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [creating, setCreating] = useState(true);
  const [now, setNow] = useState(() => Date.now());
  const busy = useRef(false);

  const load = useCallback(async () => {
    if (busy.current) return;
    busy.current = true;
    try {
      setCode(await startPairing(profileId));
      setNow(Date.now());
    } catch (e) {
      setError(getErrorMessage(e, 'Could not create a pairing code.'));
    } finally {
      busy.current = false;
      setCreating(false);
    }
  }, [profileId]);

  const create = () => {
    if (busy.current) return;
    setCreating(true);
    setError(null);
    void load();
  };

  // Fetch once on open; state is set only after the request resolves.
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { void load(); }, [load]);

  const remaining = code ? code.expiresAt - now : 0;
  const expired = code !== null && remaining <= 0;
  useEffect(() => {
    if (!code || expired) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [code, expired]);

  return (
    <Modal
      onClose={onClose}
      closeOnBackdrop
      ariaLabelledBy={titleId}
      panelClassName="w-full max-w-sm flex flex-col text-card-foreground"
      header={(
        <div className="min-w-0">
          <h2 id={titleId} className="text-lg font-semibold">Add a device</h2>
          <p className="text-sm text-muted-foreground truncate" title={profileName}>{profileName}</p>
        </div>
      )}
      footer={(
        <div className="flex w-full justify-end gap-2 max-sm:[&>*]:flex-auto">
          <button
            type="button"
            onClick={create}
            disabled={creating}
            className={`${dialogFooterBtn} ${expired || (!code && error) ? btnPrimary : btnOutline}`}
          >
            {expired || (!code && error) ? 'Create a new code' : 'New code'}
          </button>
          <button type="button" onClick={onClose} className={`${dialogFooterBtn} ${expired ? btnOutline : btnPrimary}`}>Close</button>
        </div>
      )}
    >
      <div className="p-4 space-y-4">
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        {!code && creating && <p className="text-sm text-muted-foreground">Creating a code...</p>}
        {code && (
          <>
            <p className="text-sm text-muted-foreground">In the app, scan the code, or enter the username and PIN.</p>
            <div className={`mx-auto w-full max-w-48 rounded-lg bg-white ${expired ? 'opacity-30' : ''}`}>
              <QRCodeSVG
                value={JSON.stringify(code.qrPayload)}
                size={256}
                level="M"
                marginSize={4}
                bgColor="#ffffff"
                fgColor="#000000"
                title="QR code for pairing a device"
                role="img"
                className="block h-auto w-full"
              />
            </div>
            <dl className="grid grid-cols-[auto_1fr] items-baseline gap-x-4 gap-y-2 text-sm">
              <dt className="text-muted-foreground">Username</dt>
              <dd className="min-w-0 break-all font-mono text-foreground">{code.username}</dd>
              <dt className="text-muted-foreground">PIN</dt>
              <dd className={`font-mono text-3xl font-semibold tabular-nums tracking-[0.2em] ${expired ? 'text-muted-foreground line-through' : 'text-foreground'}`}>{code.pin}</dd>
            </dl>
            {expired ? (
              <p role="status" className="text-sm font-medium text-destructive">This code expired.</p>
            ) : (
              <p role="timer" className="text-sm font-medium text-foreground tabular-nums">Expires in {formatCountdown(remaining)}</p>
            )}
            <p className="text-xs text-muted-foreground">
              The QR code does not include the PIN. A new code replaces this one. Closing this window does not cancel the code.
            </p>
          </>
        )}
      </div>
    </Modal>
  );
}

export default PairingDialog;
