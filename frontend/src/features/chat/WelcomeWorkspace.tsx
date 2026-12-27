import { m } from 'motion/react';
import { Clock, Compass, Flame, Leaf } from 'lucide-react';
import { TwiggyLogoMark } from '../../components/brand/TwiggyBrand';
import { DietaryBadge } from '../../components/ui/Display';
import { formatInr, getFirstName, getTimeGreeting } from '../../lib/formatting';
import { DiscoveryPanel } from '../bonus/DiscoveryPanel';
import { ALLERGEN_OPTIONS, type ProfileResponse } from '../../types/api';

const allergenMap = new Map(ALLERGEN_OPTIONS.map((a) => [a.value, a.label]));

const QUICK_STARTS = [
  {
    id: 'spicy-budget',
    icon: Flame,
    prompt: 'Something spicy under ₹300',
    detail: 'High spice, strict budget',
    tone: 'text-brand-600 bg-brand-50',
  },
  {
    id: 'veg-lunch',
    icon: Leaf,
    prompt: 'Find me a vegetarian lunch',
    detail: 'Matches your selected exclusions',
    tone: 'text-success bg-success-soft',
  },
  {
    id: 'fast-eta',
    icon: Clock,
    prompt: 'Food within 30 minutes',
    detail: 'Open kitchens nearby',
    tone: 'text-warning bg-warning-soft',
  },
  {
    id: 'discover',
    icon: Compass,
    prompt: 'Help me discover something new',
    detail: 'Tailored to your city',
    tone: 'text-jain bg-jain-soft',
  },
] as const;

export function WelcomeWorkspace({
  profile,
  token,
  onSelectSuggestion,
}: {
  profile: ProfileResponse | null;
  token?: string | null;
  onSelectSuggestion: (prompt: string) => void;
}) {
  const greeting = getTimeGreeting();
  const firstName = getFirstName(profile?.full_name);

  return (
    <div className="mx-auto my-auto flex w-full max-w-[720px] flex-col items-center px-4 py-5 text-center sm:px-8 sm:py-8">
      <m.div
        initial={{ opacity: 0, y: 8 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.22, ease: [0.22, 1, 0.36, 1] }}
        className="flex flex-col items-center"
      >
        <TwiggyLogoMark size={38} className="mb-3.5 shadow-[var(--shadow-soft)] sm:mb-5" />

        <p className="text-[13.5px] font-medium text-ink-secondary sm:text-[14px]">
          {greeting}
          {firstName ? `, ${firstName}` : ''}
        </p>

        <h1 className="mt-1 text-[1.72rem] font-bold leading-[1.16] tracking-[-0.03em] text-ink sm:mt-1.5 sm:text-[2.35rem]">
          What are you craving today?
        </h1>

        <p className="mt-2 max-w-[46ch] text-[14px] leading-relaxed text-ink-secondary sm:mt-2.5 sm:text-[15px]">
          Tell Genie your craving, spice level, or delivery window. Try voice input or discover
          meals in English, Hinglish or Tanglish.
        </p>

        {profile && (
          <div
            aria-label="Your saved food preferences"
            className="mt-3.5 flex flex-wrap items-center justify-center gap-1.5"
          >
            <DietaryBadge diet={profile.diet} compact />
            {profile.allergens.map((code) => (
              <span
                key={code}
                className="rounded-full border border-red-200/80 bg-danger-soft px-2.5 py-0.5 text-xs font-medium text-danger"
              >
                Excluding {(allergenMap.get(code) ?? code).toLowerCase()}
              </span>
            ))}
            {profile.default_budget && (
              <span className="rounded-full border border-border bg-surface px-2.5 py-0.5 text-xs font-medium text-ink-secondary tabular-nums">
                Up to {formatInr(profile.default_budget)}
              </span>
            )}
          </div>
        )}
      </m.div>

      <div
        className="mt-5 grid w-full grid-cols-1 gap-2 sm:mt-8 sm:grid-cols-2 sm:gap-2.5"
        role="group"
        aria-label="Quick-start suggestions"
      >
        {QUICK_STARTS.map(({ id, icon: Icon, prompt, detail, tone }, index) => (
          <m.button
            key={id}
            type="button"
            initial={{ opacity: 0, y: 8 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.2, delay: 0.04 * index, ease: [0.22, 1, 0.36, 1] }}
            onClick={() => onSelectSuggestion(prompt)}
            className="group flex cursor-pointer items-center gap-3 rounded-[14px] border border-border bg-surface px-3.5 py-2.5 text-left transition-all duration-150 hover:border-brand-200 hover:bg-brand-50/40 hover:shadow-[var(--shadow-soft)] active:scale-[0.99] sm:gap-3.5 sm:rounded-[16px] sm:p-3.5"
          >
            <span
              className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-[11px] sm:h-10 sm:w-10 sm:rounded-[12px] ${tone}`}
            >
              <Icon className="h-4 w-4 sm:h-4.5 sm:w-4.5" strokeWidth={2} aria-hidden="true" />
            </span>
            <span className="min-w-0">
              <span className="block text-[13.5px] font-semibold text-ink group-hover:text-brand-800 sm:text-[14px]">
                {prompt}
              </span>
              <span className="block text-[12px] text-ink-muted sm:text-[12.5px]">{detail}</span>
            </span>
          </m.button>
        ))}
      </div>
      {profile && token && (
        <DiscoveryPanel key={profile.user_id} token={token} userId={profile.user_id} />
      )}
    </div>
  );
}
