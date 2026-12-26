import { ShieldCheck, Sparkles, SlidersHorizontal } from 'lucide-react';
import { m } from 'motion/react';
import { AuthHeroArtwork } from '../../components/brand/Illustrations';
import { TwiggyWordmark } from '../../components/brand/TwiggyBrand';

const highlights = [
  {
    icon: Sparkles,
    title: 'Order in plain English',
    body: 'Describe spice level, diet, delivery window, and budget like you would to a friend.',
  },
  {
    icon: ShieldCheck,
    title: 'Your food preferences, respected',
    body: 'Every dish checked against your diet, ingredients to avoid, and budget.',
  },
  {
    icon: SlidersHorizontal,
    title: 'You approve before ordering',
    body: 'Review full totals clearly before confirming any simulated order.',
  },
] as const;

export function AuthSplitLayout({
  children,
  title,
  subtitle,
}: {
  children: React.ReactNode;
  title: string;
  subtitle: string;
}) {
  return (
    <div className="min-h-screen bg-canvas">
      <div className="mx-auto grid min-h-screen max-w-[1220px] grid-cols-1 lg:grid-cols-[minmax(0,1.06fr)_minmax(0,0.94fr)]">
        {/* Left editorial brand panel — visible on desktop, condensed header on mobile */}
        <section
          aria-label="About Twiggy Genie"
          className="hidden flex-col justify-between px-10 py-6 lg:flex xl:px-14"
        >
          <div>
            <TwiggyWordmark size="lg" />
          </div>

          <div className="my-auto max-w-[500px] space-y-4 py-3">
            <div className="space-y-3">
              <p className="inline-flex items-center gap-1.5 rounded-full border border-brand-200/80 bg-brand-50 px-3 py-1 text-xs font-semibold tracking-wide text-brand-800">
                Food ordering demo
              </p>
              <h1 className="text-[2.15rem] font-bold leading-[1.16] tracking-[-0.03em] text-ink xl:text-[2.35rem]">
                Order food the way you actually talk about it.
              </h1>
              <p className="text-[15.5px] leading-relaxed text-ink-secondary">
                Tell Genie what sounds good, how much you want to spend, and what to skip. Your
                diet, allergen, and budget preferences stay active on every meal.
              </p>
            </div>

            <AuthHeroArtwork />

            <ul className="grid grid-cols-1 gap-3 pt-1">
              {highlights.map(({ icon: Icon, title: hTitle, body }) => (
                <li key={hTitle} className="flex items-start gap-3">
                  <span className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-[10px] border border-border bg-surface text-brand-600">
                    <Icon className="h-4 w-4" aria-hidden="true" />
                  </span>
                  <div className="min-w-0">
                    <p className="text-sm font-semibold text-ink">{hTitle}</p>
                    <p className="text-[13px] leading-snug text-ink-secondary">{body}</p>
                  </div>
                </li>
              ))}
            </ul>
          </div>

          <p className="text-xs text-ink-muted">
            Demo only — Twiggy Genie simulates ordering and never places real orders or collects
            payments.
          </p>
        </section>

        {/* Right authentication form surface */}
        <main className="flex flex-col justify-start px-4 pt-10 pb-8 sm:px-8 lg:justify-center lg:px-10 lg:py-8 xl:px-14">
          <div className="mx-auto w-full max-w-[440px]">
            <div className="mb-7 flex flex-col items-start gap-2 lg:hidden">
              <TwiggyWordmark size="md" />
              <p className="text-[13.5px] text-ink-secondary">
                Food ordering demo tailored to your taste, budget, and ingredients to avoid.
              </p>
            </div>

            <m.div
              initial={{ opacity: 0, y: 10 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ duration: 0.22, ease: [0.22, 1, 0.36, 1] }}
              className="rounded-[22px] border border-border bg-surface p-6 shadow-[var(--shadow-soft)] sm:p-8"
            >
              <div className="mb-6 space-y-1.5">
                <h2 className="text-[1.45rem] font-bold tracking-[-0.025em] text-ink">{title}</h2>
                <p className="text-[14px] leading-relaxed text-ink-secondary">{subtitle}</p>
              </div>
              {children}
            </m.div>

            <p className="mt-5 text-center text-xs text-ink-muted lg:hidden">
              Demo only — no real orders or payments are processed.
            </p>
          </div>
        </main>
      </div>
    </div>
  );
}
