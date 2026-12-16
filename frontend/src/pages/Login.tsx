import { useState, FormEvent } from 'react';
import { useNavigate, Navigate } from 'react-router';
import { useAuth } from '../context/AuthContext';
import { formatLockoutWait } from '../api/client';
import { takeLoginRedirect } from '../utils/loginRedirect';
import LoadingSpinner from '../components/LoadingSpinner';
import { btnCardPrimary } from '../components/buttonStyles';
import Checkbox from '../components/Checkbox';
import { formErrorBox, inputBase } from '../components/fieldStyles';
import SetupShell from '../components/SetupShell';

function Login() {
  const navigate = useNavigate();
  const { login, isAuthenticated, isPasswordSet, isLoading, refreshStatus } = useAuth();
  const [password, setPassword] = useState('');
  const [rememberMe, setRememberMe] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  // Show a spinner (not the login form) while auth status is still resolving,
  // so a returning user does not see a flash of the form before the redirect.
  if (isLoading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-background">
        <LoadingSpinner size="lg" />
      </div>
    );
  }

  // Guard: wait for auth status (!isLoading) and skip during submit (!isSubmitting): handleSubmit owns
  // navigation once it starts, and firing the guard first would double-consume takeLoginRedirect.
  if (!isLoading && !isSubmitting && (isAuthenticated || !isPasswordSet)) {
    return <Navigate to={takeLoginRedirect()} replace />;
  }

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setIsSubmitting(true);

    const result = await login(password, rememberMe);
    if (result.ok) {
      // Verify the cookie persisted: a Secure cookie over plain HTTP is silently discarded, so the POST looks
      // successful but the next request is unauthenticated. refreshStatus() re-fetches the real state without
      // stale closure values.
      try {
        const realStatus = await refreshStatus();
        if (!realStatus.authenticated) {
          setError(
            'Signed in, but the browser rejected the session cookie. ' +
            'Over plain HTTP set SESSION_COOKIE_SECURE=false or use HTTPS.'
          );
          setIsSubmitting(false);
          return;
        }
        // Keep isSubmitting=true through navigation so the guard cannot fire
        // and consume takeLoginRedirect() a second time before unmount.
        navigate(takeLoginRedirect(), { replace: true });
        return;
      } catch {
        setError('Login failed. Please try again.');
      }
    } else if (result.kind === 'rateLimited') {
      setError(`Too many sign-in attempts. Try again in ${formatLockoutWait(result.retryAfterSeconds)}.`);
    } else if (result.kind === 'invalid') {
      setError('Invalid password');
      setPassword('');
    } else {
      setError('Login failed. Please try again.');
    }
    setIsSubmitting(false);
  };

  return (
    <SetupShell intro="Enter password to continue">
          <form onSubmit={handleSubmit} className="space-y-6">
            <div>
              <label htmlFor="password" className="sr-only">
                Password
              </label>
              <input
                type="password"
                id="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Password"
                required
                autoFocus
                className={`${inputBase} w-full`}
              />
            </div>

            <Checkbox
              checked={rememberMe}
              onChange={setRememberMe}
              label="Remember me on this device"
              className="pointer-coarse:min-h-11"
            />

            {error && (
              <div role="alert" className={formErrorBox}>
                {error}
              </div>
            )}

            <button
              type="submit"
              disabled={isSubmitting || !password}
              className={btnCardPrimary}
            >
              {isSubmitting ? 'Signing in...' : 'Sign In'}
            </button>
          </form>
    </SetupShell>
  );
}

export default Login;
