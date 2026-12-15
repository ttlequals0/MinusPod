import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import DownloadsSection from './DownloadsSection';
import type { DownloadStats } from '../../api/stats';

const { mockGetDownloadStats } = vi.hoisted(() => ({ mockGetDownloadStats: vi.fn() }));
vi.mock('../../api/stats', () => ({
  getDownloadStats: (...args: unknown[]) => mockGetDownloadStats(...args),
}));
// jsdom gives ResponsiveContainer no size; expose the series the chart receives.
vi.mock('recharts', async (importOriginal) => {
  const actual = await importOriginal<typeof import('recharts')>();
  return {
    ...actual,
    ResponsiveContainer: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
    BarChart: (props: { data?: { date: string; downloads: number }[] }) => (
      <div data-testid="bar-chart" data-series={props.data?.map((d) => `${d.date}:${d.downloads}`).join(',')} />
    ),
  };
});

const STATS: DownloadStats = {
  enabled: true,
  retentionDays: 90,
  totals: { downloads: 1234, requests: 2345, uniqueClients: 56, uniqueEpisodes: 78 },
  bySubscriber: [
    { subscriberKeyId: 'key-1', label: 'Alice', feedSlug: 'example-podcast', feedTitle: 'Example Podcast',
      revoked: false, downloads: 40, requests: 50, distinctIps: 3, lastSeenAt: '2026-01-05T10:00:00Z' },
    { subscriberKeyId: 'key-2', label: null, feedSlug: 'example-podcast', feedTitle: 'Example Podcast',
      revoked: true, downloads: 9, requests: 11, distinctIps: 12, lastSeenAt: '2026-01-04T10:00:00Z' },
    { subscriberKeyId: null, label: null, feedSlug: null, feedTitle: null,
      revoked: false, downloads: 7, requests: 8, distinctIps: 2, lastSeenAt: '2026-01-03T10:00:00Z' },
  ],
  byPodcast: [{ slug: 'example-podcast', title: 'Example Podcast', downloads: 60, requests: 70, uniqueClients: 5 }],
  byClient: [{ client: 'Overcast', downloads: 33, requests: 44 }],
  byBlockedClient: [{ client: 'BadBot', downloads: 5, requests: 9 }],
  byDay: [{ date: '2026-01-01', downloads: 2 }, { date: '2026-01-02', downloads: 0 }, { date: '2026-01-03', downloads: 0 }, { date: '2026-01-04', downloads: 5 }],
};

function renderSection(props: { from?: string; to?: string; podcastSlug?: string } = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <DownloadsSection from={props.from ?? ''} to={props.to ?? ''} podcastSlug={props.podcastSlug ?? ''} />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe('DownloadsSection', () => {
  beforeEach(() => {
    mockGetDownloadStats.mockReset();
    mockGetDownloadStats.mockResolvedValue(STATS);
  });

  it('renders the totals as tiles', async () => {
    renderSection();
    expect(await screen.findByText('1,234')).toBeTruthy();
    expect(screen.getByText('2,345')).toBeTruthy();
    expect(screen.getAllByText('Unique clients').length).toBeGreaterThan(0);
    expect(screen.getByText('Episodes downloaded')).toBeTruthy();
    expect(screen.getByText('78')).toBeTruthy();
  });

  it('plots the series as the server sent it', async () => {
    renderSection();
    const chart = await screen.findByTestId('bar-chart');
    expect(chart.getAttribute('data-series')).toBe('2026-01-01:2,2026-01-02:0,2026-01-03:0,2026-01-04:5');
  });

  it('lists subscriber rows with the null row, revoked marker and history links', async () => {
    renderSection({ from: '2026-01-01', to: '2026-01-31' });
    const table = await screen.findByRole('table', { name: 'Downloads by subscriber key' });
    const rows = within(table).getAllByRole('row');
    expect(rows).toHaveLength(4);
    const alice = within(table).getByRole('link', { name: 'Alice' });
    expect(alice.getAttribute('href')).toBe('/history?tab=downloads&subscriber=key-1&since=2026-01-01&until=2026-01-31');
    const unlabeled = within(table).getByRole('link', { name: 'Unlabeled' });
    expect(unlabeled.getAttribute('href')).toContain('subscriber=key-2');
    expect(within(unlabeled.closest('tr') as HTMLElement).getByText('Revoked')).toBeTruthy();
    expect(within(table).getByText('No subscriber key')).toBeTruthy();
    expect(within(table).queryByRole('link', { name: 'No subscriber key' })).toBeNull();
  });

  it('links top podcasts to the filtered history and lists clients', async () => {
    renderSection();
    const table = await screen.findByRole('table', { name: 'Top podcasts by downloads' });
    expect(within(table).getByRole('link', { name: 'Example Podcast' }).getAttribute('href'))
      .toBe('/history?tab=downloads&podcast=example-podcast');
    const clients = screen.getByRole('table', { name: 'Top clients by downloads' });
    expect(within(clients).getByText('Overcast')).toBeTruthy();
  });

  it('renders a zero as 0, not a dash, in the card layout', async () => {
    mockGetDownloadStats.mockResolvedValue({
      ...STATS, bySubscriber: [{ ...STATS.bySubscriber[0], requests: 0, distinctIps: 0 }],
    });
    renderSection();
    const card = (await screen.findByRole('list', { name: 'Downloads by subscriber key' })).querySelector('[role="listitem"]') as HTMLElement;
    const requests = within(card).getByText('Requests').nextElementSibling as HTMLElement;
    expect(requests.textContent).toBe('0');
    expect(within(card).getByText('Distinct IPs').nextElementSibling?.textContent).toBe('0');
  });

  it.each([[50, true], [49, false]])('with %i subscriber rows the limit note shows: %s', async (count, shown) => {
    const rows = Array.from({ length: count }, (_, i) => ({ ...STATS.bySubscriber[0], subscriberKeyId: `k${i}` }));
    mockGetDownloadStats.mockResolvedValue({ ...STATS, bySubscriber: rows });
    renderSection();
    await screen.findByRole('table', { name: 'Downloads by subscriber key' });
    const note = screen.queryByText('Showing the 50 keys with the most downloads.');
    expect(!!note).toBe(shown);
  });

  it('lists blocked clients apart from top clients', async () => {
    renderSection();
    const blocked = await screen.findByRole('table', { name: 'Blocked clients by downloads' });
    expect(within(blocked).getByText('BadBot')).toBeTruthy();
    expect(screen.getByText('Clients that match a blocked user agent. They are still counted in the totals above.')).toBeTruthy();
    const top = screen.getByRole('table', { name: 'Top clients by downloads' });
    expect(within(top).queryByText('BadBot')).toBeNull();
  });

  it('hides the blocked clients table when there are none', async () => {
    mockGetDownloadStats.mockResolvedValue({ ...STATS, byBlockedClient: [] });
    renderSection();
    await screen.findByRole('table', { name: 'Top clients by downloads' });
    expect(screen.queryByRole('table', { name: 'Blocked clients by downloads' })).toBeNull();
    expect(screen.queryByText('Blocked clients')).toBeNull();
  });

  it('notes the retention window', async () => {
    renderSection();
    expect(await screen.findByText('Download history is kept for 90 days, so older days are not counted.')).toBeTruthy();
  });

  it('shows the off note with a settings link and keeps existing rows', async () => {
    mockGetDownloadStats.mockResolvedValue({ ...STATS, enabled: false });
    renderSection();
    const link = await screen.findByRole('link', { name: 'Change this in Settings' });
    expect(link.getAttribute('href')).toBe('/settings#authenticated-feeds');
    expect(screen.getByText('1,234')).toBeTruthy();
    expect(screen.getByRole('table', { name: 'Downloads by subscriber key' })).toBeTruthy();
  });

  it('shows one empty line when there are no downloads', async () => {
    mockGetDownloadStats.mockResolvedValue({
      ...STATS, totals: { downloads: 0, requests: 0, uniqueClients: 0, uniqueEpisodes: 0 },
      bySubscriber: [], byPodcast: [], byClient: [], byDay: [],
    });
    renderSection();
    expect(await screen.findByText('No downloads in this range.')).toBeTruthy();
    expect(screen.queryByRole('table')).toBeNull();
    expect(screen.queryByTestId('bar-chart')).toBeNull();
  });

  it('shows an error and retries', async () => {
    mockGetDownloadStats.mockRejectedValueOnce(new Error('boom'));
    renderSection();
    expect(await screen.findByText('Could not load downloads: boom.')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Retry downloads' }));
    expect(await screen.findByText('1,234')).toBeTruthy();
  });

  it('passes the filters to the query', async () => {
    renderSection({ from: '2026-01-01', to: '2026-01-31', podcastSlug: 'example-podcast' });
    await waitFor(() => expect(mockGetDownloadStats).toHaveBeenCalledWith({
      from: '2026-01-01', to: '2026-01-31', podcastSlug: 'example-podcast',
    }));
  });
});
