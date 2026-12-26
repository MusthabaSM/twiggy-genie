import { useState } from 'react';
import {
  AlertTriangle,
  Clock,
  Loader2,
  Minus,
  Plus,
  RefreshCw,
  ShieldCheck,
  ShoppingBag,
  Store,
  Trash2,
  Wallet,
} from 'lucide-react';
import { EmptyCartIllustration } from '../../components/brand/Illustrations';
import { ErrorPresentationCard } from '../../components/feedback/ErrorPresentationCard';
import { Button } from '../../components/ui/Button';
import { BudgetSummary, DietaryBadge, EmptyState, ErrorBanner } from '../../components/ui/Display';
import { cn } from '../../components/ui/cn';
import { presentError, type ErrorMetaInput } from '../../lib/errors/errorPresentation';
import {
  compareMoneyExact,
  formatInr,
  formatPaise,
  parseMoneyToPaise,
  sumMoneyPaise,
} from '../../lib/formatting';
import {
  ALLERGEN_OPTIONS,
  type CartSnapshot,
  type DietType,
  type PendingPreviewSummary,
  type ProfileResponse,
} from '../../types/api';

const allergenLabelMap = new Map(ALLERGEN_OPTIONS.map((a) => [a.value, a.label]));

function mapVegType(vegType: string): DietType {
  if (vegType === 'egg') return 'eggetarian';
  if (vegType === 'nonveg') return 'nonveg';
  return 'veg';
}

function BudgetUtilizationMeter({
  total,
  effectiveBudget,
  profileBudget,
  remainingBudget,
}: {
  total: string;
  effectiveBudget: string | null;
  profileBudget: string | null;
  remainingBudget: string | null;
}) {
  const effPaise = parseMoneyToPaise(effectiveBudget);
  const totalPaise = parseMoneyToPaise(total) ?? 0n;
  const profPaise = parseMoneyToPaise(profileBudget);
  const showDistinction = profPaise !== null && effPaise !== null && profPaise !== effPaise;

  if (effPaise === null) {
    return (
      <p className="flex items-center justify-between pt-1 text-[12px] text-ink-muted">
        <span className="inline-flex items-center gap-1">
          <Wallet className="h-3.5 w-3.5 text-brand-500" aria-hidden="true" />
          Budget limit
        </span>
        <span>No limit set</span>
      </p>
    );
  }

  if (effPaise === 0n) {
    const over = totalPaise > 0n;
    return (
      <div className="space-y-1 pt-1.5">
        <div className="flex items-center justify-between text-[12px] tabular-nums">
          <span className="inline-flex items-center gap-1 text-ink-secondary">
            <Wallet className="h-3.5 w-3.5 text-brand-500" aria-hidden="true" />
            Effective cap
          </span>
          <span className={cn('font-semibold', over ? 'text-danger' : 'text-ink')}>
            ₹0 budget limit{over ? ` · over by ${formatPaise(totalPaise)}` : ''}
          </span>
        </div>
        {showDistinction && (
          <p className="text-[11px] text-ink-muted tabular-nums">
            Profile cap {formatPaise(profPaise)} · Exact order cap {formatPaise(effPaise)}
          </p>
        )}
      </div>
    );
  }

  const pctRaw = Number((totalPaise * 100n) / effPaise);
  const pct = Math.max(0, Math.min(100, Number.isFinite(pctRaw) ? pctRaw : 0));
  const remPaise = parseMoneyToPaise(remainingBudget) ?? effPaise - totalPaise;
  const isOver = totalPaise > effPaise;
  const isExact = totalPaise === effPaise;

  return (
    <div className="space-y-1.5 pt-1.5">
      <div className="flex items-center justify-between gap-2 text-[12px] tabular-nums">
        <span className="inline-flex items-center gap-1 text-ink-secondary">
          <Wallet className="h-3.5 w-3.5 shrink-0 text-brand-500" aria-hidden="true" />
          <span>{isOver ? 'Over budget' : isExact ? 'At budget limit' : 'Remaining budget'}</span>
        </span>
        <span
          className={cn(
            'font-semibold whitespace-nowrap',
            isOver ? 'text-danger' : isExact ? 'text-brand-800' : 'text-ink',
          )}
        >
          {isOver
            ? `Over by ${formatPaise(totalPaise - effPaise)}`
            : isExact
              ? '₹0 left'
              : `${formatPaise(remPaise)} left`}
        </span>
      </div>
      <div
        role="progressbar"
        aria-label="Budget utilization"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct}
        aria-valuetext={`${formatPaise(totalPaise)} of ${formatPaise(effPaise)}`}
        className="h-1.5 w-full overflow-hidden rounded-full bg-surface-muted"
      >
        <div
          className={cn(
            'h-full rounded-full transition-[width] duration-200',
            isOver ? 'bg-danger' : isExact ? 'bg-brand-700' : 'bg-brand-500',
          )}
          style={{ width: `${pct}%` }}
        />
      </div>
      <p className="text-[11px] text-ink-muted tabular-nums">
        {showDistinction
          ? `Profile cap ${formatPaise(profPaise)} · Order cap ${formatPaise(effPaise)}`
          : `Active cap: ${formatPaise(effPaise)}`}
      </p>
    </div>
  );
}

export interface CartPanelProps {
  profile: ProfileResponse | null;
  cart?: CartSnapshot | null;
  itemCount?: number;
  loading?: boolean;
  error?: string | null;
  actionError?: ErrorMetaInput | null;
  pendingDishIds?: ReadonlySet<string>;
  clearing?: boolean;
  isMutating?: boolean;
  reviewDisabled?: boolean;
  pendingPreview?: PendingPreviewSummary | null;
  previewFresh?: boolean;
  onRetry?: () => void;
  onDismissActionError?: () => void;
  onUpdateQuantity?: (dishId: string, quantity: number) => void;
  onRemoveItem?: (dishId: string) => void;
  onClearCart?: () => void;
  onReviewOrder?: () => void;
  onResumePreview?: () => void;
  onReviewPreferences?: () => void;
}

export function CartPanelContent({
  profile,
  cart,
  itemCount = 0,
  loading = false,
  error = null,
  actionError = null,
  pendingDishIds,
  clearing = false,
  isMutating = false,
  reviewDisabled = false,
  pendingPreview = null,
  previewFresh = false,
  onRetry,
  onDismissActionError,
  onUpdateQuantity,
  onRemoveItem,
  onClearCart,
  onReviewOrder,
  onResumePreview,
  onReviewPreferences,
}: CartPanelProps) {
  const [confirmingClear, setConfirmingClear] = useState(false);
  const isEmpty = !cart || cart.is_empty || cart.items.length === 0;
  const effectiveBudget = cart?.effective_budget ?? profile?.default_budget ?? null;
  const feesTotalPaise = cart
    ? sumMoneyPaise([cart.delivery_fee, cart.platform_fee, cart.tax])
    : 0n;
  const hasBlockingIssues = Boolean(
    cart &&
    (cart.is_open === false || !cart.compatible_with_profile || cart.constraint_issues.length > 0),
  );
  const presentedActionError = actionError
    ? (() => {
        const base = presentError({
          ...actionError,
          hasActiveCart: !isEmpty,
        });
        // Keep only actions that are genuinely wired and non-redundant inside the CartPanel itself.
        return {
          ...base,
          actions: base.actions.filter(
            (act) =>
              act.kind === 'keep_current' ||
              (act.kind === 'review_preferences' && Boolean(onReviewPreferences)) ||
              act.kind === 'refresh_cart',
          ),
        };
      })()
    : null;
  const canReview =
    !isEmpty &&
    !hasBlockingIssues &&
    !isMutating &&
    !loading &&
    !reviewDisabled &&
    Boolean(onReviewOrder);
  const hasFreshPending = Boolean(pendingPreview && previewFresh && !isEmpty);
  const highValuePreview = Boolean(
    pendingPreview &&
    (pendingPreview.requires_extra_approval ||
      compareMoneyExact(pendingPreview.total, '2000.00') === 1),
  );

  return (
    <div className="flex min-h-full flex-col justify-between gap-4 p-4 sm:p-5">
      <div className="flex flex-1 flex-col gap-3">
        {error && (
          <div className="space-y-2">
            <ErrorBanner title="Cart could not refresh" message={error} />
            {onRetry && (
              <button
                type="button"
                onClick={onRetry}
                className="inline-flex cursor-pointer items-center gap-1.5 text-xs font-semibold text-brand-700 hover:underline"
              >
                <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                Try again
              </button>
            )}
          </div>
        )}

        {presentedActionError && (
          <div className="space-y-1.5">
            <ErrorPresentationCard
              presented={presentedActionError}
              disabled={isMutating}
              onAction={(kind) => {
                if (kind === 'keep_current') {
                  onDismissActionError?.();
                } else if (kind === 'review_preferences') {
                  onDismissActionError?.();
                  onReviewPreferences?.();
                } else if (kind === 'refresh_cart') {
                  onDismissActionError?.();
                  onRetry?.();
                }
              }}
            />
            {onDismissActionError && (
              <button
                type="button"
                onClick={onDismissActionError}
                className="cursor-pointer text-[11.5px] font-medium text-ink-muted hover:text-ink"
              >
                Dismiss
              </button>
            )}
          </div>
        )}

        {isEmpty ? (
          <div className="flex flex-1 flex-col items-center justify-center py-3">
            <EmptyState
              illustration={<EmptyCartIllustration className="h-[112px] w-[144px]" />}
              title={loading ? 'Checking your cart…' : 'Your cart is empty'}
              description="Describe a craving to Genie and matching dishes will show up here with live totals."
            />
          </div>
        ) : (
          <div className="space-y-3">
            <div className="rounded-[14px] border border-border bg-surface-subtle/60 px-3.5 py-2.5">
              <div className="flex items-center justify-between gap-2">
                <p className="flex min-w-0 items-center gap-1.5 text-[13.5px] font-bold text-ink">
                  <Store className="h-4 w-4 shrink-0 text-brand-500" aria-hidden="true" />
                  <span className="truncate">{cart.restaurant_name ?? 'Selected kitchen'}</span>
                </p>
                {cart.is_open !== null && (
                  <span
                    className={cn(
                      'shrink-0 rounded-full px-2 py-0.5 text-[10.5px] font-semibold',
                      cart.is_open ? 'bg-success-soft text-success' : 'bg-danger-soft text-danger',
                    )}
                  >
                    {cart.is_open ? 'Open' : 'Closed'}
                  </span>
                )}
              </div>
              <div className="mt-1 flex flex-wrap items-center justify-between gap-2">
                {cart.eta_minutes !== null && (
                  <p className="flex items-center gap-1 text-[12px] text-ink-secondary tabular-nums">
                    <Clock className="h-3.5 w-3.5 text-ink-muted" aria-hidden="true" />
                    <span>Estimated delivery: ~{cart.eta_minutes} min</span>
                  </p>
                )}
                {onClearCart && !confirmingClear && (
                  <button
                    type="button"
                    disabled={isMutating}
                    onClick={() => setConfirmingClear(true)}
                    className="inline-flex min-h-8 cursor-pointer items-center rounded-[8px] px-1.5 text-[12px] font-semibold text-ink-muted transition-colors hover:text-danger disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    Clear cart
                  </button>
                )}
              </div>
            </div>

            {confirmingClear && onClearCart && (
              <div
                role="region"
                aria-label="Confirm clear cart"
                className="rounded-[12px] border border-red-200 bg-danger-soft/75 px-3 py-2.5 text-[12.5px] text-red-950"
              >
                <p className="font-semibold">Clear all items from your cart?</p>
                <div className="mt-2 flex items-center gap-2">
                  <Button
                    size="sm"
                    variant="danger"
                    loading={clearing}
                    disabled={isMutating && !clearing}
                    onClick={() => {
                      setConfirmingClear(false);
                      onClearCart();
                    }}
                  >
                    Clear cart
                  </Button>
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={clearing}
                    onClick={() => setConfirmingClear(false)}
                  >
                    Keep cart
                  </Button>
                </div>
              </div>
            )}

            <ul className="divide-y divide-border rounded-[14px] border border-border bg-surface">
              {cart.items.map((item) => {
                const linePending = Boolean(pendingDishIds?.has(item.dish_id));
                const disableLine = isMutating || clearing;
                return (
                  <li key={item.dish_id} className="space-y-2 p-3" data-cart-dish-id={item.dish_id}>
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <p className="text-[13.5px] font-semibold leading-snug text-ink break-words">
                          {item.name}
                        </p>
                        <div className="mt-1 flex flex-wrap items-center gap-1.5">
                          <DietaryBadge diet={mapVegType(item.veg_type)} compact />
                          {item.jain_friendly && <DietaryBadge diet="jain" compact />}
                          <span className="text-[11.5px] text-ink-muted tabular-nums">
                            {formatInr(item.unit_price)} each
                          </span>
                        </div>
                      </div>
                      <span className="shrink-0 text-[13.5px] font-bold text-ink tabular-nums">
                        {formatInr(item.line_total)}
                      </span>
                    </div>

                    {(onUpdateQuantity || onRemoveItem) && (
                      <div className="flex items-center justify-between gap-2">
                        <div
                          className="inline-flex items-center rounded-[10px] border border-border-strong bg-canvas"
                          role="group"
                          aria-label={`Quantity controls for ${item.name}`}
                        >
                          {item.quantity <= 1 ? (
                            <button
                              type="button"
                              aria-label={`Remove ${item.name}`}
                              disabled={disableLine}
                              onClick={() => onRemoveItem?.(item.dish_id)}
                              className="inline-flex h-9 w-9 cursor-pointer items-center justify-center rounded-l-[9px] text-danger transition-colors hover:bg-danger-soft disabled:cursor-not-allowed disabled:opacity-45"
                            >
                              <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                            </button>
                          ) : (
                            <button
                              type="button"
                              aria-label={`Decrease quantity of ${item.name}`}
                              disabled={disableLine}
                              onClick={() => onUpdateQuantity?.(item.dish_id, item.quantity - 1)}
                              className="inline-flex h-9 w-9 cursor-pointer items-center justify-center rounded-l-[9px] text-ink-secondary transition-colors hover:bg-surface-subtle hover:text-ink disabled:cursor-not-allowed disabled:opacity-45"
                            >
                              <Minus className="h-3.5 w-3.5" aria-hidden="true" />
                            </button>
                          )}
                          <span
                            aria-live="polite"
                            className="inline-flex h-9 min-w-8 items-center justify-center px-1.5 text-[13px] font-bold text-ink tabular-nums"
                          >
                            {linePending ? (
                              <Loader2
                                className="h-3.5 w-3.5 animate-spin text-brand-600"
                                aria-label="Updating quantity"
                              />
                            ) : (
                              item.quantity
                            )}
                          </span>
                          <button
                            type="button"
                            aria-label={`Increase quantity of ${item.name}`}
                            disabled={disableLine}
                            onClick={() => onUpdateQuantity?.(item.dish_id, item.quantity + 1)}
                            className="inline-flex h-9 w-9 cursor-pointer items-center justify-center rounded-r-[9px] text-brand-700 transition-colors hover:bg-brand-50 disabled:cursor-not-allowed disabled:opacity-45"
                          >
                            <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                          </button>
                        </div>

                        {item.quantity > 1 && onRemoveItem && (
                          <button
                            type="button"
                            disabled={disableLine}
                            onClick={() => onRemoveItem(item.dish_id)}
                            className="inline-flex h-9 cursor-pointer items-center gap-1 rounded-[8px] px-2 text-[12px] font-medium text-ink-muted transition-colors hover:bg-danger-soft hover:text-danger disabled:cursor-not-allowed disabled:opacity-45"
                          >
                            <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                            Remove
                          </button>
                        )}
                      </div>
                    )}

                    {item.blocked_reasons.length > 0 && (
                      <p className="flex items-center gap-1 text-[11.5px] text-danger">
                        <AlertTriangle className="h-3 w-3 shrink-0" aria-hidden="true" />
                        <span>Needs attention before ordering</span>
                      </p>
                    )}
                  </li>
                );
              })}
            </ul>

            {cart.constraint_issues.length > 0 && (
              <div
                role="alert"
                className="rounded-[12px] border border-red-200 bg-danger-soft px-3 py-2.5 text-[12px] text-danger"
              >
                <p className="font-semibold">Preference check</p>
                <ul className="mt-1 list-disc space-y-0.5 pl-4">
                  {cart.constraint_issues.map((issue, idx) => (
                    <li key={idx}>{issue}</li>
                  ))}
                </ul>
              </div>
            )}

            {/* Authoritative server totals (exact integer paise sum, zero float math) */}
            <div className="space-y-1.5 rounded-[14px] border border-border bg-surface px-3.5 py-3 text-[13px]">
              <div className="flex items-center justify-between text-ink-secondary tabular-nums">
                <span>
                  Subtotal ({itemCount} item{itemCount === 1 ? '' : 's'})
                </span>
                <span>{formatInr(cart.subtotal)}</span>
              </div>
              <div className="flex items-center justify-between text-ink-secondary tabular-nums">
                <span>Delivery &amp; fees</span>
                <span>{formatPaise(feesTotalPaise)}</span>
              </div>
              <div className="flex items-center justify-between border-t border-border pt-2 text-[14.5px] font-bold text-ink tabular-nums">
                <span>Payable total</span>
                <span>{formatInr(cart.total)}</span>
              </div>
              <BudgetUtilizationMeter
                total={cart.total}
                effectiveBudget={cart.effective_budget}
                profileBudget={profile?.default_budget ?? null}
                remainingBudget={cart.remaining_budget}
              />
            </div>
          </div>
        )}
      </div>

      <div className="space-y-2.5 border-t border-border pt-4">
        {!isEmpty && hasFreshPending && onResumePreview && (
          <Button
            fullWidth
            variant="secondary"
            leftIcon={<ShieldCheck className="h-4 w-4 text-brand-600" aria-hidden="true" />}
            onClick={onResumePreview}
          >
            {pendingPreview?.stage === 'high_value'
              ? 'One more confirmation needed'
              : highValuePreview
                ? 'Resume high-value review'
                : 'Resume pending review'}
          </Button>
        )}

        {!isEmpty && onReviewOrder && (
          <Button fullWidth disabled={!canReview} loading={clearing} onClick={onReviewOrder}>
            {cart.is_open === false ? 'Kitchen is closed' : 'Review order'}
          </Button>
        )}

        {isEmpty && <BudgetSummary defaultBudget={effectiveBudget} />}

        {profile && (
          <div className="space-y-1.5 rounded-[14px] border border-border bg-surface px-3.5 py-3">
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-semibold uppercase tracking-[0.06em] text-ink-muted">
                Your food preferences
              </span>
              <DietaryBadge diet={cart?.order_constraints?.diet ?? profile.diet} compact />
            </div>
            <p className="text-xs leading-relaxed text-ink-secondary">
              {profile.allergens.length > 0
                ? `Avoiding: ${profile.allergens.map((c) => allergenLabelMap.get(c) ?? c).join(', ')}`
                : 'No ingredients to avoid set yet.'}
            </p>
            {cart?.order_constraints?.max_eta_minutes && (
              <p className="text-[11.5px] text-ink-muted">
                This order: deliver within {cart.order_constraints.max_eta_minutes} min
              </p>
            )}
          </div>
        )}

        <p className="text-center text-[12px] text-ink-muted">
          Simulated ordering · Prices include all charges
        </p>
      </div>
    </div>
  );
}

export function DesktopCartAside(props: CartPanelProps) {
  const itemCount = props.itemCount ?? 0;
  return (
    <aside
      aria-label="Live cart"
      className="hidden h-dvh w-[var(--cart-width)] shrink-0 flex-col border-l border-border bg-surface xl:sticky xl:top-0 xl:flex"
    >
      <div className="flex h-16 shrink-0 items-center justify-between border-b border-border px-5">
        <div className="flex items-center gap-2">
          <ShoppingBag className="h-4.5 w-4.5 text-ink" aria-hidden="true" />
          <h2 className="text-[15px] font-bold text-ink">Your cart</h2>
        </div>
        <span
          aria-label={`${itemCount} item${itemCount === 1 ? '' : 's'} in cart`}
          className={cn(
            'inline-flex h-6 min-w-6 items-center justify-center rounded-full px-2 text-xs font-semibold tabular-nums',
            itemCount > 0 ? 'bg-brand-700 text-white' : 'bg-surface-subtle text-ink-secondary',
          )}
        >
          {itemCount}
        </span>
      </div>
      <div className="flex-1 overflow-y-auto">
        <CartPanelContent {...props} />
      </div>
    </aside>
  );
}
