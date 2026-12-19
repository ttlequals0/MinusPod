import { useState, FormEvent } from 'react';
import { useAuth } from '../context/AuthContext';
import { setPassword } from '../api/auth';
import { btnCardPrimary } from '../components/buttonStyles';
import { formErrorBox } from '../components/fieldStyles';
import NewPasswordFields from '../components/NewPasswordFields';
import SetupShell from '../components/SetupShell';
import { SetupTokenCleanup, SetupTokenField, SetupUnavailable, setupErrorMessage } from '../components/SetupAccess';
import { MIN_PASSWORD_LENGTH, validateNewPassword } from '../utils/passwordRules';

function FirstRunSetup() {
  const { setupAccess, setupTokenSource, setupLogLocation, refreshStatus } = useAuth();
  const [token, setToken] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [done, setDone] = useState(false);
  const needsToken = setupAccess === 'token';
  // A generated token vanishes with the password; only an env token needs removing.
  const needsCleanup = needsToken && setupTokenSource !== 'generated';

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    const invalid = validateNewPassword(newPassword, confirmPassword);
    if (invalid) {
      setError(invalid);
      return;
    }
    setError(null);
    setIsSubmitting(true);
    try {
      await setPassword(newPassword, undefined, undefined, needsToken ? token.trim() : undefined);
      if (needsCleanup) setDone(true);
      else await refreshStatus();
    } catch (err) {
      setError(setupErrorMessage(err));
    } finally {
      setIsSubmitting(false);
    }
  };

  let body;
  if (done) {
    body = (
      <div className="space-y-6">
        <p role="status" className="text-sm text-foreground">Password set.</p>
        <p className="text-sm text-muted-foreground">
          <SetupTokenCleanup logLocation={setupLogLocation} />
        </p>
        <button type="button" onClick={() => void refreshStatus()} className={btnCardPrimary}>
          Continue
        </button>
      </div>
    );
  } else if (setupAccess === 'unavailable') {
    body = <SetupUnavailable logLocation={setupLogLocation} />;
  } else {
    body = (
      <form onSubmit={handleSubmit} className="space-y-6">
        {needsToken && <SetupTokenField value={token} onChange={setToken} disabled={isSubmitting} autoFocus source={setupTokenSource} logLocation={setupLogLocation} />}
        <div className="space-y-4">
          <NewPasswordFields
            newPassword={newPassword}
            confirmPassword={confirmPassword}
            onNewPasswordChange={setNewPassword}
            onConfirmPasswordChange={setConfirmPassword}
            error={error}
            disabled={isSubmitting}
            newLabel="New password"
            newPlaceholder={`Minimum ${MIN_PASSWORD_LENGTH} characters`}
            errorId="first-run-error"
            autoFocus={!needsToken}
          />
        </div>
        {error && (
          <div id="first-run-error" role="alert" className={formErrorBox}>
            {error}
          </div>
        )}
        <button
          type="submit"
          disabled={isSubmitting || !newPassword || !confirmPassword || (needsToken && !token.trim())}
          className={btnCardPrimary}
        >
          {isSubmitting ? 'Setting password...' : 'Set password'}
        </button>
      </form>
    );
  }

  return (
    <SetupShell title="Welcome to MinusPod" intro="This is a new install. Set an application password before you use it.">
      {body}
    </SetupShell>
  );
}

export default FirstRunSetup;
