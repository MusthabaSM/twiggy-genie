import { useNavigate } from 'react-router-dom';
import { m } from 'motion/react';
import { TwiggyWordmark } from '../../components/brand/TwiggyBrand';
import { Button } from '../../components/ui/Button';
import { useToast } from '../../components/feedback/ToastProvider';
import { useAuth } from '../auth/AuthContext';
import { pendingInvitation } from '../groups/invitation';
import { PreferencesForm } from '../profile/PreferencesForm';

export function OnboardingPage() {
  const { profile, saveProfile, completeOnboarding } = useAuth();
  const navigate = useNavigate();
  const { notify } = useToast();

  if (!profile) return null;

  const handleSkip = () => {
    completeOnboarding();
    navigate(pendingInvitation() ? '/groups/join' : '/', { replace: true });
  };

  return (
    <div className="min-h-screen bg-canvas px-4 py-8 sm:px-6 sm:py-12">
      <div className="mx-auto max-w-[700px]">
        <div className="mb-8 flex items-center justify-between gap-4">
          <TwiggyWordmark size="md" />
          <span className="rounded-full border border-brand-200 bg-brand-50 px-3 py-1 text-xs font-semibold text-brand-800">
            Quick setup
          </span>
        </div>

        <m.div
          initial={{ opacity: 0, y: 12 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.24, ease: [0.22, 1, 0.36, 1] }}
          className="rounded-[24px] border border-border bg-surface p-6 shadow-[var(--shadow-soft)] sm:p-8"
        >
          <div className="mb-7 space-y-2 border-b border-border pb-6">
            <h1 className="text-[1.6rem] font-bold tracking-[-0.025em] text-ink">
              Let&apos;s personalize your meals
            </h1>
            <p className="text-[14.5px] leading-relaxed text-ink-secondary">
              Add your delivery address, ingredients to avoid, and optional budget. You can update
              everything anytime in Preferences.
            </p>
          </div>

          <PreferencesForm
            profile={profile}
            onSave={saveProfile}
            showFullName={false}
            compactSummaryCityDiet
            prioritizeDeliveryAndAllergens
            submitLabel="Save and open Twiggy Genie"
            secondaryAction={
              <Button variant="ghost" onClick={handleSkip}>
                Skip for now
              </Button>
            }
            onSaved={() => {
              completeOnboarding();
              notify('Preferences saved to your profile.', 'success');
              navigate(pendingInvitation() ? '/groups/join' : '/', { replace: true });
            }}
          />
        </m.div>
      </div>
    </div>
  );
}
