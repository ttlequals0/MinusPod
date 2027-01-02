import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import Checkbox from '../../../components/Checkbox';
import { DemoDisabled } from '../../../components/DemoDisabled';
import { ConfirmModal, Modal, dialogFooterBtn } from '../../../components/Modal';
import { btnBase, btnDestructive, btnDestructiveOutline, btnOutline } from '../../../components/buttonStyles';
import { ApiError, getErrorMessage } from '../../../api/client';
import { devicesQueryKey, listDevices, removeDevice, type ClientDevice, type ClientProfile } from '../../../api/clientAdmin';
import { formatTimeAgo } from '../../../utils/format';
import { refreshProfile } from './refreshProfile';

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
  const refresh = () => refreshProfile(queryClient, profile.id);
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

export default function DevicesPanel({ profile }: { profile: ClientProfile }) {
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
