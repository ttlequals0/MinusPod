import { useMemo, useState } from 'react';
import { QrCode } from 'lucide-react';
import { QRCodeSVG } from 'qrcode.react';
import { Modal, dialogFooterBtn } from './Modal';
import { btnGhost, btnOutline, btnSecondary, touchTarget } from './buttonStyles';
import { focusRing } from './fieldStyles';
import { AndroidMark, AppleMark } from './PlatformMarks';
import CopyButton from './CopyButton';
import { feedDisplayTitle } from '../utils/feedTitle';
import type { Feed } from '../api/types';
import { useCulvertSettings } from '../hooks/useCulvertSettings';
import { addPageLink, isManualFollow, subscribeLink, type PhonePlatform } from '../utils/culvertLinks';

const PLATFORMS: { id: PhonePlatform; label: string; Mark: typeof AppleMark }[] = [
  { id: 'ios', label: 'iPhone or iPad', Mark: AppleMark },
  { id: 'android', label: 'Android', Mark: AndroidMark },
];

const TITLE_ID = 'remote-feed-qr-title';

interface DialogProps {
  feedTitle: string;
  remoteUrl: string;
  addPage?: boolean;
  onClose: () => void;
}

// The feed key is in the link, so the code is drawn in the browser and the link goes nowhere else.
export function RemoteFeedQrDialog({ feedTitle, remoteUrl, addPage = false, onClose }: DialogProps) {
  const [platform, setPlatform] = useState<PhonePlatform | null>(null);
  const current = PLATFORMS.find((p) => p.id === platform);
  const other = PLATFORMS[current === PLATFORMS[0] ? 1 : 0];
  const link = useMemo(() => (current ? subscribeLink(current.id, remoteUrl) : ''), [current, remoteUrl]);
  const manual = current ? isManualFollow(current.id, remoteUrl) : false;
  const addLink = addPage ? addPageLink(remoteUrl) : null;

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
        {addLink ? (
          <>
            <div className="mx-auto w-full max-w-64 rounded-lg bg-white">
              <QRCodeSVG
                value={addLink}
                size={256}
                level="M"
                marginSize={4}
                bgColor="#ffffff"
                fgColor="#000000"
                title={`QR code to add ${feedTitle} on your phone`}
                role="img"
                className="block h-auto w-full"
              />
            </div>
            <p className="text-sm text-muted-foreground">
              Scan with your phone&apos;s camera, then pick your podcast app.
            </p>
            <p className="text-xs text-muted-foreground">
              The code and link contain the feed key. Share them only with people who may listen.
            </p>
            <CopyButton text={remoteUrl} label="Copy link" variant="primary" hideIcon className={`${dialogFooterBtn} w-full`} labelClassName="text-sm" />
          </>
        ) : !current ? (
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
                value={link}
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
              {manual
                ? 'Scan with your phone\'s camera and copy the address. In Apple Podcasts, open Library, tap the menu (three dots), choose Follow a Show by URL and paste it.'
                : 'Scan with your phone\'s camera, then open the link in your podcast app.'}
            </p>
            <p className="text-xs text-muted-foreground">
              The code and link contain the feed key. Share them only with people who may listen.
            </p>
            <div className="flex flex-col gap-2 sm:flex-row">
              <button
                type="button"
                onClick={() => setPlatform(other.id)}
                className={`${dialogFooterBtn} ${btnOutline} sm:flex-1`}
              >
                Switch to {other.label}
              </button>
              <CopyButton text={remoteUrl} label="Copy link" variant="primary" hideIcon className={`${dialogFooterBtn} sm:flex-1`} labelClassName="text-sm" />
            </div>
          </>
        )}
      </div>
    </Modal>
  );
}

interface ButtonProps {
  feed: Pick<Feed, 'title' | 'titleOverride' | 'remoteFeedUrl'>;
  variant?: 'ghost' | 'secondary';
  className?: string;
}

function RemoteFeedQrControl({ feed, remoteUrl, variant, className }: Required<Pick<ButtonProps, 'variant' | 'className'>> & { feed: ButtonProps['feed']; remoteUrl: string }) {
  const [open, setOpen] = useState(false);
  const addPage = useCulvertSettings().data?.status?.addPage === true;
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
      {open && <RemoteFeedQrDialog feedTitle={feedDisplayTitle(feed)} remoteUrl={remoteUrl} addPage={addPage} onClose={() => setOpen(false)} />}
    </>
  );
}

// Renders nothing without a remote address, so Culvert off and demo mode show no QR control.
function RemoteFeedQrButton({ feed, variant = 'ghost', className = '' }: ButtonProps) {
  const remoteUrl = feed.remoteFeedUrl;
  if (!remoteUrl) return null;
  return <RemoteFeedQrControl feed={feed} remoteUrl={remoteUrl} variant={variant} className={className} />;
}

export default RemoteFeedQrButton;
