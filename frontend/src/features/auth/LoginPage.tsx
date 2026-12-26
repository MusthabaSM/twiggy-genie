import { useState, type FormEvent } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { Button } from '../../components/ui/Button';
import { ErrorBanner } from '../../components/ui/Display';
import { PasswordField, TextField } from '../../components/ui/Fields';
import { ApiError } from '../../lib/api/client';
import { useAuth } from './AuthContext';
import { AuthSplitLayout } from './AuthSplitLayout';

export function LoginPage() {
  const { login, sessionExpiredNotice, clearSessionNotice } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const rawFrom = (location.state as { from?: unknown } | null)?.from;
  const safeFrom =
    typeof rawFrom === 'string' &&
    rawFrom.startsWith('/') &&
    !rawFrom.startsWith('//') &&
    rawFrom !== '/login' &&
    rawFrom !== '/signup'
      ? rawFrom
      : null;
  const redirectTarget = safeFrom ?? '/';

  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [fieldErrors, setFieldErrors] = useState<{ email?: string; password?: string }>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const validate = () => {
    const errors: { email?: string; password?: string } = {};
    const trimmedEmail = email.trim();
    if (!trimmedEmail) {
      errors.email = 'Enter your email address.';
    } else if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmedEmail)) {
      errors.email = 'Enter a valid email address.';
    }
    if (!password) {
      errors.password = 'Enter your password.';
    }
    setFieldErrors(errors);
    return Object.keys(errors).length === 0;
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting) return;
    setFormError(null);
    clearSessionNotice();
    if (!validate()) return;

    setSubmitting(true);
    try {
      await login({ email: email.trim(), password });
      navigate(redirectTarget, { replace: true });
    } catch (err) {
      setFormError(
        err instanceof ApiError ? err.message : 'Unable to sign in right now. Please try again.',
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AuthSplitLayout
      title="Welcome back"
      subtitle="Sign in to restore your saved preferences and continue with Genie."
    >
      <form onSubmit={handleSubmit} noValidate className="space-y-4">
        {sessionExpiredNotice && !formError && (
          <ErrorBanner title="Session ended" message={sessionExpiredNotice} />
        )}
        {formError && <ErrorBanner title="Could not sign in" message={formError} />}

        <TextField
          label="Email address"
          name="email"
          type="email"
          autoComplete="email"
          inputMode="email"
          required
          placeholder="you@example.com"
          value={email}
          error={fieldErrors.email}
          onChange={(e) => {
            setEmail(e.target.value);
            if (fieldErrors.email) setFieldErrors((prev) => ({ ...prev, email: undefined }));
          }}
        />

        <PasswordField
          label="Password"
          name="password"
          autoComplete="current-password"
          required
          placeholder="Enter your password"
          value={password}
          error={fieldErrors.password}
          onChange={(e) => {
            setPassword(e.target.value);
            if (fieldErrors.password) setFieldErrors((prev) => ({ ...prev, password: undefined }));
          }}
        />

        <div className="pt-1">
          <Button type="submit" fullWidth size="lg" loading={submitting}>
            {submitting ? 'Signing in…' : 'Sign in'}
          </Button>
        </div>

        <p className="pt-2 text-center text-sm text-ink-secondary">
          New to Twiggy Genie?{' '}
          <Link
            to="/signup"
            state={safeFrom ? { from: safeFrom } : undefined}
            className="font-semibold text-brand-700 underline-offset-4 hover:underline"
          >
            Create an account
          </Link>
        </p>
      </form>
    </AuthSplitLayout>
  );
}
