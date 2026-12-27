import { useRef, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { TwiggyWordmark } from '../../components/brand/TwiggyBrand';
import { Button } from '../../components/ui/Button';
import { useAuth } from '../auth/AuthContext';
import { groupRequest, type GroupView } from './groupApi';
import { pendingInvitation, saveInvitation, validInvitation } from './invitation';

export function JoinGroupPage() {
  const { status, profile, token, needsOnboarding, retrySessionVerification } = useAuth();
  const location = useLocation();
  const navigate = useNavigate();
  const invitation = location.hash ? validInvitation(location.hash.slice(1)) : pendingInvitation();
  const [message, setMessage] = useState('');
  const [joining, setJoining] = useState(false);
  const busy = useRef(false);
  const retain = () => saveInvitation(invitation);

  async function join() {
    if (!invitation || !token || busy.current) return;
    busy.current = true;
    setMessage('');
    setJoining(true);
    try {
      const group = await groupRequest<GroupView>(token, '/join', {
        method: 'POST',
        body: { invitation },
      });
      saveInvitation(null);
      navigate('/groups/' + group.id, { replace: true });
    } catch (error) {
      setMessage(error instanceof Error ? error.message : 'Unable to join this group.');
    } finally {
      busy.current = false;
      setJoining(false);
    }
  }

  return (
    <main className="grid min-h-dvh place-items-center bg-canvas p-4">
      <section className="w-full max-w-md space-y-4 rounded-[24px] border border-border bg-surface p-6 shadow-[var(--shadow-card)]">
        <TwiggyWordmark />
        <h1 className="text-2xl font-bold text-ink">Join a group order</h1>
        {message && (
          <p role="alert" className="text-sm text-danger">
            {message}
          </p>
        )}
        {!invitation ? (
          <p className="text-sm text-ink-secondary">Open a valid invitation from your host.</p>
        ) : status === 'loading' ? (
          <p role="status">Checking your session…</p>
        ) : status === 'error' ? (
          <Button onClick={retrySessionVerification}>Retry sign-in check</Button>
        ) : status === 'unauthenticated' ? (
          <div className="space-y-3">
            <p className="text-sm text-ink-secondary">Sign in to add your own selections.</p>
            <div className="flex flex-wrap gap-3 text-sm font-semibold text-brand-700">
              <Link to="/login" state={{ from: '/groups/join' }} onClick={retain}>
                Sign in
              </Link>
              <Link to="/signup" state={{ from: '/groups/join' }} onClick={retain}>
                Create an account
              </Link>
            </div>
          </div>
        ) : needsOnboarding ? (
          <Link to="/onboarding" onClick={retain} className="font-semibold text-brand-700">
            Set up your preferences
          </Link>
        ) : (
          <>
            <p className="text-sm text-ink-secondary">
              Join as {profile?.full_name || 'your current account'}. The group sees selections
              under a guest number.
            </p>
            <Button loading={joining} onClick={() => void join()}>
              Join group
            </Button>
          </>
        )}
        <p>
          <Link
            to="/groups"
            onClick={() => saveInvitation(null)}
            className="text-sm text-ink-secondary underline"
          >
            Back to groups
          </Link>
        </p>
      </section>
    </main>
  );
}
