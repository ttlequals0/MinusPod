import type { CulvertState } from '../../api/culvert';
import type { tint } from '../../components/badgeStyles';

export interface StateText {
  label: string;
  tone: keyof typeof tint;
  message: string;
}

export const STATE_TEXT: Record<Exclude<CulvertState, 'disabled'>, StateText> = {
  connected: {
    label: 'Connected',
    tone: 'success',
    message: 'The relay is serving your feeds. Podcast apps can use the remote addresses.',
  },
  connecting: {
    label: 'Connecting',
    tone: 'secondary',
    message: 'MinusPod is opening its connection to the relay. This takes a few seconds.',
  },
  reconnecting: {
    label: 'Reconnecting',
    tone: 'warning',
    message: 'The connection dropped and MinusPod is trying again. Remote feeds may fail until it is back. Act only if this lasts.',
  },
  offline: {
    label: 'Offline',
    tone: 'warning',
    message: 'MinusPod cannot reach the relay and keeps retrying. Check this server\'s internet connection and the relay server below.',
  },
  limited: {
    label: 'Limited',
    tone: 'warning',
    message: 'The relay is limiting this instance for now. MinusPod waits and retries by itself. Remote feeds may be slow or refuse requests meanwhile.',
  },
  address_lost: {
    label: 'Address lost',
    tone: 'destructive',
    message: 'The relay no longer has this address, or the stored address cannot be used. MinusPod will not create a new one for you. Reset the address, then add your feeds again in your podcast apps.',
  },
  secret_rejected: {
    label: 'Secret rejected',
    tone: 'destructive',
    message: 'The relay refused this instance\'s secret. This usually means a database backup from before a reset or a rotation was restored. Reset the address to continue. Every remote URL changes.',
  },
  in_use_elsewhere: {
    label: 'In use by another instance',
    tone: 'destructive',
    message: 'Another MinusPod is connected with this address, for example a restored copy of this database. Turn Culvert off on the other one, or reset the address here.',
  },
  version_not_supported: {
    label: 'Relay version not supported',
    tone: 'warning',
    message: 'This MinusPod and the relay no longer speak the same version, so Culvert is paused. Update MinusPod. It checks again every hour.',
  },
  unknown: {
    label: 'No status yet',
    tone: 'neutral',
    message: 'The background process has not reported lately. Wait a minute, then reload. If this stays, check the server log.',
  },
};

const ERROR_TEXT: Record<string, string> = {
  bad_url: 'the relay server URL is not valid',
  expired: 'the relay dropped the address after it went unused',
  replaced: 'another connection took over the address',
  secret_rejected: 'the relay refused the secret',
  limited: 'the relay limited this instance',
  protocol: 'the relay uses a different version',
  contract_mismatch: 'the relay uses a different version',
  ready_timeout: 'the relay did not answer in time',
  bad_ready: 'the relay sent an unexpected reply',
  bad_request: 'the relay refused the request',
  identity_partial: 'the stored address is incomplete',
  identity_unreadable: 'the stored address cannot be read',
};

// A short code from the server as a plain phrase; unknown codes are shown as they are.
export function lastErrorText(code: string): string {
  if (code in ERROR_TEXT) return ERROR_TEXT[code];
  if (code.startsWith('http_')) return `the relay answered with status ${code.slice(5)}`;
  if (code.startsWith('connect_')) return `the connection failed (${code.slice(8)})`;
  return code;
}

const ROTATION_REASON: Record<string, string> = {
  not_running: 'Culvert is not running',
  encryption_unavailable: 'secret encryption is not set up',
  rotation_pending: 'an earlier rotation is still waiting to be settled',
  expired: 'MinusPod did not answer in time',
  timeout: 'the relay did not answer in time',
  store_failed: 'the new secret could not be saved',
  internal_error: 'something went wrong inside MinusPod',
  no_store: 'the secret store is unavailable',
};

export function rotationReasonText(reason: string | null): string {
  if (!reason) return '';
  if (reason in ROTATION_REASON) return ` Reason: ${ROTATION_REASON[reason]}.`;
  if (reason.startsWith('identity_')) return ` Reason: ${lastErrorText(reason)}.`;
  return ` Reason: ${reason}.`;
}
