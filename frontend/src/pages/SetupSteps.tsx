import { useEffect, useState, FormEvent } from 'react';
import { useNavigate } from 'react-router';
import { useQueryClient } from '@tanstack/react-query';
import { SETUP_STATE_QUERY_KEY, acknowledgeEncryptionKey, completeSetup, type SetupState } from '../api/setup';
import { getErrorMessage } from '../api/client';
import { useAuth } from '../context/AuthContext';
import { btnCardGhost, btnCardPrimary } from '../components/buttonStyles';
import Checkbox from '../components/Checkbox';
import { EncryptionKeyDisplay, useEncryptionKey } from '../components/EncryptionKeyField';
import { FeedAddressInput, defaultFeedAddress } from '../components/FeedAddress';
import { formErrorBox } from '../components/fieldStyles';
import SetupShell from '../components/SetupShell';
import { useFeedAddress } from '../hooks/useFeedAddress';

type StepName = 'address' | 'key' | 'finish';

function AddressStep({ state, onNext }: { state: SetupState; onNext: () => void }) {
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
        autoFocus
      />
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
  address: 'Feed address',
  key: 'Save your encryption key',
  finish: 'Almost done',
};

function SetupSteps({ state }: { state: SetupState }) {
  // Fixed on first render so acknowledging the key does not change the step count.
  const [steps] = useState<StepName[]>(() => [
    ...(state.baseUrl.source === 'app' ? [] : ['address' as const]),
    ...(state.encryptionKey.source === 'generated' && !state.encryptionKey.backupAcknowledged ? ['key' as const] : []),
    'finish',
  ]);
  const [index, setIndex] = useState(0);
  const name = steps[index];
  const next = () => setIndex((i) => Math.min(i + 1, steps.length - 1));

  const intro: Record<StepName, string> = {
    address: 'Podcast apps use this address to reach MinusPod. It is written into every feed.',
    key: 'MinusPod uses this key to encrypt the provider API keys you save. You need it to restore an encrypted database backup. A copy is kept in your data folder.',
    finish: state.llmConfigured
      ? 'MinusPod is ready. You can change any of this later in Settings.'
      : 'MinusPod still needs an AI provider to find ads. You can choose one now or later in Settings.',
  };

  return (
    <SetupShell title={TITLES[name]} intro={intro[name]} step={{ index: index + 1, total: steps.length }}>
      {name === 'address' && <AddressStep state={state} onNext={next} />}
      {name === 'key' && <KeyStep onNext={next} />}
      {name === 'finish' && <FinishStep llmConfigured={state.llmConfigured} />}
    </SetupShell>
  );
}

export default SetupSteps;
