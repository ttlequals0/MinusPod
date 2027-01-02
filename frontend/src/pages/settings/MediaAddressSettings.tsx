import { useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import ToggleSwitch from '../../components/ToggleSwitch';
import { ConfirmModal } from '../../components/Modal';
import { DemoDisabled } from '../../components/DemoDisabled';
import { btnBase, btnPrimary, btnSecondary } from '../../components/buttonStyles';
import { FeedAddressInput } from '../../components/FeedAddress';
import { subHeading } from '../../components/pageStyles';
import { getErrorMessage } from '../../api/client';
import {
  MEDIA_ADDRESS_QUERY_KEY, getMediaAddress, saveMediaAddress, testMediaAddress,
  type MediaAddressSettings as State, type MediaAddressTestResult,
} from '../../api/mediaAddress';
import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';

const KEY_ADVICE = 'Enable this only for a host that you control.';
const KEY_WARNING = `The media address receives every feed key in the links it serves. ${KEY_ADVICE}`;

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
  // host is set when the address moves to a new origin; null when the switch is being turned on.
  const [confirm, setConfirm] = useState<{ host: string | null } | null>(null);
  const value = draft ?? current;
  const dirty = !fromEnv && draft !== undefined && draft.trim() !== current;
  useUnsavedChanges(dirty);

  const refresh = (next: State) => queryClient.setQueryData(MEDIA_ADDRESS_QUERY_KEY, next);
  const save = useMutation({
    mutationFn: (sendFeedKeys?: boolean) => saveMediaAddress({
      mediaAddress: value.trim() || null,
      ...(sendFeedKeys === undefined ? {} : { sendFeedKeys }),
    }),
    onSuccess: (next) => { refresh(next); setDraft(undefined); setConfirm(null); },
  });
  const toggle = useMutation({
    mutationFn: (sendFeedKeys: boolean) => saveMediaAddress({ sendFeedKeys }),
    onSuccess: (next) => { refresh(next); setConfirm(null); },
  });
  const test = useMutation({ mutationFn: testMediaAddress });
  const message = test.data ? testMessage(test.data) : null;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!dirty || save.isPending) return;
    const next = hostOf(value.trim());
    const before = hostOf(current);
    // Keys are on and the address moves to another origin: ask before they follow it.
    if (state.sendFeedKeys && next && next.origin !== before?.origin) setConfirm({ host: next.host });
    else save.mutate(undefined);
  };
  const currentHost = hostOf(current)?.host ?? null;
  const moving = confirm?.host != null;
  const active = moving ? save : toggle;
  const onToggle = (checked: boolean) => (checked ? setConfirm({ host: null }) : toggle.mutate(false));

  return (
    <div className="space-y-4">
      <form onSubmit={submit} noValidate className="space-y-3">
        <div>
          <h3 className={`${subHeading} mb-1`}>Media address</h3>
          <p className="text-sm text-muted-foreground">
            Episode files in feeds use this address instead of the feed address. Leave it empty to keep them on the feed address. Feed URLs and episode GUIDs do not change.
          </p>
        </div>
        <FeedAddressInput
          id="mediaAddress"
          label="Media address"
          envVar="MEDIA_BASE_URL"
          hint="Use the address of a proxy or CDN in front of this server, for example, https://media.example.com."
          placeholder="https://media.example.com"
          value={value}
          onChange={(next) => { setDraft(next); save.reset(); }}
          error={save.isError && !confirm ? getErrorMessage(save.error, 'Could not save the media address. Try again.') : null}
          disabled={save.isPending}
          source={fromEnv ? 'env' : 'saved'}
        />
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
          {save.isSuccess && !dirty && <span role="status" className="text-sm text-success">Media address saved.</span>}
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
        {toggle.isError && !confirm && (
          <p role="alert" className="mt-2 text-sm text-destructive">{getErrorMessage(toggle.error, 'Could not update setting.')}</p>
        )}
      </div>

      {confirm && (
        <ConfirmModal
          title={moving ? `Send feed keys to ${confirm.host}?` : 'Send feed keys to the media address?'}
          confirmLabel="Send keys"
          busyLabel="Saving..."
          alternate={moving ? { label: 'Save with keys off', onClick: () => save.mutate(false) } : undefined}
          pending={active.isPending}
          onCancel={() => { active.reset(); setConfirm(null); }}
          onConfirm={() => active.mutate(true)}
        >
          <p>
            {moving
              ? `Feed keys are sent to the current media address. If this address is saved with keys on, ${confirm.host} receives every feed key in the links it serves. ${KEY_ADVICE}`
              : `${currentHost ? `Feed keys will be sent to ${currentHost}. ` : ''}${KEY_WARNING}`}
          </p>
          {active.isError && (
            <p role="alert" className="text-sm text-destructive">
              {getErrorMessage(active.error, moving ? 'Could not save the media address. Try again.' : 'Could not update setting.')}
            </p>
          )}
        </ConfirmModal>
      )}
    </div>
  );
}

function MediaAddressSettings() {
  const { data } = useQuery({ queryKey: MEDIA_ADDRESS_QUERY_KEY, queryFn: getMediaAddress });
  if (!data) return null;
  return <MediaAddressForm state={data} />;
}

export default MediaAddressSettings;
