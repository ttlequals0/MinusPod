import { Link } from 'react-router';
import type { NetworkStatus } from '../api/communityNetwork';

// Plain text, not an error: both states are expected and clear on their own or in settings.
export function NetworkStatusNote({ status, what }: { status: Exclude<NetworkStatus, 'ok'>; what: string }) {
  if (status === 'sync_off') {
    return (
      <p className="text-sm text-muted-foreground">
        AdSieve sync is off, so the {what} is not available.{' '}
        <Link to="/settings#adsieve" className="text-primary underline underline-offset-2">Open AdSieve settings</Link>.
      </p>
    );
  }
  return (
    <p className="text-sm text-muted-foreground">
      The {what} has not been fetched yet. It arrives with the next sync.
    </p>
  );
}
