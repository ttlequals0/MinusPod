import { useQuery } from '@tanstack/react-query';
import { getUpdateCheckSettings, getUpdateStatus } from '../api/updates';
import { useUiPref, useUiPrefsHydrated } from '../utils/uiPrefs';
import { focusRing } from './fieldStyles';

export default function UpdateBanner() {
  const hydrated = useUiPrefsHydrated();
  const [dismissed, setDismissed] = useUiPref('updateBannerDismissedVersion');
  const { data: settings } = useQuery({
    queryKey: ['update-check-settings'],
    queryFn: getUpdateCheckSettings,
    staleTime: 6 * 60 * 60 * 1000,
  });
  const { data: status } = useQuery({
    queryKey: ['update-status'],
    queryFn: () => getUpdateStatus(),
    staleTime: 6 * 60 * 60 * 1000,
    refetchOnWindowFocus: false,
    enabled: settings?.enabled === true,
  });

  if (!hydrated || !status?.updateAvailable) return null;
  const target = status.channel === 'stable' ? status.stable : status.edge;
  if (!target || dismissed === target.version) return null;

  return (
    <div className="mb-4 flex items-center justify-between gap-3 rounded-md border border-warning/40 bg-warning/10 p-3 text-sm text-warning-on-tint">
      <span>
        MinusPod {target.version} is available
        {target.url ? (
          <>
            {' ('}
            <a href={target.url} target="_blank" rel="noopener noreferrer" className={`underline ${focusRing}`}>
              release notes
            </a>
            {')'}
          </>
        ) : null}
        .
        {status.macDownloadUrl ? (
          <>
            {' '}
            <a
              href={status.macDownloadUrl}
              className={`font-medium underline ${focusRing}`}
            >
              Download update
            </a>
            <span className="mt-1 block">Quit MinusPod, then drag the new app into Applications.</span>
          </>
        ) : null}
      </span>
      <button
        type="button"
        aria-label="Dismiss"
        className={`shrink-0 rounded px-2 py-1 hover:bg-warning/20 ${focusRing}`}
        onClick={() => setDismissed(target.version)}
      >
        Dismiss
      </button>
    </div>
  );
}
