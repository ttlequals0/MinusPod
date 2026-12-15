import { useMemo, type ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer } from 'recharts';
import { getDownloadStats, type DownloadStats } from '../../api/stats';
import { getErrorMessage } from '../../api/client';
import { formatDate } from '../../utils/format';
import { useThemeColors } from '../../hooks/useThemeColors';
import { useChartTooltipStyle } from '../../hooks/useChartTooltipStyle';
import { downloadsHistoryPath } from '../history/downloadsPath';
import StatTile from '../../components/StatTile';
import QueryError from '../../components/QueryError';
import { Skeleton, SkeletonChart } from '../../components/Skeleton';
import { badgeBase, tint } from '../../components/badgeStyles';
import { focusRing } from '../../components/fieldStyles';
import { cardTitle, sectionPad } from '../../components/pageStyles';
import { tableLink, tableCard, tableHead, th, thRight, tableBody, tableRow, td, tdMuted, tdNum, rowCard, cardGrid } from '../../components/tableStyles';

const SUBSCRIBER_ROW_LIMIT = 50;

interface Props {
  from: string;
  to: string;
  podcastSlug: string;
}

function SubscriberName({ row, from, to }: { row: DownloadStats['bySubscriber'][number]; from: string; to: string }) {
  const label = row.subscriberKeyId === null ? 'No subscriber key' : row.label || 'Unlabeled';
  const name = row.subscriberKeyId === null
    ? <span>{label}</span>
    : <Link to={downloadsHistoryPath({ subscriber: row.subscriberKeyId, since: from, until: to })} className={tableLink}>{label}</Link>;
  return (
    <>
      {name}
      {row.revoked && <span className={`${badgeBase} ml-2 ${tint.destructive}`}>Revoked</span>}
    </>
  );
}

interface Column<T> {
  label: string;
  align?: 'right';
  render: (row: T) => ReactNode;
}

// Card value: 0 stays 0; only a missing or empty value reads as a dash.
function cardValue(value: ReactNode): ReactNode {
  return value === null || value === undefined || value === '' ? '-' : value;
}

// One column list drives the table and the stacked cards so the two cannot drift.
function ResponsiveTable<T>({ title, description, label, columns, rows, rowKey, footnote }: {
  title: string; description?: string; label: string; columns: Column<T>[]; rows: T[]; rowKey: (row: T) => string; footnote?: string;
}) {
  const [primary, ...rest] = columns;
  return (
    <div>
      <h3 className={`${cardTitle} ${description ? 'mb-1' : 'mb-3'}`}>{title}</h3>
      {description && <p className="mb-3 text-sm text-muted-foreground">{description}</p>}
      <div className={`hidden md:block ${tableCard}`}>
        <div role="region" aria-label={`${label}; scroll for more columns`} tabIndex={0} className="overflow-x-auto">
          <table aria-label={label} className="w-full">
            <thead className={tableHead}>
              <tr>
                {columns.map((c) => (
                  <th key={c.label} scope="col" className={c.align ? thRight : th}>{c.label}</th>
                ))}
              </tr>
            </thead>
            <tbody className={tableBody}>
              {rows.map((row) => (
                <tr key={rowKey(row)} className={tableRow}>
                  {columns.map((c, i) => (
                    <td key={c.label} className={i === 0 ? `${td} text-foreground` : c.align ? tdNum : tdMuted}>{c.render(row)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      <div className={`md:hidden ${cardGrid}`} role="list" aria-label={label}>
        {rows.map((row) => (
          <div key={rowKey(row)} role="listitem" className={rowCard}>
            <p className="text-sm font-medium text-foreground break-words mb-2">{primary.render(row)}</p>
            <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
              {rest.map((c) => (
                <div key={c.label} className="contents">
                  <dt className="text-muted-foreground">{c.label}</dt>
                  <dd className="text-foreground tabular-nums break-words">{cardValue(c.render(row))}</dd>
                </div>
              ))}
            </dl>
          </div>
        ))}
      </div>
      {footnote && <p className="mt-2 text-xs text-muted-foreground">{footnote}</p>}
    </div>
  );
}

export default function DownloadsSection({ from, to, podcastSlug }: Props) {
  const theme = useThemeColors();
  const tooltipStyle = useChartTooltipStyle();
  const scope = useMemo(() => ({
    from: from || undefined, to: to || undefined, podcastSlug: podcastSlug || undefined,
  }), [from, to, podcastSlug]);
  const { data, isLoading, error, refetch, isFetching } = useQuery({
    queryKey: ['stats-downloads', scope],
    queryFn: () => getDownloadStats(scope),
  });
  const subscriberColumns: Column<DownloadStats['bySubscriber'][number]>[] = [
    { label: 'Subscriber', render: (r) => <SubscriberName row={r} from={from} to={to} /> },
    { label: 'Podcast', render: (r) => r.feedTitle ?? '' },
    { label: 'Downloads', align: 'right', render: (r) => r.downloads },
    { label: 'Requests', align: 'right', render: (r) => r.requests },
    { label: 'Distinct IPs', align: 'right', render: (r) => r.distinctIps },
    { label: 'Last seen', render: (r) => formatDate(r.lastSeenAt) },
  ];
  const podcastColumns: Column<DownloadStats['byPodcast'][number]>[] = [
    { label: 'Podcast', render: (r) => <Link to={downloadsHistoryPath({ podcast: r.slug, since: from, until: to })} className={tableLink}>{r.title}</Link> },
    { label: 'Downloads', align: 'right', render: (r) => r.downloads },
    { label: 'Requests', align: 'right', render: (r) => r.requests },
    { label: 'Unique clients', align: 'right', render: (r) => r.uniqueClients },
  ];
  const clientColumns: Column<DownloadStats['byClient'][number]>[] = [
    { label: 'Client', render: (r) => r.client },
    { label: 'Downloads', align: 'right', render: (r) => r.downloads },
    { label: 'Requests', align: 'right', render: (r) => r.requests },
  ];

  const empty = !!data && data.totals.downloads === 0;

  return (
    <div id="stats-downloads" className={`scroll-mt-28 bg-card rounded-lg border border-border ${sectionPad} mb-6`}>
      <h2 className={`${cardTitle} mb-1`}>Downloads</h2>
      <p className="text-sm text-muted-foreground mb-4">
        Podcast app downloads of your episodes. Uses the date range and podcast filter above.
      </p>

      {isLoading && (
        <div role="status" aria-label="Loading downloads" aria-busy="true" className="space-y-4">
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            {Array.from({ length: 4 }, (_, i) => <Skeleton key={i} className="h-20" />)}
          </div>
          <SkeletonChart />
        </div>
      )}
      {error && (
        <QueryError title={`Could not load downloads: ${getErrorMessage(error)}.`}
          retryLabel="Retry downloads" onRetry={() => { void refetch(); }} retrying={isFetching} />
      )}

      {data && (
        <div className="space-y-6">
          {!data.enabled && (
            <p className="text-sm text-muted-foreground">
              Download history is off, so new downloads are not recorded.{' '}
              <Link to="/settings#authenticated-feeds" className={`text-primary underline underline-offset-2 ${focusRing}`}>
                Change this in Settings
              </Link>.
            </p>
          )}

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            <StatTile label="Downloads" value={data.totals.downloads.toLocaleString()} />
            <StatTile label="Requests" value={data.totals.requests.toLocaleString()} />
            <StatTile label="Unique clients" value={data.totals.uniqueClients.toLocaleString()} />
            <StatTile label="Episodes downloaded" value={data.totals.uniqueEpisodes.toLocaleString()} />
          </div>

          {empty ? (
            <p className="text-sm text-muted-foreground">No downloads in this range.</p>
          ) : (
            <>
              <div>
                <h3 className={`${cardTitle} mb-3`}>Downloads per day</h3>
                <ResponsiveContainer width="100%" height={240}>
                  <BarChart data={data.byDay} margin={{ left: 0, right: 20 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke={theme.border} />
                    <XAxis dataKey="date" tick={{ fill: theme.foreground, fontSize: 12 }} minTickGap={24}
                      tickFormatter={(v: string) => v.slice(5)} />
                    <YAxis allowDecimals={false} tick={{ fill: theme.foreground, fontSize: 12 }} />
                    <Tooltip {...tooltipStyle} />
                    <Bar dataKey="downloads" name="Downloads" fill={theme.primary} fillOpacity={0.85} radius={[4, 4, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </div>

              <ResponsiveTable title="By subscriber key" label="Downloads by subscriber key" columns={subscriberColumns}
                rows={data.bySubscriber} rowKey={(r) => r.subscriberKeyId ?? 'none'}
                footnote={data.bySubscriber.length === SUBSCRIBER_ROW_LIMIT ? `Showing the ${SUBSCRIBER_ROW_LIMIT} keys with the most downloads.` : undefined} />
              <ResponsiveTable title="Top podcasts" label="Top podcasts by downloads" columns={podcastColumns}
                rows={data.byPodcast} rowKey={(r) => r.slug} />
              <ResponsiveTable title="Top clients" label="Top clients by downloads" columns={clientColumns}
                rows={data.byClient} rowKey={(r) => r.client} />
              {data.byBlockedClient.length > 0 && (
                <ResponsiveTable title="Blocked clients" label="Blocked clients by downloads" columns={clientColumns}
                  description="Clients that match a blocked user agent. They are still counted in the totals above."
                  rows={data.byBlockedClient} rowKey={(r) => r.client} />
              )}
            </>
          )}

          <p className="text-xs text-muted-foreground">
            Download history is kept for {data.retentionDays} {data.retentionDays === 1 ? 'day' : 'days'}, so older days are not counted.
          </p>
        </div>
      )}
    </div>
  );
}
