import { cn } from '../ui/cn';

interface TwiggyLogoMarkProps {
  size?: number;
  className?: string;
}

/**
 * Original Twiggy Genie mark: warm rounded flame tile holding a culinary leaf
 * silhouette with a negative-space genie sparkle at its heart.
 */
export function TwiggyLogoMark({ size = 32, className }: TwiggyLogoMarkProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      fill="none"
      aria-hidden="true"
      className={cn('shrink-0', className)}
    >
      <rect width="32" height="32" rx="9" fill="#F4511E" />
      <path
        d="M9.1 17.5C9.1 12.1 13.1 7.9 20.3 7.5c.8 0 1.4.6 1.3 1.4-.5 6.8-4.7 12.1-10.1 13.7-.9.3-1.8-.3-2-1.2-.2-.9-.4-2.3-.4-3.9Z"
        fill="#FFFFFF"
      />
      <path
        d="M16 12.1c.4 1.9 1.1 2.6 3 3-1.9.4-2.6 1.1-3 3-.4-1.9-1.1-2.6-3-3 1.9-.4 2.6-1.1 3-3Z"
        fill="#C2360C"
      />
      <path
        d="M10.7 24.4c1.4-2.8 4.1-5.1 7.3-6.6"
        stroke="#FFFFFF"
        strokeWidth="1.6"
        strokeLinecap="round"
      />
    </svg>
  );
}

interface TwiggyWordmarkProps {
  size?: 'sm' | 'md' | 'lg';
  compact?: boolean;
  className?: string;
}

export function TwiggyWordmark({ size = 'md', compact = false, className }: TwiggyWordmarkProps) {
  const markSize = size === 'lg' ? 38 : size === 'sm' ? 28 : 32;
  const textClass =
    size === 'lg'
      ? 'text-[1.45rem] leading-none'
      : size === 'sm'
        ? 'text-[1.02rem] leading-none'
        : 'text-[1.16rem] leading-none';

  return (
    <span className={cn('inline-flex items-center gap-2.5 select-none', className)}>
      <TwiggyLogoMark size={markSize} />
      {!compact && (
        <span className={cn('tracking-[-0.025em] text-ink', textClass)}>
          <span className="font-bold">Twiggy</span>{' '}
          <span className="font-medium text-brand-700">Genie</span>
        </span>
      )}
    </span>
  );
}
