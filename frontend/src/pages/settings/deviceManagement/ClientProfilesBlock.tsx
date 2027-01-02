import { useId, useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import ChevronCaret from '../../../components/ChevronCaret';
import DropdownMenu from '../../../components/DropdownMenu';
import { DemoDisabled } from '../../../components/DemoDisabled';
import { ConfirmModal, Modal, dialogFooterBtn } from '../../../components/Modal';
import { btnBase, btnOutline, btnPrimary } from '../../../components/buttonStyles';
import { focusRing, inputBase, invalidFieldBase, labelBase } from '../../../components/fieldStyles';
import { cardTitle, subHeading } from '../../../components/pageStyles';
import { badgeBase, tint } from '../../../components/badgeStyles';
import { tableBody, tableCard } from '../../../components/tableStyles';
import { getApiErrorCode, getErrorMessage } from '../../../api/client';
import {
  CLIENT_SETTINGS_QUERY_KEY, PROFILES_QUERY_KEY, createProfile, getClientSettings, resetProfileRequests, deleteProfile, listProfiles, profileLabel, removeAllDevices, updateProfile,
  type ClientProfile,
} from '../../../api/clientAdmin';
import DevicesPanel from './DevicesPanel';
import PairingDialog from './PairingDialog';
import { refreshProfile } from './refreshProfile';

const USERNAME_HELP = '5 to 32 characters: lowercase letters, digits, hyphens, underscores, and periods.';
const USERNAME_CODES = new Set(['invalid_username', 'username_taken']);

const countLabel = (n: number) => (n === 0 ? 'No devices' : n === 1 ? '1 device' : `${n} devices`);

// A username problem shows under the username field; anything else shows under the form.
function useProfileFormErrors(fallback: string) {
  const [usernameError, setUsernameError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const route = (e: unknown) => {
    const message = getErrorMessage(e, fallback);
    const code = getApiErrorCode(e);
    const forUsername = code !== undefined && USERNAME_CODES.has(code);
    setUsernameError(forUsername ? message : null);
    setError(forUsername ? null : message);
  };
  const clear = () => { setUsernameError(null); setError(null); };
  return { usernameError, error, route, clear, clearUsername: () => setUsernameError(null) };
}

function ProfileFields({ idPrefix, username, displayName, onUsername, onDisplayName, usernameError, disabled }: {
  idPrefix: string;
  username: string;
  displayName: string;
  onUsername: (v: string) => void;
  onDisplayName: (v: string) => void;
  usernameError: string | null;
  disabled: boolean;
}) {
  return (
    <>
      <div className="min-w-0">
        <label htmlFor={`${idPrefix}-username`} className={labelBase}>Username</label>
        <input
          id={`${idPrefix}-username`}
          type="text"
          value={username}
          maxLength={32}
          autoCapitalize="none"
          autoCorrect="off"
          spellCheck={false}
          disabled={disabled}
          aria-invalid={usernameError ? true : undefined}
          aria-describedby={`${idPrefix}-username-help${usernameError ? ` ${idPrefix}-username-error` : ''}`}
          onChange={(e) => onUsername(e.target.value)}
          placeholder="alex-k"
          className={`${inputBase} ${invalidFieldBase} w-full`}
        />
        <p id={`${idPrefix}-username-help`} className="mt-1 text-sm text-muted-foreground">{USERNAME_HELP}</p>
        {usernameError && <p id={`${idPrefix}-username-error`} role="alert" className="mt-1 text-sm text-destructive">{usernameError}</p>}
      </div>
      <div className="min-w-0">
        <label htmlFor={`${idPrefix}-display`} className={labelBase}>Display name (optional)</label>
        <input
          id={`${idPrefix}-display`}
          type="text"
          value={displayName}
          maxLength={64}
          disabled={disabled}
          onChange={(e) => onDisplayName(e.target.value)}
          placeholder="Alex"
          className={`${inputBase} w-full`}
        />
      </div>
    </>
  );
}

function AddProfileForm() {
  const queryClient = useQueryClient();
  const id = useId();
  const [username, setUsername] = useState('');
  const [displayName, setDisplayName] = useState('');
  const { usernameError, error, route, clear, clearUsername } = useProfileFormErrors('Could not add the profile.');

  const mutation = useMutation({
    mutationFn: () => createProfile(username.trim(), displayName.trim()),
    onSuccess: () => {
      setUsername('');
      setDisplayName('');
      clear();
      queryClient.invalidateQueries({ queryKey: PROFILES_QUERY_KEY });
    },
    onError: route,
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (username.trim() && !mutation.isPending) mutation.mutate();
  };

  return (
    <form onSubmit={submit} noValidate className="mt-4 space-y-3">
      <ProfileFields
        idPrefix={id}
        username={username}
        displayName={displayName}
        onUsername={(v) => { setUsername(v); clearUsername(); }}
        onDisplayName={setDisplayName}
        usernameError={usernameError}
        disabled={mutation.isPending}
      />
      <DemoDisabled>
        <button type="submit" disabled={mutation.isPending || !username.trim()} className={`${btnBase} ${btnPrimary}`}>
          {mutation.isPending ? 'Adding...' : 'Add profile'}
        </button>
      </DemoDisabled>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    </form>
  );
}

function RenameDialog({ profile, onClose }: { profile: ClientProfile; onClose: () => void }) {
  const queryClient = useQueryClient();
  const titleId = useId();
  const [username, setUsername] = useState(profile.username);
  const [displayName, setDisplayName] = useState(profile.displayName);
  const { usernameError, error, route, clearUsername } = useProfileFormErrors('Could not save the profile.');
  const changed = username.trim() !== profile.username || displayName.trim() !== profile.displayName;

  const mutation = useMutation({
    mutationFn: () => updateProfile(profile.id, {
      ...(username.trim() !== profile.username && { username: username.trim() }),
      ...(displayName.trim() !== profile.displayName && { displayName: displayName.trim() }),
    }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: PROFILES_QUERY_KEY });
      onClose();
    },
    onError: route,
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (changed && username.trim() && !mutation.isPending) mutation.mutate();
  };

  return (
    <Modal
      onClose={onClose}
      closeOnEscape={!mutation.isPending}
      closeDisabled={mutation.isPending}
      ariaLabelledBy={titleId}
      panelClassName="max-w-md w-full"
      header={<h2 id={titleId} className={cardTitle}>Rename profile</h2>}
      footer={(
        <div className="flex w-full justify-end gap-2 max-sm:[&>*]:flex-auto">
          <button type="button" onClick={onClose} disabled={mutation.isPending} className={`${dialogFooterBtn} ${btnOutline}`}>Cancel</button>
          <button type="submit" form={`${titleId}-form`} disabled={!changed || !username.trim() || mutation.isPending} className={`${dialogFooterBtn} ${btnPrimary}`}>
            {mutation.isPending ? 'Saving...' : 'Save'}
          </button>
        </div>
      )}
    >
      <form id={`${titleId}-form`} onSubmit={submit} noValidate className="p-4 space-y-3">
        <ProfileFields
          idPrefix={titleId}
          username={username}
          displayName={displayName}
          onUsername={(v) => { setUsername(v); clearUsername(); }}
          onDisplayName={setDisplayName}
          usernameError={usernameError}
          disabled={mutation.isPending}
        />
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      </form>
    </Modal>
  );
}

type RowDialog = 'pair' | 'rename' | 'delete' | 'removeAll' | 'resetRequests';

function requestsLabel(used: number, limit: number | undefined) {
  return limit === undefined ? `${used} ${used === 1 ? 'request' : 'requests'} today` : `${used} of ${limit} ${limit === 1 ? 'request' : 'requests'} today`;
}

function ProfileRow({ profile, isLast, requestLimit }: { profile: ClientProfile; isLast: boolean; requestLimit?: number }) {
  const queryClient = useQueryClient();
  const panelId = useId();
  const [open, setOpen] = useState(false);
  const [dialog, setDialog] = useState<RowDialog | null>(null);
  const name = profileLabel(profile);

  const deleteMutation = useMutation({
    mutationFn: () => deleteProfile(profile.id),
    onSuccess: () => {
      setDialog(null);
      queryClient.invalidateQueries({ queryKey: PROFILES_QUERY_KEY });
    },
  });
  const removeAllMutation = useMutation({
    mutationFn: () => removeAllDevices(profile.id),
    onSuccess: () => {
      setDialog(null);
      refreshProfile(queryClient, profile.id);
    },
  });
  const resetMutation = useMutation({
    mutationFn: () => resetProfileRequests(profile.id),
    onSuccess: () => {
      setDialog(null);
      queryClient.invalidateQueries({ queryKey: PROFILES_QUERY_KEY });
    },
  });
  const atLimit = requestLimit !== undefined && profile.requestsToday >= requestLimit;
  const show = (next: RowDialog) => {
    deleteMutation.reset();
    removeAllMutation.reset();
    resetMutation.reset();
    setDialog(next);
  };

  return (
    <li>
      <div className="flex flex-col gap-2 p-4 sm:flex-row sm:items-center sm:justify-between">
        <button
          type="button"
          aria-expanded={open}
          aria-controls={panelId}
          onClick={() => setOpen((v) => !v)}
          className={`flex min-h-11 min-w-0 flex-1 items-center justify-between gap-3 rounded text-left ${focusRing}`}
        >
          <span className="min-w-0">
            <span className="block break-words text-sm font-medium text-foreground">{name}</span>
            <span className="block break-all text-xs text-muted-foreground">Username: {profile.username}</span>
            <span className="block text-xs text-muted-foreground">{countLabel(profile.deviceCount)}</span>
            <span className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
              <span className="text-balance">{requestsLabel(profile.requestsToday, requestLimit)}</span>
              {atLimit && <span className={`${badgeBase} ${tint.warning}`}>Limit reached</span>}
            </span>
          </span>
          <span className="flex shrink-0 items-center gap-1.5 text-sm text-muted-foreground">
            {open ? 'Hide devices' : 'Show devices'}
            <ChevronCaret expanded={open} className="h-4 w-4" />
          </span>
        </button>
        <div className="flex items-center gap-2 max-sm:[&>*]:flex-1">
          <DemoDisabled>
            <button type="button" onClick={() => show('pair')} className={`${btnBase} ${btnPrimary}`}>Add a device</button>
          </DemoDisabled>
          <DropdownMenu
            triggerLabel="Actions"
            ariaLabel={`Actions for ${name}`}
            triggerClassName={`${btnBase} ${btnOutline} max-sm:w-full`}
            chevronClassName="w-3.5 h-3.5"
            align="right"
            items={[
              { title: 'Rename', onClick: () => show('rename') },
              { title: "Reset today's requests", onClick: () => show('resetRequests'), disabled: profile.requestsToday === 0 },
              { title: 'Remove all devices', onClick: () => show('removeAll'), disabled: profile.deviceCount === 0 },
              {
                title: 'Delete profile',
                destructive: true,
                disabled: isLast,
                tooltip: isLast ? 'The last profile cannot be deleted.' : undefined,
                onClick: () => show('delete'),
              },
            ]}
          />
        </div>
      </div>
      {open && <div id={panelId}><DevicesPanel profile={profile} /></div>}
      {dialog === 'pair' && <PairingDialog profileId={profile.id} profileName={name} onClose={() => { setDialog(null); refreshProfile(queryClient, profile.id); }} />}
      {dialog === 'rename' && <RenameDialog profile={profile} onClose={() => setDialog(null)} />}
      {dialog === 'delete' && (
        <ConfirmModal
          title="Delete profile?"
          confirmLabel="Delete profile"
          busyLabel="Deleting..."
          pending={deleteMutation.isPending}
          onCancel={() => setDialog(null)}
          onConfirm={() => deleteMutation.mutate()}
        >
          <p>
            {profile.deviceCount > 0
              ? `Deleting ${name} also removes its ${profile.deviceCount} ${profile.deviceCount === 1 ? 'device' : 'devices'}. This cannot be undone.`
              : `Deleting ${name} cannot be undone.`}
          </p>
          {deleteMutation.error && <p role="alert" className="text-destructive">{getErrorMessage(deleteMutation.error, 'Could not delete the profile.')}</p>}
        </ConfirmModal>
      )}
      {dialog === 'resetRequests' && (
        <ConfirmModal
          title="Reset today's requests?"
          confirmLabel="Reset requests"
          busyLabel="Resetting..."
          pending={resetMutation.isPending}
          onCancel={() => setDialog(null)}
          onConfirm={() => resetMutation.mutate()}
        >
          <p>Sets the requests that {name} made today to 0. The profile can request processing again immediately.</p>
          {resetMutation.error && <p role="alert" className="text-destructive">{getErrorMessage(resetMutation.error, 'Could not reset the requests.')}</p>}
        </ConfirmModal>
      )}
      {dialog === 'removeAll' && (
        <ConfirmModal
          title="Remove all devices?"
          confirmLabel="Remove all devices"
          busyLabel="Removing..."
          pending={removeAllMutation.isPending}
          onCancel={() => setDialog(null)}
          onConfirm={() => removeAllMutation.mutate()}
        >
          <p>All {profile.deviceCount} {profile.deviceCount === 1 ? 'device' : 'devices'} of {name} sign out. They can pair again with a new code.</p>
          {removeAllMutation.error && <p role="alert" className="text-destructive">{getErrorMessage(removeAllMutation.error, 'Could not remove the devices.')}</p>}
        </ConfirmModal>
      )}
    </li>
  );
}

function ClientProfilesBlock({ enabled = true }: { enabled?: boolean }) {
  const { data: profiles, isError, isLoading } = useQuery({ queryKey: PROFILES_QUERY_KEY, queryFn: listProfiles, enabled });
  const { data: settings } = useQuery({ queryKey: CLIENT_SETTINGS_QUERY_KEY, queryFn: getClientSettings, enabled });
  const requestLimit = settings?.limits.requestsPerDay;
  return (
    <div>
      <h3 className={`${subHeading} mb-1`}>Profiles</h3>
      <p className="text-sm text-muted-foreground mb-4">Each profile is one listener. A device pairs to a profile with a code.</p>
      {isError ? (
        <p role="alert" className="text-sm text-destructive">Could not load profiles.</p>
      ) : isLoading ? null : !profiles || profiles.length === 0 ? (
        <p className="text-sm text-muted-foreground">No profiles yet.</p>
      ) : (
        <ul className={`${tableCard} ${tableBody}`}>
          {profiles.map((p) => <ProfileRow key={p.id} profile={p} isLast={profiles.length === 1} requestLimit={requestLimit} />)}
        </ul>
      )}
      <AddProfileForm />
    </div>
  );
}

export default ClientProfilesBlock;
