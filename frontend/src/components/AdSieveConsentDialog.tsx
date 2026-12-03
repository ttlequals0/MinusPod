import { useId, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Modal, dialogFooterBtn } from './Modal';
import AdSieveConsentOptions from './AdSieveConsentOptions';
import { btnPrimary } from './buttonStyles';
import { tableLink } from './tableStyles';
import { getErrorMessage } from '../api/client';
import { getCommunitySyncSettings, updateCommunitySyncSettings, type CommunityConsent } from '../api/community';
import { IS_DEMO } from '../demo/flag';

const DOCS_URL = 'https://github.com/ttlequals0/MinusPod/blob/main/docs/adsieve.md';
const footerLink = `${tableLink} inline-flex items-center pointer-coarse:min-h-11 text-sm`;

// Asked once: shown only while consent is strictly null. Closing the dialog counts as Neither.
function AdSieveConsentDialog({ enabled }: { enabled: boolean }) {
  const qc = useQueryClient();
  const titleId = useId();
  const [choice, setChoice] = useState<CommunityConsent | null>(null);
  const { data } = useQuery({
    queryKey: ['communitySync'],
    queryFn: getCommunitySyncSettings,
    enabled: enabled && !IS_DEMO,
  });
  const answer = useMutation({
    mutationFn: (consent: CommunityConsent) => updateCommunitySyncSettings({ consent }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['communitySync'] });
      qc.invalidateQueries({ queryKey: ['communitySyncStatus'] });
      qc.invalidateQueries({ queryKey: ['status'] });
    },
  });

  if (IS_DEMO || !data || data.consent !== null || answer.isSuccess) return null;
  const moved = data.consentPromptMoved;
  const close = () => { if (!answer.isPending) answer.mutate('neither'); };

  return (
    <Modal
      onClose={close}
      closeOnBackdrop
      closeDisabled={answer.isPending}
      ariaLabelledBy={titleId}
      panelClassName="w-full max-w-lg max-h-[85dvh] flex flex-col text-card-foreground"
      header={(
        <h2 id={titleId} className="text-lg font-semibold">
          {moved ? 'AdSieve has a new server' : 'Use AdSieve patterns?'}
        </h2>
      )}
      footer={(
        <div className="flex w-full flex-wrap items-center justify-between gap-x-4 gap-y-2">
          <a href={DOCS_URL} target="_blank" rel="noopener noreferrer" className={footerLink}>How AdSieve works</a>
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
            ? 'Shared ad patterns now come from AdSieve, a separate server. The patterns you already have stay and keep working.'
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
