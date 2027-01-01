import { useState } from 'react';
import { Check, Database, FileDown, X } from 'lucide-react';
import { useMutation, useQuery } from '@tanstack/react-query';
import LoadingSpinner from '../../components/LoadingSpinner';
import CollapsibleSection from '../../components/CollapsibleSection';
import ConfirmResetButton from './ConfirmResetButton';
import { ConfirmModal } from '../../components/Modal';
import { DemoDisabled } from '../../components/DemoDisabled';
import NumberInput from '../../components/NumberInput';
import { useCulvertActive } from '../../hooks/useCulvertSettings';
import AddressSelect from '../../components/AddressSelect';
import { exportOpml, downloadBackup } from '../../api/settings';
import { listProfiles, clearProfileListening, PROFILES_QUERY_KEY } from '../../api/clientAdmin';
import { clearSavedListening } from '../../hooks/useListeningProgress';
import { getErrorMessage } from '../../api/client';
import { useTransientState } from '../../hooks/useTransientState';
import { BYTES_PER_MB, formatStorage } from './settingsUtils';
import ConfigurationTransferSection from './ConfigurationTransferSection';
import { btnBase, btnDestructiveOutline, btnLg, btnSecondary } from '../../components/buttonStyles';
import { labelBase, selectBase } from '../../components/fieldStyles';
import { subHeading, subCard } from '../../components/pageStyles';
import { useIsMacApp } from '../../hooks/useIsMacApp';
import { plural } from '../../utils/format';


type ActionStatus = 'idle' | 'loading' | 'success' | 'error';

interface DataManagementSectionProps {
  onResetEpisodes: () => void;
  resetIsPending: boolean;
  resetData: { episodesRemoved: number; spaceFreedMb: number } | undefined;
  maxRssBytes: number;
  onMaxRssBytesChange: (bytes: number) => void;
}

function DataManagementSection({
  onResetEpisodes,
  resetIsPending,
  resetData,
  maxRssBytes,
  onMaxRssBytesChange,
}: DataManagementSectionProps) {
  const isMacApp = useIsMacApp();
  // 'loading' is set with ms=null (persists until the request settles);
  // 'success' auto-resets after the 3s default, 'error' after 5s.
  const [opmlStatus, setOpmlStatus] = useTransientState<ActionStatus>('idle', 3000);
  const [opmlError, setOpmlError] = useState('');
  const [backupStatus, setBackupStatus] = useTransientState<ActionStatus>('idle', 3000);
  const [backupError, setBackupError] = useState('');
  const [confirmClearListening, setConfirmClearListening] = useState(false);
  const [clearListeningResult, setClearListeningResult] = useState<string | null>(null);
  const [clearListeningError, setClearListeningError] = useState<string | null>(null);
  const [profileChoice, setProfileChoice] = useState('');
  const [positionsCleared, setPositionsCleared] = useTransientState<boolean>(false, 3000);

  const profilesQuery = useQuery({ queryKey: PROFILES_QUERY_KEY, queryFn: listProfiles, enabled: confirmClearListening });
  const profiles = profilesQuery.data;
  // One profile is preselected; with several, the choice is explicit.
  const selectedId = profileChoice || (profiles?.length === 1 ? String(profiles[0].id) : '');
  const selectedProfile = profiles?.find((profile) => String(profile.id) === selectedId);

  const clearListeningMutation = useMutation({
    mutationFn: (profileId: number) => clearProfileListening(profileId),
    onMutate: () => setClearListeningError(null),
    onSuccess: () => {
      setClearListeningResult(`Cleared listening data for ${selectedProfile?.displayName || selectedProfile?.username}.`);
      setConfirmClearListening(false);
    },
    onError: (err) => setClearListeningError(getErrorMessage(err, 'Could not clear listening data.')),
  });

  const closeClearListening = () => { setConfirmClearListening(false); setClearListeningError(null); setProfileChoice(''); };

  // The address choice exists only while Culvert is active; it applies to the modified export.
  const culvertActive = useCulvertActive();
  const [opmlAddress, setOpmlAddress] = useState<'local' | 'remote'>('local');
  const address = culvertActive ? opmlAddress : 'local';

  const handleExportOpml = async (mode: 'original' | 'modified' = 'original') => {
    setOpmlStatus('loading', null);
    setOpmlError('');
    try {
      await exportOpml(mode, undefined, mode === 'modified' ? address : 'local');
      setOpmlStatus('success');
    } catch (err) {
      setOpmlStatus('error', 5000);
      setOpmlError(getErrorMessage(err, 'Could not export OPML.'));
    }
  };

  const handleDownloadBackup = async (encrypted = true) => {
    setBackupStatus('loading', null);
    setBackupError('');
    try {
      await downloadBackup(encrypted);
      setBackupStatus('success');
    } catch (err) {
      setBackupStatus('error', 5000);
      const message = getErrorMessage(err, 'Could not download backup.');
      setBackupError(message === 'backup_encryption_unavailable'
        ? (isMacApp
          ? 'Encrypted backup unavailable. Restart MinusPod to set up encryption, or download plaintext below.'
          : 'Encrypted backup unavailable. Set MINUSPOD_MASTER_PASSPHRASE and restart, or download plaintext below.')
        : message);
    }
  };

  const renderStatusIndicator = (status: ActionStatus, error: string) => {
    if (status === 'loading') {
      return (
        <div role="status" className="flex items-center gap-2 mt-3">
          <LoadingSpinner inline className="w-4 h-4" />
          <span className="text-xs text-muted-foreground">Processing...</span>
        </div>
      );
    }
    if (status === 'success') {
      return (
        <div role="status" className="flex items-center gap-2 mt-3">
          <Check className="w-4 h-4 text-success" aria-hidden="true" />
          <span className="text-xs text-success">Downloaded.</span>
        </div>
      );
    }
    if (status === 'error' && error) {
      return (
        <div role="alert" className="flex items-center gap-2 mt-3">
          <X className="w-4 h-4 text-destructive" aria-hidden="true" />
          <span className="text-xs text-destructive">{error}</span>
        </div>
      );
    }
    return null;
  };

  return (
    <CollapsibleSection title="Data management" storageKey="settings-section-data-management" anchorId="data-management">
      <div className="grid grid-cols-1 sm:grid-cols-2 items-start gap-4">
        {/* OPML Export Card */}
        <div className={`${subCard} p-4 flex flex-col`}>
          <div className="flex items-start gap-3 mb-3">
            <div className="p-2 rounded bg-secondary shrink-0">
              <FileDown className="w-5 h-5 text-foreground" aria-hidden="true" />
            </div>
            <div className="flex-1 min-w-0">
              <h4 className={subHeading}>OPML export</h4>
              <p className="text-xs text-muted-foreground mt-1">
                Download your feed subscriptions as an OPML file. Modified feeds use MinusPod ad-free URLs; original feeds use upstream source URLs.
              </p>
            </div>
          </div>
          {culvertActive && (
            <div className="mb-3">
              <AddressSelect id="opml-address" label="Modified feeds use" value={opmlAddress} onChange={setOpmlAddress} />
              <p className="mt-1 text-xs text-muted-foreground">Remote addresses work from anywhere. Original feeds always use the upstream source URLs.</p>
            </div>
          )}
          <div className="grid grid-cols-2 items-stretch gap-2">
            {(['modified', 'original'] as const).map((mode) => (
              <button
                key={mode}
                type="button"
                className={`${btnBase} ${btnSecondary} h-full w-full`}
                disabled={opmlStatus === 'loading'}
                title={mode === 'modified' ? 'Download modified feeds as an OPML file' : 'Download original feeds as an OPML file'}
                onClick={() => handleExportOpml(mode)}
              >
                {mode === 'modified' ? 'Modified feeds' : 'Original feeds'}
              </button>
            ))}
          </div>
          {renderStatusIndicator(opmlStatus, opmlError)}
        </div>

        {/* Database Backup Card */}
        <div className={`${subCard} p-4 flex flex-col`}>
          <div className="flex items-start gap-3 mb-3">
            <div className="p-2 rounded bg-secondary shrink-0">
              <Database className="w-5 h-5 text-foreground" aria-hidden="true" />
            </div>
            <div className="flex-1 min-w-0">
              <h4 className={subHeading}>Database backup</h4>
              <p className="text-xs text-muted-foreground mt-1">
                Download feeds, episodes, patterns, sponsors, and settings. Encrypted download is the default.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => handleDownloadBackup(true)}
            disabled={backupStatus === 'loading'}
            className={`${btnBase} ${btnSecondary} mt-auto w-full`}
          >
            {backupStatus === 'loading' ? 'Preparing...' : 'Download encrypted backup'}
          </button>
          <div className="mt-3 rounded-lg border border-warning/40 bg-warning/10 p-3">
            <p className="text-xs text-warning-on-tint">
              This downloads the full database without file encryption. Protect the downloaded file.
            </p>
            <div className="mt-2">
              <ConfirmResetButton
                label="Download plaintext"
                ariaLabel="Download plaintext database backup"
                confirmHint="This downloads the full database without file encryption, including configured credentials and private feed URLs. Protect the downloaded file."
                busyLabel="Preparing..."
                disabled={backupStatus === 'loading'}
                onConfirm={() => handleDownloadBackup(false)}
                size="compact"
              />
            </div>
          </div>
          {renderStatusIndicator(backupStatus, backupError)}
        </div>

      </div>

      <ConfigurationTransferSection />

      <div className="mt-4 pt-4 border-t border-border">
        <label htmlFor="maxRssMb" className={labelBase}>
          Max RSS feed size (MB)
        </label>
        <div className="flex items-center gap-3">
          <NumberInput
            id="maxRssMb"
            value={Math.round(maxRssBytes / BYTES_PER_MB)}
            min={1}
            max={1048576}
            fallback={200}
            parse={(s) => parseInt(s, 10)}
            onCommit={(mb) => {
              // No backend ceiling (deliberately) and commit only real
              // edits: a focus/blur must not clamp or re-round an
              // env-configured value the user never touched.
              if (mb !== Math.round(maxRssBytes / BYTES_PER_MB)) onMaxRssBytesChange(mb * BYTES_PER_MB);
            }}
          />
          <span className="text-sm text-muted-foreground">MB (minimum 1)</span>
        </div>
        <p className="mt-2 text-sm text-muted-foreground">
          Upstream RSS feeds over this size are rejected during refresh. Default 200 MB.
        </p>
      </div>

      <div className="mt-4 pt-4 border-t border-border flex flex-wrap items-center gap-3">
        <ConfirmResetButton
          label="Reset all episodes"
          confirmHint="Deletes all downloaded and processed episode audio and resets episodes to Discovered. Feed settings and history are kept."
          isPending={resetIsPending}
          onConfirm={onResetEpisodes}
        />
        <DemoDisabled>
          <button
            type="button"
            onClick={() => { setClearListeningError(null); setClearListeningResult(null); setConfirmClearListening(true); }}
            disabled={clearListeningMutation.isPending}
            className={`${btnLg} ${btnDestructiveOutline}`}
          >
            {clearListeningMutation.isPending ? 'Clearing...' : 'Clear profile listening data'}
          </button>
        </DemoDisabled>
        <button
          type="button"
          onClick={() => { clearSavedListening(); setPositionsCleared(true); }}
          className={`${btnLg} ${btnDestructiveOutline}`}
        >
          Clear web player positions
        </button>
        {resetData && (
          <span role="status" className="text-sm text-muted-foreground">
            Reset {plural(resetData.episodesRemoved, 'episode')}, freed {formatStorage(resetData.spaceFreedMb ?? 0)}.
          </span>
        )}
        {clearListeningResult !== null && (
          <span role="status" className="text-sm text-muted-foreground">{clearListeningResult}</span>
        )}
        {positionsCleared && (
          <span role="status" className="text-sm text-muted-foreground">Cleared the positions saved in this browser.</span>
        )}
      </div>
      <p className="mt-2 text-sm text-muted-foreground">
        Profile data is what paired apps sync: progress, Up next, and statistics. The web player does not sync and saves its resume positions only in this browser.
      </p>

      {confirmClearListening && (
        <ConfirmModal
          title="Clear listening data?"
          confirmLabel="Clear listening data"
          busyLabel="Clearing..."
          pending={clearListeningMutation.isPending}
          confirmDisabled={!selectedProfile}
          onCancel={closeClearListening}
          onConfirm={() => { if (selectedProfile) clearListeningMutation.mutate(selectedProfile.id); }}
        >
          <p>Deletes the selected profile's progress, Up next, items, and statistics on the server. Paired apps lose them at their next sync.</p>
          {profilesQuery.isPending && <p role="status" className="text-muted-foreground">Loading profiles...</p>}
          {profilesQuery.isError && <p role="alert" className="text-destructive">Could not load profiles.</p>}
          {profiles && profiles.length === 0 && <p className="text-muted-foreground">No profiles exist.</p>}
          {profiles && profiles.length > 0 && (
            <div>
              <label htmlFor="clear-listening-profile" className={labelBase}>Profile</label>
              <select
                id="clear-listening-profile"
                value={selectedId}
                onChange={(event) => setProfileChoice(event.target.value)}
                className={`${selectBase} w-full min-w-0`}
              >
                {profiles.length > 1 && <option value="">Choose a profile</option>}
                {profiles.map((profile) => (
                  <option key={profile.id} value={String(profile.id)}>
                    {profile.displayName ? `${profile.displayName} (${profile.username})` : profile.username}
                  </option>
                ))}
              </select>
            </div>
          )}
          {clearListeningError && <p role="alert" className="text-sm text-destructive">{clearListeningError}</p>}
        </ConfirmModal>
      )}
    </CollapsibleSection>
  );
}

export default DataManagementSection;
