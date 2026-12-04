import { useId } from 'react';
import { useNavigate } from 'react-router';
import { Modal, dialogFooterBtn } from './Modal';
import { AdSieveIcon } from './AdSieveIcon';
import { btnOutline, btnPrimary } from './buttonStyles';
import type { CommunityConsent } from '../api/community';

export const SHARE_LABEL = 'Share to AdSieve';

// The icon and word both Share buttons show.
export function ShareButtonContent({ label = 'Share' }: { label?: string }) {
  return <><AdSieveIcon />{label}</>;
}

// The Patterns header button's tooltip: its label, or why it is not ready.
export function shareButtonTitle(pending: boolean, failed: boolean): string {
  if (pending) return 'Checking AdSieve settings';
  return failed ? 'Could not check AdSieve settings.' : SHARE_LABEL;
}

// Shown instead of the submit flow when this instance does not contribute.
export function AdSieveShareInfoModal({ consent, onClose }: { consent: CommunityConsent | null; onClose: () => void }) {
  const titleId = useId();
  const navigate = useNavigate();
  return (
    <Modal
      onClose={onClose}
      ariaLabelledBy={titleId}
      panelClassName="max-w-md w-full"
      header={<h2 id={titleId} className="text-lg font-semibold text-foreground">Share to AdSieve</h2>}
      footer={(
        <div className="flex w-full justify-end gap-2 max-sm:[&>*]:flex-auto">
          <button type="button" onClick={onClose} className={`${dialogFooterBtn} ${btnOutline}`}>Cancel</button>
          <button type="button" onClick={() => navigate('/settings#adsieve')} className={`${dialogFooterBtn} ${btnPrimary}`}>
            Open AdSieve settings
          </button>
        </div>
      )}
    >
      <div className="p-4 space-y-3 text-sm text-foreground">
        <p>Sharing sends patterns you choose to the AdSieve server so other MinusPod instances can use them.</p>
        <p>
          {consent === 'receive' ? 'Your instance is set to receive only.'
            : consent === 'neither' ? 'AdSieve is off on this instance.'
              : 'Your instance has not chosen whether to use AdSieve yet.'}
        </p>
      </div>
    </Modal>
  );
}
