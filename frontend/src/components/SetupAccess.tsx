import { ApiError, formatLockoutWait, getErrorMessage, lockoutSeconds } from '../api/client';
import { inputBase, labelBase } from './fieldStyles';
import { tableLink } from './tableStyles';
import { REPO_URL } from '../utils/repo';
import type { SetupTokenSource } from '../api/auth';

const INSTALL_DOCS_URL = `${REPO_URL}/blob/main/docs/installation.md`;
const envName = 'font-mono text-xs bg-muted px-1 py-0.5 rounded';

// Error text for a failed first-password request; shared by the first-run screen and Settings > Security.
export function setupErrorMessage(err: unknown): string {
  if (err instanceof ApiError && err.status === 403) return 'That setup token is not correct.';
  if (err instanceof ApiError && err.status === 429) return `Too many attempts. Try again in ${formatLockoutWait(lockoutSeconds(err))}.`;
  return getErrorMessage(err, 'Could not set the password. Try again.');
}

export function SetupEnvName({ children }: { children: string }) {
  return <code className={envName}>{children}</code>;
}

export function SetupTokenField({ value, onChange, disabled, autoFocus, source }: {
  value: string;
  onChange: (value: string) => void;
  disabled: boolean;
  autoFocus?: boolean;
  source?: SetupTokenSource | null;
}) {
  return (
    <div>
      <label htmlFor="setupToken" className={labelBase}>Setup token</label>
      <input
        type="password"
        id="setupToken"
        autoComplete="off"
        autoFocus={autoFocus}
        required
        disabled={disabled}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        aria-describedby="setup-token-help"
        className={`${inputBase} w-full`}
      />
      <p id="setup-token-help" className="mt-1 text-sm text-muted-foreground">
        {source === 'generated' ? (
          <>
            MinusPod asks for this token when you open it through a reverse proxy or from outside your local network.
            Find it with <SetupEnvName>docker compose logs minuspod</SetupEnvName>, or open MinusPod directly on your
            local network to skip it.
          </>
        ) : (
          <>Use the value of <SetupEnvName>MINUSPOD_SETUP_TOKEN</SetupEnvName> from your <SetupEnvName>.env</SetupEnvName> file.</>
        )}
      </p>
    </div>
  );
}

export function SetupUnavailable() {
  return (
    <div className="space-y-4 text-sm">
      <p className="text-muted-foreground">
        This server has no setup token, so the password cannot be set from this device yet. Pick one:
      </p>
      <ul className="list-disc pl-5 space-y-2 text-foreground">
        <li>
          Set <SetupEnvName>MINUSPOD_SETUP_TOKEN</SetupEnvName> in <SetupEnvName>.env</SetupEnvName>,
          run <SetupEnvName>docker compose up -d</SetupEnvName>, then reload this page.
        </li>
        <li>Open MinusPod in a browser on the server itself.</li>
      </ul>
      <a href={INSTALL_DOCS_URL} target="_blank" rel="noopener noreferrer"
         className={`${tableLink} inline-flex items-center pointer-coarse:min-h-11`}>
        Installation guide
      </a>
    </div>
  );
}

// `up -d` because a plain restart does not re-read .env.
export function SetupTokenCleanup() {
  return (
    <>
      Remove <SetupEnvName>MINUSPOD_SETUP_TOKEN</SetupEnvName> from <SetupEnvName>.env</SetupEnvName>, then
      run <SetupEnvName>docker compose up -d</SetupEnvName> so the token is no longer active.
    </>
  );
}
