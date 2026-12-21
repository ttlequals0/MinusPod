import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
import { useNavigate } from 'react-router';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { SETUP_STATE_QUERY_KEY, acknowledgeEncryptionKey, completeSetup, type SetupState } from '../api/setup';
import { getErrorMessage } from '../api/client';
import { useAuth } from '../context/AuthContext';
import { CULVERT_QUERY_KEY, enableCulvert } from '../api/culvert';
import CulvertDisclosure from '../components/CulvertDisclosure';
import RadioCardGroup, { type RadioCardOption } from '../components/RadioCardGroup';
import { useCulvertSettings } from '../hooks/useCulvertSettings';
import { CULVERT_DOCS_URL, DOCS_URL } from '../utils/culvertLinks';
import ExternalLink from '../components/ExternalLink';
import { btnCardGhost, btnCardPrimary } from '../components/buttonStyles';
import Checkbox from '../components/Checkbox';
import { EncryptionKeyDisplay, useEncryptionKey } from '../components/EncryptionKeyField';
import { FeedAddressInput, defaultFeedAddress } from '../components/FeedAddress';
import { formErrorBox } from '../components/fieldStyles';
import SetupShell from '../components/SetupShell';
import { useFeedAddress } from '../hooks/useFeedAddress';

type StepName = 'access' | 'key' | 'finish';
type AccessChoice = 'culvert' | 'own' | 'local';

const CULVERT_CRYPTO_NOTE = 'Needs secret encryption. Set the master passphrase and restart to turn this on.';

function AddressForm({ state, onNext, help }: { state: SetupState; onNext: () => void; help: ReactNode }) {
  const address = useFeedAddress({ baseUrl: state.baseUrl, start: defaultFeedAddress(state.baseUrl), saveDefault: true });

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (address.unchanged || await address.save()) onNext();
  };

  return (
    <form onSubmit={submit} noValidate className="space-y-6">
      <FeedAddressInput
        id="setupFeedAddress"
        value={address.value}
        onChange={address.setValue}
        error={address.error}
        disabled={address.saving}
        source={address.source}
      />
      <p className="text-sm text-muted-foreground">{help}</p>
      <div className="space-y-2">
        <button type="submit" disabled={address.saving || !address.value.trim()} className={btnCardPrimary}>
          {address.saving ? 'Saving...' : address.unchanged ? 'Continue' : 'Save and continue'}
        </button>
        {!address.unchanged && (
          <button type="button" onClick={onNext} disabled={address.saving} className={btnCardGhost}>Skip for now</button>
        )}
      </div>
    </form>
  );
}

function CulvertChoice({ feedAuthEnabled, onNext }: { feedAuthEnabled: boolean; onNext: () => void }) {
  const queryClient = useQueryClient();
  const { data: culvert, isError } = useCulvertSettings();
  const enable = useMutation({
    mutationFn: enableCulvert,
    onSuccess: (data) => {
      queryClient.setQueryData(CULVERT_QUERY_KEY, data);
      for (const key of [['feeds'], ['feed'], ['settings'], ['episode'], ['status'], SETUP_STATE_QUERY_KEY]) {
        void queryClient.invalidateQueries({ queryKey: key });
      }
      onNext();
    },
  });
  return (
    <div className="space-y-6">
      <div className="space-y-3 text-sm text-foreground">
        <CulvertDisclosure
          feedAuthWillTurnOn={!feedAuthEnabled}
          mentionOpml={false}
          officialRelay={culvert !== undefined && culvert.serverUrl === culvert.defaultServerUrl}
        />
        <p className="text-muted-foreground">
          Culvert is in beta. <ExternalLink href={CULVERT_DOCS_URL}>How Culvert works</ExternalLink>
        </p>
      </div>
      {enable.isError && (
        <div role="alert" className={formErrorBox}>{getErrorMessage(enable.error, 'Could not turn on Culvert. Try again.')}</div>
      )}
      <button type="button" disabled={enable.isPending || isError || !culvert?.cryptoReady} onClick={() => enable.mutate()} className={btnCardPrimary}>
        {enable.isPending ? 'Turning on...' : 'Turn on Culvert and continue'}
      </button>
    </div>
  );
}

function AccessStep({ state, onNext }: { state: SetupState; onNext: () => void }) {
  const mac = state.baseUrl.source === 'app';
  const { data: culvert, isPending, isError } = useCulvertSettings();
  const [picked, setPicked] = useState<AccessChoice | null>(null);
  const culvertReady = !isError && culvert?.cryptoReady === true;

  // Only the Mac variant waits: it preselects Culvert when it is usable.
  if (mac && isPending) return <p role="status" className="text-sm text-muted-foreground">Checking whether Culvert is available...</p>;

  const fallback: AccessChoice = mac ? 'local' : state.baseUrl.source === 'saved' || state.baseUrl.source === 'env' ? 'own' : 'local';
  const choice = picked ?? (mac && culvertReady ? 'culvert' : fallback);

  const options: RadioCardOption<AccessChoice>[] = [
    {
      value: 'culvert',
      label: mac ? 'Culvert relay (suggested)' : 'Culvert relay',
      help: mac
        ? 'A public feed address your phone can reach outside your network.'
        : 'A public address with nothing to configure.',
      blocked: !culvertReady,
      note: isPending ? 'Checking availability...' : isError ? 'Could not load Culvert settings. Reload to try again.' : !culvertReady ? CULVERT_CRYPTO_NOTE : undefined,
    },
    ...(mac ? [] : [{
      value: 'own' as const,
      label: 'My own address',
      help: 'A reverse proxy or tunnel that you run.',
    }]),
    {
      value: 'local',
      label: 'Local network only',
      help: 'Works with apps that fetch on the device. Apps that fetch from their own servers, such as Pocket Casts, will not work.',
    },
  ];

  return (
    <div className="space-y-6">
      <RadioCardGroup name="feed-access" ariaLabel="How podcast apps reach MinusPod" value={choice} options={options} onChange={setPicked} />
      {choice === 'culvert' && <CulvertChoice feedAuthEnabled={culvert?.feedAuthEnabled ?? false} onNext={onNext} />}
      {choice === 'own' && (
        <AddressForm
          key="own"
          state={state}
          onNext={onNext}
          help={<>Use the public address of your reverse proxy or tunnel. <ExternalLink href={`${DOCS_URL}/security-and-storage/#cloudflare-tunnel`}>Cloudflare tunnel</ExternalLink> and <ExternalLink href={`${DOCS_URL}/security-and-storage/#feed-only-port`}>Feed-only port</ExternalLink> explain two ways to set one up.</>}
        />
      )}
      {choice === 'local' && !mac && (
        <AddressForm
          key="local"
          state={state}
          onNext={onNext}
          help={<>Use an address your devices can reach on your network. <ExternalLink href={`${DOCS_URL}/security-and-storage/#local-access`}>Local access</ExternalLink> has the details.</>}
        />
      )}
      {choice === 'local' && mac && (
        <div className="space-y-6">
          <p className="text-sm text-muted-foreground">
            MinusPod keeps using the address the app supplies: <span className="break-all font-mono text-xs text-foreground">{state.baseUrl.value}</span>.{' '}
            <ExternalLink href={`${DOCS_URL}/security-and-storage/#local-access`}>Local access</ExternalLink>
          </p>
          <button type="button" onClick={onNext} className={btnCardPrimary}>Continue</button>
        </div>
      )}
    </div>
  );
}

function KeyStep({ onNext }: { onNext: () => void }) {
  const queryClient = useQueryClient();
  const { isPasswordSet, refreshStatus } = useAuth();
  const { key, error: loadError, loading, load } = useEncryptionKey();
  // The server refuses the key until a password is set, so do not ask.
  useEffect(() => { if (isPasswordSet) load(); }, [isPasswordSet, load]);
  const keyError = isPasswordSet
    ? loadError
    : 'Set the application password before viewing the encryption key';
  const retry = isPasswordSet ? load : () => { void refreshStatus(); };
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!saved || !key) return;
    setError(null);
    setBusy(true);
    try {
      await acknowledgeEncryptionKey();
      void queryClient.invalidateQueries({ queryKey: SETUP_STATE_QUERY_KEY });
      onNext();
    } catch (err) {
      setError(getErrorMessage(err, 'Could not record that. Try again.'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="space-y-6">
      {key && <EncryptionKeyDisplay keyText={key} />}
      {loading && <p role="status" className="text-sm text-muted-foreground">Loading the encryption key...</p>}
      {keyError && <div role="alert" className={formErrorBox}>{keyError}</div>}
      <Checkbox checked={saved} onChange={setSaved} disabled={busy || !key} label="I saved this key" />
      {error && <div role="alert" className={formErrorBox}>{error}</div>}
      <div className="space-y-2">
        <button type="submit" disabled={!saved || !key || busy} className={btnCardPrimary}>
          {busy ? 'Saving...' : 'Continue'}
        </button>
        {keyError && (
          <>
            <button type="button" onClick={retry} className={btnCardGhost}>Try again</button>
            {/* Moves on without acknowledging, so the Settings reminder stays. */}
            <button type="button" onClick={onNext} className={btnCardGhost}>Skip for now</button>
          </>
        )}
      </div>
    </form>
  );
}

function FinishStep({ llmConfigured }: { llmConfigured: boolean }) {
  const { refreshStatus } = useAuth();
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const finish = async (openAi: boolean) => {
    setError(null);
    setBusy(true);
    try {
      await completeSetup();
      // Route first: the steps replace the app until the refreshed status reports setup complete.
      if (openAi) void navigate('/settings#llm-provider');
      await refreshStatus();
    } catch (err) {
      setError(getErrorMessage(err, 'Could not finish setup. Try again.'));
      setBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      {error && <div role="alert" className={formErrorBox}>{error}</div>}
      {llmConfigured ? (
        <button type="button" disabled={busy} onClick={() => void finish(false)} className={btnCardPrimary}>Finish</button>
      ) : (
        <div className="space-y-2">
          <button type="button" disabled={busy} onClick={() => void finish(true)} className={btnCardPrimary}>
            Finish and choose a provider
          </button>
          <button type="button" disabled={busy} onClick={() => void finish(false)} className={btnCardGhost}>Finish later</button>
        </div>
      )}
    </div>
  );
}

const TITLES: Record<StepName, string> = {
  access: 'Feed access',
  key: 'Save your encryption key',
  finish: 'Almost done',
};

function SetupSteps({ state }: { state: SetupState }) {
  // Fixed on first render so acknowledging the key does not change the step count.
  const [steps] = useState<StepName[]>(() => [
    'access' as const,
    ...(state.encryptionKey.source === 'generated' && !state.encryptionKey.backupAcknowledged ? ['key' as const] : []),
    'finish',
  ]);
  const [index, setIndex] = useState(0);
  const name = steps[index];
  const next = () => setIndex((i) => Math.min(i + 1, steps.length - 1));

  const intro: Record<StepName, string> = {
    access: 'Choose how your podcast apps reach MinusPod. You can change this later in Settings.',
    key: 'MinusPod uses this key to encrypt the provider API keys you save. You need it to restore an encrypted database backup. A copy is kept in your data folder.',
    finish: state.llmConfigured
      ? 'MinusPod is ready. You can change any of this later in Settings.'
      : 'MinusPod still needs an AI provider to find ads. You can choose one now or later in Settings.',
  };

  return (
    <SetupShell title={TITLES[name]} intro={intro[name]} step={{ index: index + 1, total: steps.length }}>
      {name === 'access' && <AccessStep state={state} onNext={next} />}
      {name === 'key' && <KeyStep onNext={next} />}
      {name === 'finish' && <FinishStep llmConfigured={state.llmConfigured} />}
    </SetupShell>
  );
}

export default SetupSteps;
