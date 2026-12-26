import { useId, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Modal, dialogFooterBtn } from './Modal';
import AdSieveConsentOptions from './AdSieveConsentOptions';
import { Badge } from './Badge';
import ExternalLink from './ExternalLink';
import { btnPrimary } from './buttonStyles';
import { tableLink } from './tableStyles';
import { getErrorMessage } from '../api/client';
import {
  COMMUNITY_SYNC_KEY, getCommunitySyncSettings, invalidateCommunitySync, updateCommunitySyncSettings,
  type CommunityConsent,
} from '../api/community';
import { IS_DEMO } from '../demo/flag';

const DOCS_URL = 'https://minuspod.app/docs/adsieve/';
const footerLink = `${tableLink} inline-flex items-center pointer-coarse:min-h-11 text-sm`;

// Asked once: shown only while consent is strictly null. Closing the dialog counts as Neither.
function AdSieveConsentDialog({ enabled }: { enabled: boolean }) {
  const qc = useQueryClient();
  const titleId = useId();
  const [choice, setChoice] = useState<CommunityConsent | null>(null);
  const { data } = useQuery({
    queryKey: COMMUNITY_SYNC_KEY,
    queryFn: getCommunitySyncSettings,
    enabled: enabled && !IS_DEMO,
  });
  const answer = useMutation({
    mutationFn: (consent: CommunityConsent) => updateCommunitySyncSettings({ consent }),
    onSuccess: () => invalidateCommunitySync(qc),
  });

  if (IS_DEMO || !data || data.consent !== null || answer.isSuccess) return null;
  const moved = data.consentPromptMoved;
  const close = () => { if (!answer.isPending) answer.mutate('neither'); };

  return (
    <Modal
      onClose={close}
      closeDisabled={answer.isPending}
      ariaLabelledBy={titleId}
      panelClassName="w-full max-w-lg max-h-[85dvh] flex flex-col text-card-foreground"
      header={(
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <h2 id={titleId} className="text-lg font-semibold">
            {moved ? 'AdSieve has a new server' : 'Use AdSieve patterns?'}
          </h2>
          {!moved && <Badge tone="primary">Beta</Badge>}
        </div>
      )}
      footer={(
        <div className="flex w-full flex-wrap items-center justify-between gap-x-4 gap-y-2">
          <ExternalLink href={DOCS_URL} className={footerLink}>How AdSieve works</ExternalLink>
          <button
            type="button"
            disabled={choice === null || answer.isPending}
            onClick={() => choice && answer.mutate(choice)}
            className={`${dialogFooterBtn} ${btnPrimary}`}
          >
            {answer.isPending ? 'Saving...' : 'Save choice'}
          </button>
        </div>
      )}
    >
      <div className="space-y-3 p-4">
        <p className="text-sm text-foreground">
          {moved
            ? 'Shared ad patterns come from AdSieve, a separate server. Patterns you already have keep working.'
            : 'AdSieve is a shared set of ad patterns that MinusPod users build together.'}
          {' '}Nothing is sent until you choose, and you can change this later in Settings.
        </p>
        <AdSieveConsentOptions
          name="adsieve-consent-prompt"
          value={choice}
          onChange={setChoice}
          cryptoReady={data.cryptoReady}
          disabled={answer.isPending}
        />
        {answer.isError && (
          <p role="alert" className="text-sm text-destructive">{getErrorMessage(answer.error, 'Could not save your choice.')}</p>
        )}
      </div>
    </Modal>
  );
}

export default AdSieveConsentDialog;
