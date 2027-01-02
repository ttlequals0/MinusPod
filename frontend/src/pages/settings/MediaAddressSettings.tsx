import { useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import ToggleSwitch from '../../components/ToggleSwitch';
import { ConfirmModal } from '../../components/Modal';
import { DemoDisabled } from '../../components/DemoDisabled';
import { btnBase, btnPrimary, btnSecondary } from '../../components/buttonStyles';
import { inputBase, invalidField, labelBase } from '../../components/fieldStyles';
import { subHeading } from '../../components/pageStyles';
import { getErrorMessage } from '../../api/client';
import {
  MEDIA_ADDRESS_QUERY_KEY, getMediaAddress, saveMediaAddress, testMediaAddress,
  type MediaAddressSettings as State, type MediaAddressTestResult,
} from '../../api/mediaAddress';
import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';

const KEY_WARNING = 'The media address receives every feed key in the links it serves. Enable this only for a host that you control.';

function hostOf(address: string): { origin: string; host: string } | null {
  try {
    const url = new URL(address);
    return { origin: url.origin, host: url.host };
  } catch {
    return null;
  }
}

function testMessage(r: MediaAddressTestResult): { text: string; ok: boolean } {
  switch (r.result) {
    case 'ok': return { text: 'Both addresses return the same status, type, and length.', ok: true };
    case 'mismatch': return { text: `The addresses answer differently: ${(r.differs ?? []).join(', ')}.`, ok: false };
    case 'unreachable': return {
      text: r.unreachable === 'server' ? 'The feed address did not answer from this server.' : 'The media address did not answer.',
      ok: false,
    };
    case 'no_file': return { text: 'No processed episode has a transcript or chapters file to test with.', ok: false };
    default: return { text: 'Save a media address first.', ok: false };
  }
}

function MediaAddressForm({ state }: { state: State }) {
  const queryClient = useQueryClient();
  const fromEnv = state.mediaAddress.source === 'env';
  const current = state.mediaAddress.value ?? '';
  const [draft, setDraft] = useState<string | undefined>(undefined);
  const [saved, setSaved] = useState(false);
  const [confirmKeys, setConfirmKeys] = useState(false);
  const [newHost, setNewHost] = useState<string | null>(null);
  const value = draft ?? current;
  const dirty = !fromEnv && draft !== undefined && draft.trim() !== current;
  useUnsavedChanges(dirty);

  const refresh = (next: State) => queryClient.setQueryData(MEDIA_ADDRESS_QUERY_KEY, next);
  const save = useMutation({
    mutationFn: (sendFeedKeys?: boolean) => saveMediaAddress({
      mediaAddress: value.trim() || null,
      ...(sendFeedKeys === undefined ? {} : { sendFeedKeys }),
    }),
    onSuccess: (next) => { refresh(next); setDraft(undefined); setSaved(true); setNewHost(null); },
  });
  const toggle = useMutation({
    mutationFn: (sendFeedKeys: boolean) => saveMediaAddress({ sendFeedKeys }),
    onSuccess: (next) => { refresh(next); setConfirmKeys(false); },
  });
  const test = useMutation({ mutationFn: testMediaAddress });
  const message = test.data ? testMessage(test.data) : null;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!dirty || save.isPending) return;
    const next = hostOf(value.trim());
    const before = hostOf(current);
    // Keys are on and the address moves to another origin: ask before they follow it.
    if (state.sendFeedKeys && next && next.origin !== before?.origin) setNewHost(next.host);
    else save.mutate(undefined);
  };
  const currentHost = hostOf(current)?.host ?? null;
  const onToggle = (checked: boolean) => (checked ? setConfirmKeys(true) : toggle.mutate(false));

  return (
    <div className="space-y-4">
      <form onSubmit={submit} noValidate className="space-y-3">
        <div>
          <h3 className={`${subHeading} mb-1`}>Media address</h3>
          <p className="text-sm text-muted-foreground">
            Episode files in feeds use this address instead of the feed address. Leave it empty to keep them on the feed address. Feed URLs and episode GUIDs do not change.
          </p>
        </div>
        <div>
          <label htmlFor="mediaAddress" className={labelBase}>Media address</label>
          <input
            type="url"
            id="mediaAddress"
            inputMode="url"
            autoComplete="off"
            spellCheck={false}
            readOnly={fromEnv}
            disabled={save.isPending}
            value={value}
            placeholder="https://media.example.com"
            onChange={(e) => { setDraft(e.target.value); setSaved(false); save.reset(); }}
            aria-invalid={save.isError ? true : undefined}
            aria-describedby={save.isError ? 'mediaAddress-help mediaAddress-error' : 'mediaAddress-help'}
            className={`${inputBase} ${invalidField} w-full ${fromEnv ? 'bg-muted text-muted-foreground' : ''}`}
          />
          <p id="mediaAddress-help" className="mt-1 text-sm text-muted-foreground">
            {fromEnv
              ? <>Set by <code className="font-mono text-xs bg-muted px-1 py-0.5 rounded">MEDIA_BASE_URL</code> in the environment, so it cannot be changed here.</>
              : 'Use the address of a proxy or CDN in front of this server, for example, https://media.example.com.'}
          </p>
          {save.isError && newHost === null && (
            <p id="mediaAddress-error" role="alert" className="mt-1 text-sm text-destructive">
              {getErrorMessage(save.error, 'Could not save the media address. Try again.')}
            </p>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-3">
          {!fromEnv && (
            <DemoDisabled>
              <button type="submit" disabled={!dirty || save.isPending} className={`${btnBase} ${btnPrimary}`}>
                {save.isPending ? 'Saving...' : 'Save media address'}
              </button>
            </DemoDisabled>
          )}
          <DemoDisabled>
            <button
              type="button"
              onClick={() => test.mutate()}
              disabled={test.isPending || dirty || !state.mediaAddress.value}
              className={`${btnBase} ${btnSecondary}`}
            >
              {test.isPending ? 'Testing...' : 'Test media address'}
            </button>
          </DemoDisabled>
          {saved && !dirty && <span role="status" className="text-sm text-success">Media address saved.</span>}
        </div>
        {(message || test.isError) && (
          <p role="status" className={`text-sm ${message?.ok ? 'text-success' : 'text-destructive'}`}>
            {message ? message.text : getErrorMessage(test.error, 'Could not run the test.')}
          </p>
        )}
      </form>

      <div>
        <label className="flex items-center gap-3 cursor-pointer">
          <DemoDisabled>
            <ToggleSwitch
              checked={state.sendFeedKeys}
              onChange={onToggle}
              disabled={toggle.isPending || (!state.sendFeedKeys && !currentHost)}
              ariaLabel="Send feed keys to the media address"
            />
          </DemoDisabled>
          <span className="text-sm font-medium text-foreground">Send feed keys to the media address</span>
        </label>
        <p className="mt-2 text-sm text-muted-foreground">
          If this is off, a feed that needs a key keeps its file links on the feed address.
          {!currentHost && !state.sendFeedKeys && ' Save a media address first.'}
        </p>
        {toggle.isError && !confirmKeys && (
          <p role="alert" className="mt-2 text-sm text-destructive">{getErrorMessage(toggle.error, 'Could not update setting.')}</p>
        )}
      </div>

      {newHost !== null && (
        <ConfirmModal
          title={`Send feed keys to ${newHost}?`}
          confirmLabel="Send keys"
          busyLabel="Saving..."
          alternateLabel="Save with keys off"
          pending={save.isPending}
          onCancel={() => { save.reset(); setNewHost(null); }}
          onAlternate={() => save.mutate(false)}
          onConfirm={() => save.mutate(true)}
        >
          <p>Feed keys are sent to the current media address. If this address is saved with keys on, {newHost} receives every feed key in the links it serves. Enable this only for a host that you control.</p>
          {save.isError && (
            <p role="alert" className="text-sm text-destructive">{getErrorMessage(save.error, 'Could not save the media address. Try again.')}</p>
          )}
        </ConfirmModal>
      )}

      {confirmKeys && (
        <ConfirmModal
          title="Send feed keys to the media address?"
          confirmLabel="Send keys"
          busyLabel="Saving..."
          pending={toggle.isPending}
          onCancel={() => { toggle.reset(); setConfirmKeys(false); }}
          onConfirm={() => toggle.mutate(true)}
        >
          <p>{currentHost ? `Feed keys will be sent to ${currentHost}. ` : ''}{KEY_WARNING}</p>
          {toggle.isError && (
            <p role="alert" className="text-sm text-destructive">{getErrorMessage(toggle.error, 'Could not update setting.')}</p>
          )}
        </ConfirmModal>
      )}
    </div>
  );
}

function MediaAddressSettings() {
  const { data } = useQuery({ queryKey: MEDIA_ADDRESS_QUERY_KEY, queryFn: getMediaAddress });
  if (!data || typeof data.sendFeedKeys !== 'boolean' || !data.mediaAddress) return null;
  return <MediaAddressForm state={data} />;
}

export default MediaAddressSettings;
