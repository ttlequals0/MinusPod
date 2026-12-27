import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';
import { useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useSyncFromQuery } from '../../hooks/useSyncFromQuery';
import { getNotificationTimezone, updateNotificationTimezone } from '../../api/settings';
import { getErrorMessage } from '../../api/client';
import { btnLg, btnPrimary } from '../../components/buttonStyles';
import { labelBase } from '../../components/fieldStyles';
import { DemoDisabled } from '../../components/DemoDisabled';
import { subCard } from '../../components/pageStyles';
import TimezoneCombobox from '../../components/TimezoneCombobox';

function TimezoneSettingsForm() {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<string | null>(null);

  const { data: settings, isLoading, isError } = useQuery({
    queryKey: ['notificationTimezone'],
    queryFn: getNotificationTimezone,
  });

  useSyncFromQuery(settings, (s, previous) => {
    if (draft === null || draft === previous?.timezone) setDraft(s.timezone);
  });
  const dirty = draft !== null && !!settings && draft !== settings.timezone;
  useUnsavedChanges(dirty);

  const saveMutation = useMutation({
    mutationFn: (timezone: string) => updateNotificationTimezone(timezone),
    onSuccess: (data) => {
      queryClient.setQueryData(['notificationTimezone'], data);
      setDraft(data.timezone);
    },
  });

  if (isError) {
    return <p className="text-sm text-destructive">Could not load the notification timezone.</p>;
  }
  if (isLoading || draft === null) {
    return <p className="text-sm text-muted-foreground">Loading timezone...</p>;
  }

  function handleSave(e: React.FormEvent) {
    e.preventDefault();
    if (draft) saveMutation.mutate(draft);
  }

  return (
    <form onSubmit={handleSave} className={`${subCard} space-y-3 p-4`}>
      <p id="notification-timezone-help" className="text-xs text-muted-foreground">
        Notifications also show times in this timezone, alongside UTC.
      </p>
      <div className="flex items-end gap-2 flex-wrap">
        <div className="w-full sm:w-auto">
          <label htmlFor="notification-timezone" className={labelBase}>
            Timezone
          </label>
          <TimezoneCombobox
            id="notification-timezone"
            value={draft}
            onChange={setDraft}
            disabled={saveMutation.isPending}
            describedBy={`notification-timezone-help${saveMutation.isError ? ' notification-timezone-error' : ''}`}
            className="w-full sm:w-72"
          />
        </div>
        <DemoDisabled>
          <button
            type="submit"
            disabled={saveMutation.isPending || !dirty}
            className={`${btnLg} ${btnPrimary}`}
          >
            {saveMutation.isPending ? 'Saving...' : 'Save timezone'}
          </button>
        </DemoDisabled>
      </div>
      {saveMutation.isError && (
        <div id="notification-timezone-error" role="alert" className="p-3 rounded-lg bg-destructive/10 text-destructive-on-tint text-sm">
          {getErrorMessage(saveMutation.error, 'Could not save timezone.')}
        </div>
      )}
    </form>
  );
}

export default TimezoneSettingsForm;
