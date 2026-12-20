import { useState } from 'react';
import { QrCode } from 'lucide-react';
import { QRCodeSVG } from 'qrcode.react';
import { Modal, dialogFooterBtn } from './Modal';
import { btnGhost, btnOutline, btnPrimary, btnSecondary, touchTarget } from './buttonStyles';
import { focusRing } from './fieldStyles';
import { AndroidMark, AppleMark } from './PlatformMarks';
import { copyText } from '../utils/clipboard';
import { subscribeLink, type PhonePlatform } from '../utils/culvertLinks';
import { useTransientState } from '../hooks/useTransientState';

const PLATFORMS: { id: PhonePlatform; label: string; Mark: typeof AppleMark }[] = [
  { id: 'ios', label: 'iPhone or iPad', Mark: AppleMark },
  { id: 'android', label: 'Android', Mark: AndroidMark },
];

const TITLE_ID = 'remote-feed-qr-title';

interface DialogProps {
  feedTitle: string;
  remoteUrl: string;
  onClose: () => void;
}

// The feed key is in the link, so the code is drawn in the browser and the link goes nowhere else.
export function RemoteFeedQrDialog({ feedTitle, remoteUrl, onClose }: DialogProps) {
  const [platform, setPlatform] = useState<PhonePlatform | null>(null);
  const [copied, setCopied] = useTransientState(false, 2000);
  const [failed, setFailed] = useTransientState(false, 4000);
  const current = PLATFORMS.find((p) => p.id === platform) ?? null;
  const other = PLATFORMS.find((p) => p.id !== platform);

  const copy = async () => {
    setFailed(false);
    if (await copyText(remoteUrl)) setCopied(true);
    else setFailed(true);
  };

  return (
    <Modal
      onClose={onClose}
      closeOnBackdrop
      ariaLabelledBy={TITLE_ID}
      panelClassName="w-full max-w-sm max-h-[90vh] flex flex-col text-card-foreground"
      header={(
        <div className="min-w-0">
          <h2 id={TITLE_ID} className="text-lg font-semibold">Add to your phone</h2>
          <p className="text-sm text-muted-foreground truncate" title={feedTitle}>{feedTitle}</p>
        </div>
      )}
    >
      <div className="p-4 space-y-4">
        {current === null || platform === null ? (
          <>
            <p className="text-sm text-muted-foreground">Which phone are you adding this feed to?</p>
            <div className="grid gap-3">
              {PLATFORMS.map(({ id, label, Mark }) => (
                <button
                  key={id}
                  type="button"
                  onClick={() => setPlatform(id)}
                  className={`flex min-h-16 w-full items-center gap-3 rounded-lg border border-border px-4 py-3 text-left text-base font-medium transition-colors hover:bg-accent/40 ${focusRing}`}
                >
                  <Mark className="h-7 w-7 shrink-0" />
                  <span>{label}</span>
                </button>
              ))}
            </div>
          </>
        ) : (
          <>
            <p className="flex items-center gap-2 text-sm font-medium">
              <current.Mark className="h-5 w-5 shrink-0" />
              {current.label}
            </p>
            <div className="mx-auto w-full max-w-64 rounded-lg bg-white">
              <QRCodeSVG
                value={subscribeLink(platform, remoteUrl)}
                size={256}
                level="M"
                marginSize={4}
                bgColor="#ffffff"
                fgColor="#000000"
                title={`QR code to add ${feedTitle} on ${current.label}`}
                role="img"
                className="block h-auto w-full"
              />
            </div>
            <p className="text-sm text-muted-foreground">
              Scan with your phone&apos;s camera, then open the link in your podcast app.
            </p>
            <div className="flex flex-col gap-2 sm:flex-row">
              <button
                type="button"
                onClick={() => setPlatform(other?.id ?? null)}
                className={`${dialogFooterBtn} ${btnOutline} sm:flex-1`}
              >
                Switch to {other?.label}
              </button>
              <button type="button" onClick={() => void copy()} className={`${dialogFooterBtn} ${btnPrimary} sm:flex-1`}>
                {failed ? 'Copy failed' : copied ? 'Copied' : 'Copy link'}
              </button>
            </div>
            <span role="status" className="sr-only">{failed ? 'Copy failed. Try again.' : copied ? 'Copied' : ''}</span>
          </>
        )}
      </div>
    </Modal>
  );
}

interface ButtonProps {
  feedTitle: string;
  remoteUrl: string | null | undefined;
  variant?: 'ghost' | 'secondary';
  className?: string;
}

// Renders nothing without a remote address, so Culvert off and demo mode show no QR control.
function RemoteFeedQrButton({ feedTitle, remoteUrl, variant = 'ghost', className = '' }: ButtonProps) {
  const [open, setOpen] = useState(false);
  if (!remoteUrl) return null;
  const label = 'Show QR code for the remote feed';
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className={`${touchTarget} ${focusRing} shrink-0 rounded transition-colors ${variant === 'secondary' ? btnSecondary : btnGhost} ${className}`}
        title={label}
        aria-label={label}
      >
        <QrCode className="w-4 h-4" aria-hidden="true" />
      </button>
      {open && <RemoteFeedQrDialog feedTitle={feedTitle} remoteUrl={remoteUrl} onClose={() => setOpen(false)} />}
    </>
  );
}

export default RemoteFeedQrButton;
