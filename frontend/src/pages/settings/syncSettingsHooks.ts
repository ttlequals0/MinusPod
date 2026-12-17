import { useState } from 'react';
import { useMutation, useQuery, useQueryClient, type QueryKey } from '@tanstack/react-query';
import { syncErrorText, type SyncNote } from './syncFormParts';

// The defaults block names exactly the writable fields.
export function pickWritable<S extends { defaults: object }>(d: S): S['defaults'] {
  return Object.fromEntries(Object.keys(d.defaults).map((k) => [k, d[k as keyof S]])) as S['defaults'];
}

export function writableKeys<S extends { defaults: object }>(d: S) {
  return Object.keys(d.defaults) as (keyof S['defaults'] & keyof S)[];
}

interface SettingsOptions<S, U> {
  queryKey: QueryKey;
  load: () => Promise<S>;
  update: (body: U) => Promise<S>;
  onSaved?: (updated: S, body: U) => void;
}

// A settings query that polls while a sync is pending, plus the explicit-save mutation.
export function useSyncSettings<S extends { status: { state: string } }, U>({ queryKey, load, update, onSaved }: SettingsOptions<S, U>) {
  const qc = useQueryClient();
  const save = useMutation({
    mutationFn: (body: U) => update(body),
    onSuccess: (updated, body) => {
      qc.setQueryData(queryKey, updated);
      onSaved?.(updated, body);
    },
  });
  const query = useQuery({
    queryKey,
    queryFn: load,
    refetchInterval: (q) => (q.state.data?.status.state === 'pending' ? 5_000 : false),
  });
  return { query, save };
}

// Sync now with its tone-coded result note; a run that did not happen is a warning, a failed one an error.
export function useSyncNow<R extends { ran: boolean; ok: boolean }>(run: () => Promise<R>, resultText: (r: R) => string, queryKey: QueryKey) {
  const qc = useQueryClient();
  const [note, setNote] = useState<SyncNote | null>(null);
  const mutation = useMutation({
    mutationFn: run,
    onSuccess: (r) => {
      setNote({ tone: !r.ran ? 'warning' : r.ok ? 'success' : 'error', text: resultText(r) });
      qc.invalidateQueries({ queryKey });
    },
    onError: (e: unknown) => setNote({ tone: 'error', text: syncErrorText(e) }),
  });
  return { note, isPending: mutation.isPending, start: () => { setNote(null); mutation.mutate(); } };
}
