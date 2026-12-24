import type { CommunityConsent } from '../api/community';
import { useIsMacApp } from '../hooks/useIsMacApp';
import RadioCardGroup, { type RadioCardOption } from './RadioCardGroup';

const CONSENT_OPTIONS: RadioCardOption<CommunityConsent>[] = [
  {
    value: 'receive',
    label: 'Receive patterns',
    help: 'Download shared patterns without an instance ID. Show lookups send a short hash prefix of the show ID.',
  },
  {
    value: 'contribute',
    label: 'Receive and contribute',
    help: 'Also vote and submit patterns with a random instance ID. A submission for one show includes its show ID.',
  },
  {
    value: 'neither',
    label: 'Neither',
    help: 'Do not contact AdSieve. Patterns already on this instance keep working.',
  },
];

const CRYPTO_NOTE = 'Needs secret encryption. Set the master passphrase and restart to turn this on.';
const CRYPTO_NOTE_MAC = 'Needs secret encryption. Restart MinusPod from the menu bar to finish setting it up.';

interface Props {
  name: string;
  value: CommunityConsent | null;
  onChange: (value: CommunityConsent) => void;
  cryptoReady: boolean;
  disabled?: boolean;
}

function AdSieveConsentOptions({ name, value, onChange, cryptoReady, disabled = false }: Props) {
  const isMacApp = useIsMacApp();
  const note = isMacApp ? CRYPTO_NOTE_MAC : CRYPTO_NOTE;
  const options = CONSENT_OPTIONS.map((option) => (
    option.value === 'contribute' && !cryptoReady ? { ...option, blocked: true, note } : option
  ));
  return <RadioCardGroup name={name} ariaLabel="AdSieve sharing" value={value} options={options} onChange={onChange} disabled={disabled} />;
}

export default AdSieveConsentOptions;
