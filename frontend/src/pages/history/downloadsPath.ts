// Param names the Downloads tab reads from the URL; the tab and every link to it share this object.
export const DOWNLOAD_PARAM_DEFAULTS = {
  page: '1', podcast: '', subscriber: '', since: '', until: '',
};

type DownloadFilter = Exclude<keyof typeof DOWNLOAD_PARAM_DEFAULTS, 'page'>;

export function downloadsHistoryPath(filters: Partial<Record<DownloadFilter, string>>): string {
  const params = new URLSearchParams({ tab: 'downloads' });
  for (const [key, value] of Object.entries(filters)) if (value) params.set(key, value);
  return `/history?${params.toString()}`;
}
