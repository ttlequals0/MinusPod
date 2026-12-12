import type { CommunityConsent } from '../api/community';

interface Option {
  value: CommunityConsent;
  label: string;
  help: string;
}

const CONSENT_OPTIONS: Option[] = [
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

interface Props {
  name: string;
  value: CommunityConsent | null;
  onChange: (value: CommunityConsent) => void;
  cryptoReady: boolean;
  disabled?: boolean;
}

// Native radios stretched over their row, so the whole row is the 44 px target.
function AdSieveConsentOptions({ name, value, onChange, cryptoReady, disabled = false }: Props) {
  return (
    <div role="radiogroup" aria-label="AdSieve sharing" className="space-y-2">
      {CONSENT_OPTIONS.map((option) => {
        const blocked = option.value === 'contribute' && !cryptoReady;
        const off = disabled || blocked;
        const selected = value === option.value;
        return (
          <label
            key={option.value}
            className={`relative flex items-start gap-3 rounded-lg border px-3 py-2.5 transition-colors pointer-coarse:min-h-11 ${
              selected ? 'border-primary bg-primary/5' : 'border-border'
            } ${off ? 'opacity-60' : `cursor-pointer${selected ? '' : ' hover:bg-accent/40'}`}`}
          >
            <input
              type="radio"
              name={name}
              value={option.value}
              checked={selected}
              disabled={off}
              onChange={() => onChange(option.value)}
              className="peer absolute inset-0 m-0 h-full w-full cursor-pointer opacity-0 disabled:cursor-not-allowed"
            />
            <span
              aria-hidden="true"
              className={`mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full border-2 peer-focus-visible:ring-2 peer-focus-visible:ring-ring peer-focus-visible:ring-offset-1 peer-focus-visible:ring-offset-card ${selected ? 'border-primary' : 'border-muted-foreground/70'}`}
            >
              {selected && <span className="h-2 w-2 rounded-full bg-primary" />}
            </span>
            <span className="min-w-0">
              <span className="block text-sm font-medium text-foreground">{option.label}</span>
              <span className="block text-sm text-muted-foreground">{option.help}</span>
              {blocked && <span className="block text-sm text-warning">{CRYPTO_NOTE}</span>}
            </span>
          </label>
        );
      })}
    </div>
  );
}

export default AdSieveConsentOptions;
