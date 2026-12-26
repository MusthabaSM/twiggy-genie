import { Navigate, useLocation } from 'react-router-dom';
import { AppSplash } from '../../components/brand/AppSplash';
import { TwiggyWordmark } from '../../components/brand/TwiggyBrand';
import { Button } from '../../components/ui/Button';
import { ErrorBanner } from '../../components/ui/Display';
import { useAuth } from './AuthContext';

function SessionVerifyErrorView({
  message,
  onRetry,
  onSignOut,
}: {
  message: string;
  onRetry: () => void;
  onSignOut: () => void;
}) {
  return (
    <div className="flex min-h-dvh items-center justify-center bg-canvas px-4 py-10">
      <div className="w-full max-w-md space-y-5 rounded-[20px] border border-border bg-surface p-6 shadow-[var(--shadow-card)]">
        <TwiggyWordmark />
        <ErrorBanner title="Could not verify your session" message={message} />
        <p className="text-[13px] leading-relaxed text-ink-secondary">
          Your session token is still saved in this tab. Retry when your connection recovers, or
          sign out to switch accounts.
        </p>
        <div className="flex flex-wrap gap-2.5">
          <Button onClick={onRetry}>Retry verification</Button>
          <Button variant="secondary" onClick={onSignOut}>
            Sign out
          </Button>
        </div>
      </div>
    </div>
  );
}

export function ProtectedRoute({
  children,
  allowOnboarding = false,
}: {
  children: React.ReactNode;
  allowOnboarding?: boolean;
}) {
  const { status, sessionError, retrySessionVerification, logout, needsOnboarding } = useAuth();
  const location = useLocation();

  if (status === 'loading') {
    return <AppSplash label="Restoring your account…" />;
  }

  if (status === 'error') {
    return (
      <SessionVerifyErrorView
        message={sessionError ?? 'Temporary issue checking your session. Please try again.'}
        onRetry={retrySessionVerification}
        onSignOut={() => void logout()}
      />
    );
  }

  if (status !== 'authenticated') {
    return <Navigate to="/login" state={{ from: location.pathname }} replace />;
  }

  if (!allowOnboarding && needsOnboarding && location.pathname !== '/onboarding') {
    return <Navigate to="/onboarding" replace />;
  }

  return <>{children}</>;
}

export function PublicOnlyRoute({ children }: { children: React.ReactNode }) {
  const { status, sessionError, retrySessionVerification, logout, needsOnboarding } = useAuth();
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

  if (status === 'loading') {
    return <AppSplash label="Checking session…" />;
  }

  if (status === 'error') {
    return (
      <SessionVerifyErrorView
        message={sessionError ?? 'Temporary issue checking your session. Please try again.'}
        onRetry={retrySessionVerification}
        onSignOut={() => void logout()}
      />
    );
  }

  if (status === 'authenticated') {
    return <Navigate to={needsOnboarding ? '/onboarding' : (safeFrom ?? '/')} replace />;
  }

  return <>{children}</>;
}
