import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';
import { useState, type ReactNode } from 'react';
import { Plus } from 'lucide-react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import CollapsibleSection from '../../components/CollapsibleSection';
import Checkbox from '../../components/Checkbox';
import { ConfirmModal } from '../../components/Modal';
import { setPassword, removePassword, AuthStatus, SetupAccess, SetupLogLocation, SetupTokenSource } from '../../api/auth';
import { API_TOKENS_QUERY_KEY, listApiTokens } from '../../api/apiTokens';
import { getSettings, updateSettings } from '../../api/settings';
import { getErrorMessage } from '../../api/client';
import { SETUP_STATE_QUERY_KEY, getSetupState } from '../../api/setup';
import EncryptionKeyReveal from './EncryptionKeyReveal';
import DraftNumberInput, { parseOptionalNumber } from '../../components/DraftNumberInput';
import { tableBody, tableCard, tableHead, tableRow, td, th } from '../../components/tableStyles';
import { btnBase, btnLg, btnPrimary, btnSecondary, btnOutline, btnDestructiveOutline } from '../../components/buttonStyles';
import { inputBase, labelBase } from '../../components/fieldStyles';
import { subHeading } from '../../components/pageStyles';
import { uiUrl } from '../../urlPrefix';
import { DemoDisabled } from '../../components/DemoDisabled';
import { IS_DEMO } from '../../demo/flag';
import { limitsOf } from '../../utils/settingLimits';
import NewPasswordFields from '../../components/NewPasswordFields';
import { SetupTokenCleanup, SetupTokenField, SetupUnavailable, setupErrorMessage } from '../../components/SetupAccess';
import { MIN_PASSWORD_LENGTH, validateNewPassword } from '../../utils/passwordRules';
import ApiTokensBlock from './ApiTokensBlock';
import { useIsMacApp } from '../../hooks/useIsMacApp';

// Ranges and defaults used until the server reports them (older servers and fixtures omit them).
const HOURS_FALLBACK = { min: 1, max: 8760 };
const DAYS_FALLBACK = { min: 1, max: 365 };
const DEFAULT_HOURS = 24;
const DEFAULT_DAYS = 30;

const isInRange = (v: number | null | undefined, { min, max }: { min: number; max: number }): v is number =>
  v != null && Number.isInteger(v) && v >= min && v <= max;

function SessionLengthField({ id, label, unit, help, value, range, valid, disabled, onChange }: {
  id: string;
  label: string;
  unit: string;
  help: string;
  value: number | null;
  range: { min: number; max: number };
  valid: boolean;
  disabled: boolean;
  onChange: (v: number | null) => void;
}) {
  return (
    <div>
      <label htmlFor={id} className={labelBase}>{label}</label>
      <DraftNumberInput
        id={id}
        value={value}
        fallback={null}
        parse={parseOptionalNumber}
        onChange={onChange}
        min={range.min}
        max={range.max}
        step={1}
        disabled={disabled}
        ariaInvalid={!valid}
        ariaDescribedBy={`${id}-help${!valid ? ` ${id}-error` : ''}`}
        className="w-full aria-invalid:border-destructive aria-invalid:ring-2 aria-invalid:ring-destructive"
      />
      <p id={`${id}-help`} className="mt-1 text-sm text-muted-foreground">{help}</p>
      {!valid && (
        <p id={`${id}-error`} role="alert" className="mt-1 text-sm text-destructive">
          Enter a whole number of {unit} from {range.min} to {range.max}.
        </p>
      )}
    </div>
  );
}

interface SecuritySectionProps {
  cryptoReady?: boolean;
  isPasswordSet: boolean;
  setupAccess?: SetupAccess | null;
  setupTokenSource?: SetupTokenSource | null;
  setupLogLocation?: SetupLogLocation | null;
  logout: () => Promise<void>;
  refreshStatus: () => Promise<AuthStatus>;
  plaintextSecretsCount?: number;
}

function SecuritySection({
  isPasswordSet,
  setupAccess = null,
  setupTokenSource = null,
  setupLogLocation = null,
  logout,
  refreshStatus,
  cryptoReady = false,
  plaintextSecretsCount = 0,
}: SecuritySectionProps) {
  const queryClient = useQueryClient();
  const isMacApp = useIsMacApp();

  const { data: settings } = useQuery({
    queryKey: ['settings'],
    queryFn: getSettings,
  });

  const { data: apiTokens, isSuccess: tokensLoaded } = useQuery({
    queryKey: API_TOKENS_QUERY_KEY,
    queryFn: listApiTokens,
    enabled: isPasswordSet,
  });

  const { data: setupState } = useQuery({
    queryKey: SETUP_STATE_QUERY_KEY,
    queryFn: getSetupState,
    enabled: isPasswordSet && !IS_DEMO,
    retry: false,
    staleTime: 60_000,
  });
  const generatedKey = setupState?.encryptionKey.source === 'generated';

  const blockedAgents = settings?.jitBlockedUserAgents?.value ?? [];
  const [addingAgent, setAddingAgent] = useState(false);
  const [agentInput, setAgentInput] = useState('');
  const [agentError, setAgentError] = useState<string | null>(null);

  const agentsMutation = useMutation({
    mutationFn: (agents: string[]) => updateSettings({ jitBlockedUserAgents: agents }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['settings'] });
    },
  });

  const addBlockedAgent = () => {
    const pattern = agentInput.trim();
    if (!pattern) return;
    if (blockedAgents.includes(pattern)) {
      setAgentInput('');
      setAddingAgent(false);
      return;
    }
    setAgentError(null);
    agentsMutation.mutate([...blockedAgents, pattern], {
      onSuccess: () => {
        setAgentInput('');
        setAddingAgent(false);
      },
      onError: (e) => setAgentError(getErrorMessage(e, 'Could not add agent.')),
    });
  };

  const removeBlockedAgent = (agent: string) => {
    setAgentError(null);
    agentsMutation.mutate(blockedAgents.filter((a) => a !== agent), {
      onError: (e) => setAgentError(getErrorMessage(e, 'Could not remove agent.')),
    });
  };

  const removeAgentButton = (agent: string) => (
    <button
      type="button"
      onClick={() => removeBlockedAgent(agent)}
      disabled={agentsMutation.isPending}
      aria-label={`Remove ${agent}`}
      className={`${btnBase} ${btnDestructiveOutline} shrink-0`}
    >
      Remove
    </button>
  );

  const savedHours = settings?.sessionLifetimeHours?.value ?? DEFAULT_HOURS;
  const savedDays = settings?.sessionRememberDays?.value ?? DEFAULT_DAYS;
  // undefined means untouched; null means cleared or not a number.
  const [hoursDraft, setHoursDraft] = useState<number | null | undefined>(undefined);
  const [daysDraft, setDaysDraft] = useState<number | null | undefined>(undefined);
  const [sessionSaved, setSessionSaved] = useState(false);
  const [sessionError, setSessionError] = useState<string | null>(null);
  const hoursRange = limitsOf(settings?.sessionLifetimeHours, HOURS_FALLBACK);
  const daysRange = limitsOf(settings?.sessionRememberDays, DAYS_FALLBACK);
  const hours = hoursDraft === undefined ? savedHours : hoursDraft;
  const days = daysDraft === undefined ? savedDays : daysDraft;
  const hoursValid = isInRange(hours, hoursRange);
  const daysValid = isInRange(days, daysRange);
  const sessionDirty = hours !== savedHours || days !== savedDays;

  const sessionMutation = useMutation({
    mutationFn: (payload: { sessionLifetimeHours: number; sessionRememberDays: number }) => updateSettings(payload),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ['settings'] });
      setHoursDraft(undefined);
      setDaysDraft(undefined);
      setSessionSaved(true);
    },
    onError: (e) => setSessionError(getErrorMessage(e, 'Could not save session lengths.')),
  });

  const saveSessionLengths = (e: React.FormEvent) => {
    e.preventDefault();
    if (!isInRange(hours, hoursRange) || !isInRange(days, daysRange) || sessionMutation.isPending) return;
    setSessionError(null);
    setSessionSaved(false);
    sessionMutation.mutate({ sessionLifetimeHours: hours, sessionRememberDays: days });
  };

  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [passwordSuccess, setPasswordSuccess] = useState<ReactNode>(null);
  const [isChangingPassword, setIsChangingPassword] = useState(false);
  const [revokeTokens, setRevokeTokens] = useState(true);
  const [pendingAction, setPendingAction] = useState<'set' | 'change' | 'remove' | null>(null);
  const [setupToken, setSetupToken] = useState('');
  const needsToken = !isPasswordSet && setupAccess === 'token';
  const showRevokeTokens = isPasswordSet && !(tokensLoaded && apiTokens?.length === 0);
  const removingPassword = isPasswordSet && !newPassword;
  useUnsavedChanges(!!(agentInput || newPassword || confirmPassword || setupToken) || sessionDirty);

  const handleLogout = async () => {
    await logout();
    window.location.href = uiUrl('/login');
  };

  const handleConfirmPasswordAction = async () => {
    if (!pendingAction) return;
    const action = pendingAction;
    setPasswordError(null);
    setPasswordSuccess(null);
    setIsChangingPassword(true);
    try {
      if (action === 'remove') {
        await removePassword(currentPassword);
        setPasswordSuccess('Password protection removed.');
      } else {
        await setPassword(
          newPassword,
          currentPassword,
          isPasswordSet ? revokeTokens : undefined,
          needsToken ? setupToken.trim() : undefined,
        );
        setPasswordSuccess(
          action === 'change'
            ? 'Password changed.'
            : needsToken && setupTokenSource !== 'generated'
            ? <>Password set. <SetupTokenCleanup logLocation={setupLogLocation} /></>
            : 'Password set.',
        );
      }
      await refreshStatus();
      queryClient.invalidateQueries({ queryKey: API_TOKENS_QUERY_KEY });
      setRevokeTokens(true);
      setCurrentPassword('');
      setNewPassword('');
      setConfirmPassword('');
      setSetupToken('');
      setPendingAction(null);
    } catch (error) {
      setPasswordError(
        action === 'remove'
          ? getErrorMessage(error, 'Could not remove password.')
          : needsToken
          ? setupErrorMessage(error)
          : getErrorMessage(error, 'Could not update password.'),
      );
      setPendingAction(null);
    } finally {
      setIsChangingPassword(false);
    }
  };

  const handlePasswordSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setPasswordError(null);
    setPasswordSuccess(null);

    const invalid = validateNewPassword(newPassword, confirmPassword);
    if (invalid) {
      setPasswordError(invalid);
      return;
    }

    setPendingAction(isPasswordSet ? (newPassword ? 'change' : 'remove') : 'set');
  };

  return (
    <CollapsibleSection
      title="Security"
      anchorId="api-tokens"
      scrollToId="api-tokens-block"
      subtitle={isPasswordSet ? 'Password protection is enabled.' : 'No password set. The app is publicly accessible.'}
    >
      <div className="flex justify-end mb-4">
        {isPasswordSet && (
          <button
            type="button"
            onClick={handleLogout}
            className={`${btnBase} ${btnSecondary}`}
          >
            Log out
          </button>
        )}
      </div>

      {!isPasswordSet && (
        <div className="mb-4 p-3 rounded-lg bg-warning/10 border border-warning/20">
          <p className="text-sm text-warning-on-tint">
            {cryptoReady
              ? 'The master passphrase encrypts stored API keys but does not limit access to the app. Set a password below to protect it.'
              : 'No password is set, so anyone with network access has full control, including settings, feeds and database backups. Set a password below.'}
          </p>
        </div>
      )}

      {!isPasswordSet && setupAccess === 'unavailable' ? <SetupUnavailable logLocation={setupLogLocation} /> : (
        <form onSubmit={handlePasswordSubmit} className="space-y-4">
          {/* Password managers need a username. */}
          <input type="text" name="username" autoComplete="username"
                 value="minuspod" readOnly hidden />
          {isPasswordSet && (
            <div>
              <label htmlFor="currentPassword" className={labelBase}>
                Current password
              </label>
              <input
                type="password"
                id="currentPassword"
                disabled={isChangingPassword}
                aria-describedby={passwordError ? "password-error" : undefined}
                autoComplete="current-password"
                value={currentPassword}
                onChange={(e) => setCurrentPassword(e.target.value)}
                required
                className={`${inputBase} w-full`}
              />
            </div>
          )}

          {needsToken && <SetupTokenField value={setupToken} onChange={setSetupToken} disabled={isChangingPassword} source={setupTokenSource} logLocation={setupLogLocation} />}

          <NewPasswordFields
            newPassword={newPassword}
            confirmPassword={confirmPassword}
            onNewPasswordChange={setNewPassword}
            onConfirmPasswordChange={setConfirmPassword}
            error={passwordError}
            disabled={isChangingPassword}
            newLabel={isPasswordSet ? 'New password' : 'Set password'}
            newPlaceholder={isPasswordSet ? 'Leave empty to remove password' : `Minimum ${MIN_PASSWORD_LENGTH} characters`}
            errorId="password-error"
          />

          {showRevokeTokens && (
            <div>
              <Checkbox
                checked={removingPassword ? true : revokeTokens}
                onChange={setRevokeTokens}
                disabled={isChangingPassword || removingPassword}
                label="Also revoke API tokens"
                ariaDescribedBy="revoke-tokens-help"
              />
              <p id="revoke-tokens-help" className="text-xs text-muted-foreground">
                {removingPassword
                  ? 'Removing the password always revokes API tokens.'
                  : 'Uncheck to keep scripts and integrations working after the change.'}
              </p>
            </div>
          )}

          {passwordError && (
            <div id="password-error" role="alert" className="p-3 rounded-lg bg-destructive/10 text-destructive-on-tint text-sm">
              {passwordError}
            </div>
          )}

          {passwordSuccess && (
            <div role="status" className="p-3 rounded-lg bg-success/10 text-success-on-tint text-sm">
              {passwordSuccess}
            </div>
          )}

          <DemoDisabled>
            <button
              type="submit"
              disabled={isChangingPassword || (!isPasswordSet && !newPassword) || (needsToken && !setupToken.trim())}
              className={`${btnLg} ${btnPrimary}`}
            >
              {isChangingPassword
                ? 'Saving...'
                : isPasswordSet
                ? newPassword
                  ? 'Change password'
                  : 'Remove password'
                : 'Set password'}
            </button>
          </DemoDisabled>
        </form>
      )}

      <form onSubmit={saveSessionLengths} noValidate className="mt-6 pt-6 border-t border-border">
        <h3 className={`${subHeading} mb-1`}>Session length</h3>
        <p className="text-sm text-muted-foreground mb-4">
          How long a sign-in stays valid before the password is asked for again.
        </p>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
          <SessionLengthField
            id="sessionLifetimeHours"
            label="Session length (hours)"
            unit="hours"
            help="How long a normal sign-in stays valid, counted from its last use."
            value={hours}
            range={hoursRange}
            valid={hoursValid}
            disabled={sessionMutation.isPending}
            onChange={(v) => { setHoursDraft(v); setSessionSaved(false); }}
          />
          <SessionLengthField
            id="sessionRememberDays"
            label="Remember me length (days)"
            unit="days"
            help="Applies only to sign-ins that tick the Remember me box; counted from last use."
            value={days}
            range={daysRange}
            valid={daysValid}
            disabled={sessionMutation.isPending}
            onChange={(v) => { setDaysDraft(v); setSessionSaved(false); }}
          />
        </div>
        <div className="mt-4 flex flex-wrap items-center gap-3">
          <DemoDisabled>
            <button
              type="submit"
              disabled={!sessionDirty || !hoursValid || !daysValid || sessionMutation.isPending}
              className={`${btnLg} ${btnPrimary}`}
            >
              {sessionMutation.isPending ? 'Saving...' : 'Save session lengths'}
            </button>
          </DemoDisabled>
          {sessionSaved && (
            <span role="status" className="text-sm text-success">Session lengths saved.</span>
          )}
        </div>
        {sessionError && (
          <p role="alert" className="mt-2 text-sm text-destructive">{sessionError}</p>
        )}
      </form>

      <ApiTokensBlock isPasswordSet={isPasswordSet} />

      <div className="mt-6 pt-6 border-t border-border">
        <h3 className={`${subHeading} mb-1`}>Provider key encryption</h3>
        <p className="text-sm text-muted-foreground mb-4">
          {isMacApp ? (
            cryptoReady
              ? "Provider API keys are encrypted with this Mac's local encryption key."
              : 'Restart MinusPod from the menu bar to set up local encryption for provider API keys.'
          ) : cryptoReady ? (
            <>Provider API keys are encrypted with <code className="font-mono">MINUSPOD_MASTER_PASSPHRASE</code>.</>
          ) : (
            <>Set <code className="font-mono">MINUSPOD_MASTER_PASSPHRASE</code> in the container environment to encrypt provider API keys.</>
          )}
        </p>

        {plaintextSecretsCount > 0 && (
          <div className="mb-4 rounded-md border border-warning/40 bg-warning/10 p-3 text-sm text-warning-on-tint">
            {plaintextSecretsCount} provider key
            {plaintextSecretsCount === 1 ? '' : 's'} still stored as plaintext.
            {isMacApp ? (
              cryptoReady
                ? ' Restart MinusPod from the menu bar or re-save the key to encrypt it at rest.'
                : ' Restart MinusPod from the menu bar; the startup migration will re-encrypt them.'
            ) : cryptoReady ? (
              ' Restart the server or re-save the key to encrypt it at rest.'
            ) : (
              ' Set MINUSPOD_MASTER_PASSPHRASE in the container environment and restart; the startup migration will re-encrypt them.'
            )}
          </div>
        )}

        {generatedKey && (
          <div className="mb-4 space-y-3">
            <p className="text-sm text-muted-foreground">
              MinusPod generated this key and keeps a copy in the data folder. You need it to restore an encrypted database backup.
            </p>
            {!setupState?.encryptionKey.backupAcknowledged && (
              <div className="rounded-md border border-warning/40 bg-warning/10 p-3 text-sm text-warning-on-tint">
                You have not confirmed that you saved this key. Show it and store a copy somewhere safe.
              </div>
            )}
            <EncryptionKeyReveal />
          </div>
        )}

        {cryptoReady && (
          isMacApp ? (
            <p className="text-sm text-muted-foreground">
              The encryption key is stored in the MinusPod data folder (choose Open Data Folder from the menu bar).
            </p>
          ) : (
            <div className="rounded-md border border-warning/40 bg-warning/10 p-3 text-sm text-warning-on-tint space-y-2">
              <p>Stop every MinusPod worker before rotating the master passphrase.</p>
              <p>Run <code className="font-mono break-all">python scripts/rotate_master_passphrase.py</code>, update the container environment, then restart all workers together.</p>
              <p>Keep an encrypted backup and the current passphrase until the restarted service can read every stored key.</p>
            </div>
          )
        )}
      </div>

      <div className="mt-6 pt-6 border-t border-border">
        <h3 className={`${subHeading} mb-1`}>Agents that skip processing</h3>
        <p className="text-sm text-muted-foreground mb-4">
          Matching agents get the original audio and do not trigger processing. Case-insensitive; matches anywhere unless the pattern starts with ^.
        </p>
        <div className="mb-2 space-y-2">
          {blockedAgents.length === 0 ? (
            <p className="text-sm text-muted-foreground">No agents yet.</p>
          ) : (
            <>
              <div className={`hidden sm:block ${tableCard}`}>
                <table className="w-full">
                  <thead className={tableHead}>
                    <tr>
                      <th className={th}>Agent</th>
                      <th className={th}><span className="sr-only">Actions</span></th>
                    </tr>
                  </thead>
                  <tbody className={tableBody}>
                    {blockedAgents.map((agent) => (
                      <tr key={agent} className={tableRow}>
                        <td className={`${td} min-w-0 break-all font-mono text-foreground`}>{agent}</td>
                        <td className={`${td} text-right whitespace-nowrap`}>{removeAgentButton(agent)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="sm:hidden space-y-2">
                {blockedAgents.map((agent) => (
                  <div key={agent} className="bg-muted/40 rounded-lg border border-border p-4 flex items-center justify-between gap-3">
                    <span className="min-w-0 break-all font-mono text-sm text-foreground">{agent}</span>
                    {removeAgentButton(agent)}
                  </div>
                ))}
              </div>
            </>
          )}
        </div>
        <div className="flex items-center gap-2">
          {!addingAgent ? (
            <button
              type="button"
              onClick={() => setAddingAgent(true)}
              disabled={agentsMutation.isPending}
              className={`${btnBase} ${btnOutline}`}
            >
              <Plus className="w-4 h-4" aria-hidden="true" />
              Add agent
            </button>
          ) : (
            <>
              <input
                type="text"
                autoFocus
                value={agentInput}
                onChange={(e) => setAgentInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    e.preventDefault();
                    addBlockedAgent();
                  }
                }}
                placeholder="^atc/"
                aria-label="New blocked agent pattern"
                aria-describedby={agentError ? "blocked-agent-error" : undefined}
                maxLength={200}
                className={`${inputBase} flex-1 min-w-0`}
              />
              <button
                type="button"
                onClick={addBlockedAgent}
                disabled={agentsMutation.isPending || !agentInput.trim()}
                className={`${btnBase} ${btnOutline}`}
              >
                Add
              </button>
              <button
                type="button"
                onClick={() => {
                  setAddingAgent(false);
                  setAgentInput('');
                  setAgentError(null);
                }}
                className={`${btnBase} ${btnOutline}`}
              >
                Cancel
              </button>
            </>
          )}
        </div>
        {agentError && (
          <p id="blocked-agent-error" role="alert" className="mt-2 text-sm text-destructive">{agentError}</p>
        )}
      </div>

      {pendingAction !== null && (
        <ConfirmModal
          title={
            pendingAction === 'remove'
              ? 'Remove password?'
              : pendingAction === 'change'
              ? 'Change password?'
              : 'Set password?'
          }
          confirmLabel={
            pendingAction === 'remove'
              ? 'Remove password'
              : pendingAction === 'change'
              ? 'Change password'
              : 'Set password'
          }
          busyLabel={pendingAction === 'remove' ? 'Removing...' : 'Saving...'}
          destructive={pendingAction === 'remove'}
          pending={isChangingPassword}
          onCancel={() => setPendingAction(null)}
          onConfirm={handleConfirmPasswordAction}
        >
          {pendingAction === 'remove' ? (
            <>
              <p>Anyone with network access will have full control of MinusPod, including settings, feeds and database backups.</p>
              <p>
                {showRevokeTokens
                  ? 'Active sessions will be signed out and any API tokens will be revoked.'
                  : 'Active sessions will be signed out.'}
              </p>
            </>
          ) : pendingAction === 'change' ? (
            <>
              <p>Other active sessions will be signed out.</p>
              {showRevokeTokens && (
                <p>{revokeTokens ? 'Existing API tokens will be revoked.' : 'Existing API tokens will stay active.'}</p>
              )}
            </>
          ) : (
            <p>Signing in with this password will be required to access MinusPod.</p>
          )}
        </ConfirmModal>
      )}
    </CollapsibleSection>
  );
}

export default SecuritySection;
