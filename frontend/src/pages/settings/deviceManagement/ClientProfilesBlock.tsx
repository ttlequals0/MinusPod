import { useId, useMemo, useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import ChevronCaret from '../../../components/ChevronCaret';
import Checkbox from '../../../components/Checkbox';
import DropdownMenu from '../../../components/DropdownMenu';
import { DemoDisabled } from '../../../components/DemoDisabled';
import { ConfirmModal, Modal, dialogFooterBtn } from '../../../components/Modal';
import { btnBase, btnDestructive, btnDestructiveOutline, btnOutline, btnPrimary } from '../../../components/buttonStyles';
import { focusRing, inputBase, labelBase } from '../../../components/fieldStyles';
import { cardTitle, subHeading } from '../../../components/pageStyles';
import { tableBody, tableCard } from '../../../components/tableStyles';
import { ApiError, getApiErrorCode, getErrorMessage } from '../../../api/client';
import {
  PROFILES_QUERY_KEY, createProfile, deleteProfile, devicesQueryKey, listDevices, listProfiles,
  removeAllDevices, removeDevice, updateProfile, type ClientDevice, type ClientProfile,
} from '../../../api/clientAdmin';
import { formatTimeAgo } from '../../../utils/format';
import PairingDialog from './PairingDialog';

const USERNAME_HELP = '5 to 32 characters: lowercase letters, digits, hyphens, underscores, and periods.';
const USERNAME_CODES = new Set(['invalid_username', 'username_taken']);

const profileName = (p: ClientProfile) => p.displayName || p.username;
const countLabel = (n: number) => (n === 0 ? 'No devices' : n === 1 ? '1 device' : `${n} devices`);

// Every device that was paired, directly or through another device, by the given one.
export function pairedDescendants(devices: ClientDevice[], deviceId: string): ClientDevice[] {
  const found: ClientDevice[] = [];
  const seen = new Set([deviceId]);
  const queue = [deviceId];
  while (queue.length) {
    const parent = queue.shift();
    for (const d of devices) {
      if (d.pairedBy.deviceId === parent && !seen.has(d.deviceId)) {
        seen.add(d.deviceId);
        found.push(d);
        queue.push(d.deviceId);
      }
    }
  }
  return found;
}

function pairedByText(d: ClientDevice): string {
  const { source, deviceName } = d.pairedBy;
  if (source === 'web_ui') return 'Paired from this page';
  if (source === 'migration') return 'Added during an upgrade';
  return deviceName ? `Paired by ${deviceName}` : 'Paired by another device';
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
          className={`${inputBase} w-full aria-invalid:border-destructive aria-invalid:ring-2 aria-invalid:ring-destructive`}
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
  const [usernameError, setUsernameError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const mutation = useMutation({
    mutationFn: () => createProfile(username.trim(), displayName.trim()),
    onSuccess: () => {
      setUsername('');
      setDisplayName('');
      setUsernameError(null);
      setError(null);
      queryClient.invalidateQueries({ queryKey: PROFILES_QUERY_KEY });
    },
    onError: (e) => {
      const message = getErrorMessage(e, 'Could not add the profile.');
      const code = getApiErrorCode(e);
      setUsernameError(code && USERNAME_CODES.has(code) ? message : null);
      setError(code && USERNAME_CODES.has(code) ? null : message);
    },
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
        onUsername={(v) => { setUsername(v); setUsernameError(null); }}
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
  const [usernameError, setUsernameError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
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
    onError: (e) => {
      const message = getErrorMessage(e, 'Could not save the profile.');
      const code = getApiErrorCode(e);
      setUsernameError(code && USERNAME_CODES.has(code) ? message : null);
      setError(code && USERNAME_CODES.has(code) ? null : message);
    },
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
          onUsername={(v) => { setUsername(v); setUsernameError(null); }}
          onDisplayName={setDisplayName}
          usernameError={usernameError}
          disabled={mutation.isPending}
        />
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      </form>
    </Modal>
  );
}

function RemoveDeviceDialog({ profile, device, devices, onClose }: {
  profile: ClientProfile;
  device: ClientDevice;
  devices: ClientDevice[];
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const known = useMemo(() => pairedDescendants(devices, device.deviceId), [devices, device.deviceId]);
  const [withPaired, setWithPaired] = useState(false);
  const [leftover, setLeftover] = useState<ClientDevice[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: devicesQueryKey(profile.id) });
    queryClient.invalidateQueries({ queryKey: PROFILES_QUERY_KEY });
  };
  const mutation = useMutation({
    mutationFn: () => removeDevice(profile.id, device.deviceId, withPaired),
    onSuccess: (result) => {
      refresh();
      if (result.pairedDevices.length > 0) setLeftover(result.pairedDevices);
      else onClose();
    },
    onError: (e) => setError(getErrorMessage(e, 'Could not remove the device.')),
  });
  const removeLeftover = useMutation({
    // Removing one device with its paired devices can already take out a later entry.
    mutationFn: async (list: ClientDevice[]) => {
      for (const d of list) {
        try {
          await removeDevice(profile.id, d.deviceId, true);
        } catch (e) {
          if (!(e instanceof ApiError && e.status === 404)) throw e;
        }
      }
    },
    onSuccess: () => {
      refresh();
      onClose();
    },
    onError: (e) => {
      refresh();
      setError(getErrorMessage(e, 'Could not remove the devices.'));
    },
  });

  if (leftover) {
    return (
      <Modal
        onClose={onClose}
        closeOnEscape={!removeLeftover.isPending}
        closeDisabled={removeLeftover.isPending}
        ariaLabel="Remove the devices it paired?"
        panelClassName="max-w-md w-full"
        header={<h2 className="min-w-0 break-words text-lg font-semibold text-foreground">Remove the devices it paired?</h2>}
        footer={(
          <div className="flex w-full justify-end gap-2 max-sm:[&>*]:flex-auto">
            <button type="button" onClick={onClose} disabled={removeLeftover.isPending} className={`${dialogFooterBtn} ${btnOutline}`}>Keep devices</button>
            <button type="button" onClick={() => removeLeftover.mutate(leftover)} disabled={removeLeftover.isPending} className={`${dialogFooterBtn} ${btnDestructive}`}>
              {removeLeftover.isPending ? 'Removing...' : 'Remove devices'}
            </button>
          </div>
        )}
      >
        <div className="p-4 space-y-3 text-sm text-foreground">
          <p>{device.name} was removed. It paired these devices, which are still signed in:</p>
          <ul className="list-disc pl-5 space-y-0.5">
            {leftover.map((d) => <li key={d.deviceId} className="break-words">{d.name}</li>)}
          </ul>
          {error && <p role="alert" className="text-destructive">{error}</p>}
        </div>
      </Modal>
    );
  }

  return (
    <ConfirmModal
      title="Remove device?"
      confirmLabel={withPaired ? 'Remove devices' : 'Remove device'}
      busyLabel="Removing..."
      pending={mutation.isPending}
      onCancel={onClose}
      onConfirm={() => mutation.mutate()}
    >
      <p>{device.name} signs out and stops syncing. It can pair again with a new code.</p>
      {known.length > 0 && (
        <>
          <p>{device.name} paired these devices:</p>
          <ul className="list-disc pl-5 space-y-0.5">
            {known.map((d) => <li key={d.deviceId} className="break-words">{d.name}</li>)}
          </ul>
        </>
      )}
      <Checkbox checked={withPaired} onChange={setWithPaired} label="Also remove the devices it paired" />
      {error && <p role="alert" className="text-destructive">{error}</p>}
    </ConfirmModal>
  );
}

function DevicesPanel({ profile }: { profile: ClientProfile }) {
  const [removing, setRemoving] = useState<ClientDevice | null>(null);
  const { data: devices, isError, isLoading } = useQuery({
    queryKey: devicesQueryKey(profile.id),
    queryFn: () => listDevices(profile.id),
  });
  return (
    <div className="border-t border-border bg-muted/40">
      {isLoading ? (
        <p className="p-4 text-sm text-muted-foreground">Loading devices...</p>
      ) : isError || !devices ? (
        <p role="alert" className="p-4 text-sm text-destructive">Could not load devices.</p>
      ) : devices.length === 0 ? (
        <p className="p-4 text-sm text-muted-foreground">No devices are paired with this profile.</p>
      ) : (
        <ul className="divide-y divide-border">
          {devices.map((d) => {
            const app = [d.appId, d.appVersion].filter(Boolean).join(' ');
            return (
              <li key={d.deviceId} className="flex items-center justify-between gap-3 px-4 py-3">
                <div className="min-w-0 text-sm">
                  <p className="break-words font-medium text-foreground">{d.name}</p>
                  {app && <p className="break-all font-mono text-xs text-muted-foreground">{app}</p>}
                  <p className="text-xs text-muted-foreground">
                    {d.lastSeenAt ? `Last seen ${formatTimeAgo(new Date(d.lastSeenAt).toISOString())}` : 'Never seen'}
                  </p>
                  <p className="text-xs text-muted-foreground break-words">{pairedByText(d)}</p>
                </div>
                <DemoDisabled>
                  <button
                    type="button"
                    onClick={() => setRemoving(d)}
                    aria-label={`Remove ${d.name}`}
                    className={`${btnBase} ${btnDestructiveOutline} shrink-0`}
                  >
                    Remove
                  </button>
                </DemoDisabled>
              </li>
            );
          })}
        </ul>
      )}
      {removing && devices && (
        <RemoveDeviceDialog profile={profile} device={removing} devices={devices} onClose={() => setRemoving(null)} />
      )}
    </div>
  );
}

function ProfileRow({ profile, isLast }: { profile: ClientProfile; isLast: boolean }) {
  const queryClient = useQueryClient();
  const panelId = useId();
  const [open, setOpen] = useState(false);
  const [pairing, setPairing] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [removingAll, setRemovingAll] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const name = profileName(profile);

  const deleteMutation = useMutation({
    mutationFn: () => deleteProfile(profile.id),
    onSuccess: () => {
      setDeleting(false);
      queryClient.invalidateQueries({ queryKey: PROFILES_QUERY_KEY });
    },
    onError: (e) => setError(getErrorMessage(e, 'Could not delete the profile.')),
  });
  const removeAllMutation = useMutation({
    mutationFn: () => removeAllDevices(profile.id),
    onSuccess: () => {
      setRemovingAll(false);
      queryClient.invalidateQueries({ queryKey: devicesQueryKey(profile.id) });
      queryClient.invalidateQueries({ queryKey: PROFILES_QUERY_KEY });
    },
    onError: (e) => setError(getErrorMessage(e, 'Could not remove the devices.')),
  });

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
          </span>
          <span className="flex shrink-0 items-center gap-1.5 text-sm text-muted-foreground">
            {open ? 'Hide devices' : 'Show devices'}
            <ChevronCaret expanded={open} className="h-4 w-4" />
          </span>
        </button>
        <div className="flex items-center gap-2 max-sm:[&>*]:flex-1">
          <DemoDisabled>
            <button type="button" onClick={() => setPairing(true)} className={`${btnBase} ${btnPrimary}`}>Add a device</button>
          </DemoDisabled>
          <DropdownMenu
            triggerLabel="Actions"
            ariaLabel={`Actions for ${name}`}
            triggerClassName={`${btnBase} ${btnOutline} max-sm:w-full`}
            chevronClassName="w-3.5 h-3.5"
            align="right"
            items={[
              { title: 'Rename', onClick: () => { setError(null); setRenaming(true); } },
              { title: 'Remove all devices', onClick: () => { setError(null); setRemovingAll(true); }, disabled: profile.deviceCount === 0 },
              {
                title: 'Delete profile',
                destructive: true,
                disabled: isLast,
                tooltip: isLast ? 'The last profile cannot be deleted.' : undefined,
                onClick: () => { setError(null); setDeleting(true); },
              },
            ]}
          />
        </div>
      </div>
      {open && <div id={panelId}><DevicesPanel profile={profile} /></div>}
      {pairing && <PairingDialog profileId={profile.id} profileName={name} onClose={() => { setPairing(false); queryClient.invalidateQueries({ queryKey: devicesQueryKey(profile.id) }); queryClient.invalidateQueries({ queryKey: PROFILES_QUERY_KEY }); }} />}
      {renaming && <RenameDialog profile={profile} onClose={() => setRenaming(false)} />}
      {deleting && (
        <ConfirmModal
          title="Delete profile?"
          confirmLabel="Delete profile"
          busyLabel="Deleting..."
          pending={deleteMutation.isPending}
          onCancel={() => setDeleting(false)}
          onConfirm={() => deleteMutation.mutate()}
        >
          <p>
            {profile.deviceCount > 0
              ? `Deleting ${name} also removes its ${profile.deviceCount} ${profile.deviceCount === 1 ? 'device' : 'devices'}. This cannot be undone.`
              : `Deleting ${name} cannot be undone.`}
          </p>
          {error && <p role="alert" className="text-destructive">{error}</p>}
        </ConfirmModal>
      )}
      {removingAll && (
        <ConfirmModal
          title="Remove all devices?"
          confirmLabel="Remove all devices"
          busyLabel="Removing..."
          pending={removeAllMutation.isPending}
          onCancel={() => setRemovingAll(false)}
          onConfirm={() => removeAllMutation.mutate()}
        >
          <p>All {profile.deviceCount} {profile.deviceCount === 1 ? 'device' : 'devices'} of {name} sign out. They can pair again with a new code.</p>
          {error && <p role="alert" className="text-destructive">{error}</p>}
        </ConfirmModal>
      )}
    </li>
  );
}

function ClientProfilesBlock({ enabled = true }: { enabled?: boolean }) {
  const { data: profiles, isError, isLoading } = useQuery({ queryKey: PROFILES_QUERY_KEY, queryFn: listProfiles, enabled });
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
          {profiles.map((p) => <ProfileRow key={p.id} profile={p} isLast={profiles.length === 1} />)}
        </ul>
      )}
      <AddProfileForm />
    </div>
  );
}

export default ClientProfilesBlock;
