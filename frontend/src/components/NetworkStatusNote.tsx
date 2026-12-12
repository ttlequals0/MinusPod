import { Link } from 'react-router';
import type { NetworkStatus } from '../api/communityNetwork';

// Plain text, not an error: both states are expected and clear on their own or in settings.
export function NetworkStatusNote({
  status,
  what,
  plural = false,
}: {
  status: Exclude<NetworkStatus, 'ok'>;
  what: string;
  plural?: boolean;
}) {
  if (status === 'sync_off') {
    return (
      <p className="text-sm text-muted-foreground">
        AdSieve sync is off, so the {what} {plural ? 'are' : 'is'} not available.{' '}
        <Link to="/settings#adsieve" className="text-primary underline underline-offset-2">Open AdSieve settings</Link>.
      </p>
    );
  }
  return (
    <p className="text-sm text-muted-foreground">
      The {what} {plural ? 'have' : 'has'} not been fetched yet. {plural ? 'They arrive' : 'It arrives'} with the next sync.
    </p>
  );
}
