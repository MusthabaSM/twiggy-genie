import { useEffect, useState } from 'react';
import { m } from 'motion/react';
import { CheckCircle2 } from 'lucide-react';
import { useToast } from '../../components/feedback/ToastProvider';
import { Avatar, DietaryBadge, Skeleton } from '../../components/ui/Display';
import { useAuth } from '../auth/AuthContext';
import { PreferencesForm } from './PreferencesForm';

export function ProfilePage() {
  const { profile, saveProfile, refreshProfile } = useAuth();
  const { notify } = useToast();
  const [savedBanner, setSavedBanner] = useState(false);

  useEffect(() => {
    void refreshProfile().catch(() => {
      // AuthContext handles 401 expiry recovery cleanly.
    });
  }, [refreshProfile]);

  if (!profile) {
    return (
      <div className="mx-auto max-w-[720px] space-y-4 px-4 py-8 sm:px-8">
        <Skeleton className="h-20 w-full" />
        <Skeleton className="h-72 w-full" />
      </div>
    );
  }

  return (
    <m.div
      initial={{ opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.2 }}
      className="mx-auto w-full max-w-[740px] space-y-6 px-4 py-6 sm:px-8 sm:py-8"
    >
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3.5 min-w-0">
          <Avatar name={profile.full_name} email={profile.email} size="lg" />
          <div className="min-w-0">
            <h1 className="truncate text-[1.45rem] font-bold tracking-[-0.025em] text-ink">
              {profile.full_name || 'Your preferences'}
            </h1>
            <p className="truncate text-sm text-ink-secondary">
              {profile.email ?? 'Account profile'}
            </p>
          </div>
        </div>
        <DietaryBadge diet={profile.diet} />
      </div>

      {savedBanner && (
        <div
          role="status"
          className="flex items-center gap-2 rounded-[12px] border border-emerald-200 bg-success-soft px-4 py-3 text-sm font-medium text-success"
        >
          <CheckCircle2 className="h-4 w-4 shrink-0" aria-hidden="true" />
          <span>Your profile and safety preferences were updated on the server.</span>
        </div>
      )}

      <div className="rounded-[20px] border border-border bg-surface p-5 shadow-[var(--shadow-soft)] sm:p-7">
        <PreferencesForm
          key={`${profile.user_id}-${profile.city}-${profile.diet}-${profile.allergens.join(',')}-${profile.default_budget ?? ''}-${profile.address ?? ''}-${profile.full_name ?? ''}`}
          profile={profile}
          onSave={saveProfile}
          submitLabel="Save preferences"
          onSaved={() => {
            setSavedBanner(true);
            notify('Preferences updated.', 'success');
          }}
        />
      </div>
    </m.div>
  );
}
