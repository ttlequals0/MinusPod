import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { SETUP_STATE_QUERY_KEY, saveBaseUrl, type SetupState } from '../api/setup';
import { getErrorMessage } from '../api/client';

interface Options {
  baseUrl: SetupState['baseUrl'];
  // Text to offer before the user types; defaults to the current address.
  start?: string;
  // Treat a default address as unsaved, so confirming it persists it.
  saveDefault?: boolean;
}

// Draft, save and error state for the feed address, shared by the setup step and Settings.
export function useFeedAddress({ baseUrl, start, saveDefault = false }: Options) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<string | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const value = draft ?? start ?? baseUrl.value;
  const fromEnv = baseUrl.source === 'env';
  const unchanged = fromEnv || (value.trim() === baseUrl.value && (baseUrl.source === 'saved' || !saveDefault));

  const save = async (): Promise<boolean> => {
    setError(null);
    setSaving(true);
    try {
      await saveBaseUrl(value.trim());
      await queryClient.invalidateQueries({ queryKey: ['status'] });
      void queryClient.invalidateQueries({ queryKey: SETUP_STATE_QUERY_KEY });
      setDraft(undefined);
      return true;
    } catch (err) {
      setError(getErrorMessage(err, 'Could not save the feed address. Try again.'));
      return false;
    } finally {
      setSaving(false);
    }
  };

  return {
    value,
    setValue: (v: string) => { setDraft(v); setError(null); },
    source: baseUrl.source,
    unchanged,
    dirty: draft !== undefined && !unchanged,
    error,
    saving,
    save,
  };
}
