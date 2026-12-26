import { AlertCircle, Check, Wallet } from 'lucide-react';
import type { DietType } from '../../types/api';
import { formatInr, getUserInitials } from '../../lib/formatting';
import { cn } from './cn';

/**
 * Standard Indian dietary marker (square + filled dot/triangle) paired with text
 * so meaning is never conveyed by colour alone.
 */
export function DietaryBadge({
  diet,
  compact = false,
  className,
}: {
  diet: DietType;
  compact?: boolean;
  className?: string;
}) {
  const meta: Record<
    DietType,
    { label: string; short: string; stroke: string; bg: string; text: string }
  > = {
    veg: {
      label: 'Vegetarian',
      short: 'Veg',
      stroke: 'border-success text-success',
      bg: 'bg-success-soft',
      text: 'text-success',
    },
    jain: {
      label: 'Jain',
      short: 'Jain',
      stroke: 'border-jain text-jain',
      bg: 'bg-jain-soft',
      text: 'text-jain',
    },
    eggetarian: {
      label: 'Eggetarian',
      short: 'Egg',
      stroke: 'border-warning text-warning',
      bg: 'bg-warning-soft',
      text: 'text-warning',
    },
    nonveg: {
      label: 'Non-vegetarian',
      short: 'Non-veg',
      stroke: 'border-danger text-danger',
      bg: 'bg-danger-soft',
      text: 'text-danger',
    },
  };
  const info = meta[diet];

  return (
    <span
      className={cn(
        'inline-flex items-center gap-1.5 rounded-full border border-transparent px-2.5 py-0.5 text-xs font-semibold',
        info.bg,
        info.text,
        className,
      )}
    >
      <span
        aria-hidden="true"
        className={cn(
          'inline-flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-[3px] border',
          info.stroke,
        )}
      >
        <span
          className={cn(
            'block h-1.5 w-1.5 rounded-full',
            diet === 'nonveg'
              ? 'bg-danger'
              : diet === 'eggetarian'
                ? 'bg-warning'
                : diet === 'jain'
                  ? 'bg-jain'
                  : 'bg-success',
          )}
        />
      </span>
      <span>{compact ? info.short : info.label}</span>
    </span>
  );
}

export function PreferenceChip({
  label,
  selected,
  onToggle,
  tone = 'brand',
  disabled = false,
}: {
  label: string;
  selected: boolean;
  onToggle: () => void;
  tone?: 'brand' | 'danger';
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      aria-pressed={selected}
      disabled={disabled}
      onClick={onToggle}
      className={cn(
        'inline-flex min-h-10 cursor-pointer items-center gap-1.5 rounded-full border px-3.5 py-1.5 text-[13.5px] font-medium transition-all duration-150 disabled:cursor-not-allowed disabled:opacity-50',
        selected
          ? tone === 'danger'
            ? 'border-danger bg-danger-soft text-danger'
            : 'border-brand-600 bg-brand-50 text-brand-800'
          : 'border-border-strong bg-surface text-ink-secondary hover:border-stone-400 hover:bg-surface-subtle hover:text-ink',
      )}
    >
      {selected && <Check className="h-3.5 w-3.5 shrink-0" strokeWidth={2.5} aria-hidden="true" />}
      <span>{label}</span>
    </button>
  );
}

export function Avatar({
  name,
  email,
  size = 'md',
}: {
  name: string | null | undefined;
  email: string | null;
  size?: 'sm' | 'md' | 'lg';
}) {
  const sizeClass =
    size === 'lg'
      ? 'h-12 w-12 text-base'
      : size === 'sm'
        ? 'h-8 w-8 text-xs'
        : 'h-9 w-9 text-[13px]';
  return (
    <span
      aria-hidden="true"
      className={cn(
        'inline-flex shrink-0 items-center justify-center rounded-full bg-brand-100 font-bold text-brand-800 ring-1 ring-brand-200/80',
        sizeClass,
      )}
    >
      {getUserInitials(name, email)}
    </span>
  );
}

export function ErrorBanner({
  message,
  title = 'Something needs attention',
  className,
}: {
  message: string;
  title?: string;
  className?: string;
}) {
  return (
    <div
      role="alert"
      className={cn(
        'flex items-start gap-2.5 rounded-[12px] border border-red-200 bg-danger-soft px-3.5 py-3 text-sm text-danger',
        className,
      )}
    >
      <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
      <div className="space-y-0.5 min-w-0">
        <p className="font-semibold text-red-900">{title}</p>
        <p className="text-[13.5px] leading-snug text-danger break-words">{message}</p>
      </div>
    </div>
  );
}

export function EmptyState({
  illustration,
  title,
  description,
  action,
  className,
}: {
  illustration?: React.ReactNode;
  title: string;
  description: string;
  action?: React.ReactNode;
  className?: string;
}) {
  return (
    <div className={cn('flex flex-col items-center justify-center text-center', className)}>
      {illustration && <div className="mb-3">{illustration}</div>}
      <h3 className="text-[15.5px] font-semibold text-ink">{title}</h3>
      <p className="mt-1.5 max-w-[24ch] text-[13.5px] leading-relaxed text-ink-secondary">
        {description}
      </p>
      {action && <div className="mt-5">{action}</div>}
    </div>
  );
}

export function BudgetSummary({
  defaultBudget,
  className,
}: {
  defaultBudget: string | null | undefined;
  className?: string;
}) {
  const hasBudget = defaultBudget !== null && defaultBudget !== undefined && defaultBudget !== '';
  return (
    <div className={cn('rounded-[14px] border border-border bg-canvas px-4 py-3.5', className)}>
      <div className="flex items-center justify-between gap-2">
        <span className="inline-flex items-center gap-1.5 text-xs font-semibold uppercase tracking-[0.06em] text-ink-muted">
          <Wallet className="h-3.5 w-3.5 text-brand-500" aria-hidden="true" />
          Default budget
        </span>
        <span className="text-sm font-bold text-ink tabular-nums">
          {hasBudget ? `Up to ${formatInr(defaultBudget)}` : 'No cap'}
        </span>
      </div>
      <p className="mt-1 text-xs text-ink-secondary">
        {hasBudget
          ? 'Applied automatically whenever Genie checks orders for you.'
          : 'Add a default INR cap in Preferences anytime.'}
      </p>
    </div>
  );
}

export function Skeleton({ className }: { className?: string }) {
  return (
    <div
      aria-hidden="true"
      className={cn('animate-pulse rounded-[10px] bg-surface-muted', className)}
    />
  );
}
