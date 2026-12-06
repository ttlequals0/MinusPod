import { useState, FormEvent } from 'react';
import { useAuth } from '../context/AuthContext';
import { useTheme } from '../context/ThemeContext';
import { setPassword } from '../api/auth';
import { btnLg, btnPrimary } from '../components/buttonStyles';
import NewPasswordFields from '../components/NewPasswordFields';
import { SetupEnvName, SetupTokenField, SetupUnavailable, setupErrorMessage } from '../components/SetupAccess';
import { MIN_PASSWORD_LENGTH, validateNewPassword } from '../utils/passwordRules';
import { uiUrl } from '../urlPrefix';

function FirstRunSetup() {
  const { setupAccess, refreshStatus } = useAuth();
  const { theme } = useTheme();
  const [token, setToken] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [done, setDone] = useState(false);
  const needsToken = setupAccess === 'token';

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
      if (needsToken) setDone(true);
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
          Remove <SetupEnvName>MINUSPOD_SETUP_TOKEN</SetupEnvName> from <SetupEnvName>.env</SetupEnvName> and
          restart MinusPod so the token is no longer active.
        </p>
        <button type="button" onClick={() => void refreshStatus()} className={`${btnLg} ${btnPrimary} w-full`}>
          Continue
        </button>
      </div>
    );
  } else if (setupAccess === 'unavailable') {
    body = <SetupUnavailable />;
  } else {
    body = (
      <form onSubmit={handleSubmit} className="space-y-6">
        {needsToken && <SetupTokenField value={token} onChange={setToken} disabled={isSubmitting} autoFocus />}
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
          <div id="first-run-error" role="alert" className="p-3 rounded-lg bg-destructive/10 text-destructive text-sm text-center [text-wrap:balance]">
            {error}
          </div>
        )}
        <button
          type="submit"
          disabled={isSubmitting || !newPassword || !confirmPassword || (needsToken && !token.trim())}
          className={`${btnLg} ${btnPrimary} w-full`}
        >
          {isSubmitting ? 'Setting password...' : 'Set password'}
        </button>
      </form>
    );
  }

  return (
    <div className="min-h-screen flex items-center justify-center bg-background p-4">
      <div className="w-full max-w-sm">
        <div className="bg-card border border-border rounded-lg p-8">
          <div className="text-center mb-8">
            <img
              src={uiUrl(theme === 'dark' ? '/logo-dark.svg' : '/logo.svg')}
              alt="MinusPod"
              width={520}
              height={160}
              className="h-10 w-auto mx-auto"
            />
            <h1 className="text-lg font-semibold text-foreground mt-4">Welcome to MinusPod</h1>
            <p className="text-sm text-muted-foreground mt-2 [text-wrap:balance]">
              This is a new install. Set an application password before you use it.
            </p>
          </div>
          {body}
        </div>
      </div>
    </div>
  );
}

export default FirstRunSetup;
