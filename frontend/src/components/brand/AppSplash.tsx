import { TwiggyLogoMark } from './TwiggyBrand';

export function AppSplash({ label = 'Loading Twiggy Genie…' }: { label?: string }) {
  return (
    <div
      className="flex min-h-screen flex-col items-center justify-center gap-4 bg-canvas px-6 text-center"
      role="status"
      aria-live="polite"
    >
      <div className="relative flex items-center justify-center">
        <span
          aria-hidden="true"
          className="absolute h-16 w-16 animate-ping rounded-2xl bg-brand-200/50 [animation-duration:1.8s]"
        />
        <TwiggyLogoMark size={44} className="relative shadow-[var(--shadow-soft)]" />
      </div>
      <div className="space-y-1">
        <p className="text-base font-semibold tracking-tight text-ink">
          Twiggy <span className="text-brand-700">Genie</span>
        </p>
        <p className="text-sm text-ink-secondary">{label}</p>
      </div>
    </div>
  );
}
