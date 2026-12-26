import { useEffect, useRef, useState, type KeyboardEvent, type MouseEvent } from 'react';
import { useNavigate } from 'react-router-dom';
import { m } from 'motion/react';
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  MapPin,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Store,
  Wallet,
} from 'lucide-react';
import { Button } from '../../components/ui/Button';
import { DietaryBadge, ErrorBanner } from '../../components/ui/Display';
import { Drawer } from '../../components/ui/Drawer';
import { compareMoneyExact, formatInr, formatPaise, sumMoneyPaise } from '../../lib/formatting';
import {
  ALLERGEN_OPTIONS,
  type CartSnapshot,
  type DietType,
  type PendingPreviewSummary,
  type ProfileResponse,
} from '../../types/api';
import { useCart } from '../cart/CartContext';
import { useCheckout } from './CheckoutContext';

const allergenMap = new Map(ALLERGEN_OPTIONS.map((a) => [a.value, a.label]));
const HIGH_VALUE_STAGE_GUARD_MS = 650;

function formatItemCount(count: number): string {
  return `${count} ${count === 1 ? 'item' : 'items'}`;
}

interface PreviewAllergenResolution {
  listedLabels: string[];
  knownCount: number;
  missingCount: number;
}

function resolvePreviewAllergens(
  preview: PendingPreviewSummary,
  cart: CartSnapshot | null,
): PreviewAllergenResolution {
  const previewItems = preview.items ?? [];
  if (previewItems.length === 0) {
    return { listedLabels: [], knownCount: 0, missingCount: 0 };
  }
  const byDishId =
    cart && cart.restaurant_id === preview.restaurant_id
      ? new Map(cart.items.map((item) => [item.dish_id, item.allergens]))
      : new Map<string, string[]>();
  const listedSet = new Set<string>();
  let knownCount = 0;
  let missingCount = 0;
  for (const item of previewItems) {
    const tags = byDishId.get(item.dish_id);
    if (!Array.isArray(tags)) {
      missingCount += 1;
      continue;
    }
    knownCount += 1;
    for (const code of tags) {
      if (code.trim()) {
        listedSet.add(allergenMap.get(code as never) ?? code);
      }
    }
  }
  return {
    listedLabels: Array.from(listedSet).sort((a, b) => a.localeCompare(b)),
    knownCount,
    missingCount,
  };
}

function AllergenTransparencyRows({
  allergenCodes,
  resolution,
}: {
  allergenCodes: string[];
  resolution: PreviewAllergenResolution;
}) {
  const exclusionsText =
    allergenCodes.length > 0
      ? allergenCodes.map((c) => allergenMap.get(c as never) ?? c).join(', ')
      : 'None selected';

  let catalogueText = 'Unavailable right now';
  if (resolution.knownCount > 0 && resolution.missingCount === 0) {
    catalogueText =
      resolution.listedLabels.length > 0
        ? resolution.listedLabels.join(', ')
        : 'None tagged on these dishes';
  } else if (resolution.knownCount > 0 && resolution.missingCount > 0) {
    catalogueText =
      resolution.listedLabels.length > 0
        ? `${resolution.listedLabels.join(', ')} (some dish tags unavailable)`
        : 'Some dish tags unavailable right now';
  }

  return (
    <div className="space-y-1 text-[12px] leading-snug text-ink-secondary">
      <p>
        <span className="font-semibold text-ink">Your exclusions:</span> {exclusionsText}
      </p>
      <p>
        <span className="font-semibold text-ink">Catalogue-listed allergens:</span> {catalogueText}
      </p>
      <p className="text-[11.5px] text-ink-muted">
        Menu tags reflect catalogue data only and are not a guarantee of allergen safety.
      </p>
    </div>
  );
}

function formatCountdown(remainingMs: number): string {
  const totalSec = Math.max(0, Math.floor(remainingMs / 1000));
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return `${mins}:${String(secs).padStart(2, '0')}`;
}

export function CheckoutSheet({
  profile,
  isMobile,
}: {
  profile: ProfileResponse | null;
  isMobile: boolean;
}) {
  const navigate = useNavigate();
  const { cart } = useCart();
  const {
    pendingPreview,
    placedOrder,
    invalidReason,
    invalidMessage,
    uncertainOutcome,
    isSheetOpen,
    isSubmitting,
    actionError,
    stageEnteredAtMs,
    closeSheet,
    clearPlacedOrder,
    requestPreview,
    submitApprovalAction,
    reconcileUncertainOutcome,
  } = useCheckout();

  const [nowMs, setNowMs] = useState(() => Date.now());
  const [stageGuardReady, setStageGuardReady] = useState(true);
  const [stageKeyReleased, setStageKeyReleased] = useState(true);
  const heldConfirmKeyRef = useRef(false);

  // Tick every second only while an active unexpired preview sheet is open.
  useEffect(() => {
    if (!isSheetOpen || !pendingPreview || placedOrder || uncertainOutcome) return;
    setNowMs(Date.now());
    const id = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [isSheetOpen, pendingPreview, placedOrder, uncertainOutcome]);

  // Prevent a fast double-click or auto-repeat from Stage 1 satisfying Stage 2.
  useEffect(() => {
    if (pendingPreview?.stage !== 'high_value') {
      setStageGuardReady(true);
      return;
    }
    const elapsed = Date.now() - stageEnteredAtMs;
    if (elapsed >= HIGH_VALUE_STAGE_GUARD_MS) {
      setStageGuardReady(true);
      return;
    }
    setStageGuardReady(false);
    const timer = window.setTimeout(
      () => setStageGuardReady(true),
      HIGH_VALUE_STAGE_GUARD_MS - elapsed,
    );
    return () => window.clearTimeout(timer);
  }, [pendingPreview?.stage, stageEnteredAtMs]);

  // Track Enter/Space release and window blur continuously across both stages and submission.
  useEffect(() => {
    const onKeyUp = (e: globalThis.KeyboardEvent) => {
      if (e.key === 'Enter' || e.key === ' ') {
        heldConfirmKeyRef.current = false;
        setStageKeyReleased(true);
      }
    };
    const onBlur = () => {
      heldConfirmKeyRef.current = false;
      setStageKeyReleased(true);
    };
    window.addEventListener('keyup', onKeyUp);
    window.addEventListener('blur', onBlur);
    return () => {
      window.removeEventListener('keyup', onKeyUp);
      window.removeEventListener('blur', onBlur);
    };
  }, []);

  // Require a fresh key release if Enter/Space is still held down when entering Stage 2.
  useEffect(() => {
    if (pendingPreview?.stage !== 'high_value' || !heldConfirmKeyRef.current) {
      setStageKeyReleased(true);
      return;
    }
    setStageKeyReleased(false);
  }, [pendingPreview?.stage]);

  const expiresMs = pendingPreview ? Date.parse(pendingPreview.expires_at) : NaN;
  const remainingMs = Number.isFinite(expiresMs) ? expiresMs - nowMs : Infinity;
  const isLocallyExpired = Boolean(
    pendingPreview && !isSubmitting && Number.isFinite(expiresMs) && remainingMs <= 0,
  );
  const effectiveInvalidReason = invalidReason ?? (isLocallyExpired ? 'expired' : null);
  const effectiveInvalidMessage =
    invalidMessage ??
    (isLocallyExpired ? 'Your confirmation has expired. Request a fresh preview.' : null);

  const isHighValueThreshold = Boolean(
    pendingPreview &&
    (pendingPreview.requires_extra_approval ||
      compareMoneyExact(pendingPreview.total, '2000.00') === 1),
  );
  const isHighValueStage = Boolean(
    pendingPreview && pendingPreview.stage === 'high_value' && !effectiveInvalidReason,
  );

  const title = placedOrder
    ? 'Order placed'
    : uncertainOutcome
      ? uncertainOutcome.stageWasFinal
        ? 'Checking order status'
        : 'Checking review step'
      : effectiveInvalidReason
        ? 'Review updated order'
        : isHighValueStage
          ? 'Confirm high-value order'
          : 'Order preview';

  const handleConfirmKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (event.repeat) {
      event.preventDefault();
      return;
    }
    if (event.key === 'Enter' || event.key === ' ') {
      heldConfirmKeyRef.current = true;
    }
  };

  const handleConfirmClick = (event: MouseEvent<HTMLButtonElement>) => {
    if (!pendingPreview || isSubmitting || effectiveInvalidReason || uncertainOutcome) return;
    if (event.detail > 1) return;
    void submitApprovalAction('confirm_order', pendingPreview.preview_ref);
  };

  const handleHighValueConfirmClick = (event: MouseEvent<HTMLButtonElement>) => {
    if (
      !pendingPreview ||
      isSubmitting ||
      effectiveInvalidReason ||
      uncertainOutcome ||
      !stageGuardReady ||
      !stageKeyReleased
    ) {
      return;
    }
    if (event.detail > 1) return;
    void submitApprovalAction('confirm_high_value', pendingPreview.preview_ref);
  };

  const handleRejectClick = () => {
    if (!pendingPreview || isSubmitting) return;
    void submitApprovalAction('reject_preview', pendingPreview.preview_ref);
  };

  const handleFreshPreview = () => {
    closeSheet();
    requestPreview();
  };

  const feesPaise = pendingPreview
    ? sumMoneyPaise([pendingPreview.delivery_fee, pendingPreview.platform_fee, pendingPreview.tax])
    : 0n;

  const dietLabel = (pendingPreview?.effective_diet ?? profile?.diet) as DietType | undefined;
  const allergenCodes =
    pendingPreview?.excluded_allergens && pendingPreview.excluded_allergens.length > 0
      ? pendingPreview.excluded_allergens
      : (profile?.allergens ?? []);
  const previewAllergens = pendingPreview
    ? resolvePreviewAllergens(pendingPreview, cart)
    : { listedLabels: [], knownCount: 0, missingCount: 0 };
  const previewItemCount = pendingPreview?.items
    ? pendingPreview.items.reduce((sum, item) => sum + item.quantity, 0)
    : 0;

  return (
    <Drawer
      open={isSheetOpen}
      onClose={() => {
        if (placedOrder) clearPlacedOrder();
        closeSheet();
      }}
      title={title}
      side={isMobile ? 'bottom' : 'right'}
      className={isMobile ? '' : 'w-[min(460px,94vw)]'}
      bodyClassName="flex flex-1 min-h-0 flex-col overflow-hidden"
    >
      <div className="flex flex-1 min-h-0 flex-col">
        {placedOrder ? (
          <>
            <div className="flex-1 min-h-0 overflow-y-auto space-y-4 px-4 pt-3.5 pb-6 sm:px-5 sm:pt-4">
              <div className="flex flex-col items-center rounded-[16px] border border-emerald-200 bg-success-soft/75 px-4 py-6 text-center">
                <m.div
                  initial={{ scale: 0.85, opacity: 0 }}
                  animate={{ scale: 1, opacity: 1 }}
                  transition={{ duration: 0.25 }}
                  className="mb-3 flex h-12 w-12 items-center justify-center rounded-full bg-success text-white motion-reduce:transition-none"
                >
                  <CheckCircle2 className="h-6 w-6" aria-hidden="true" />
                </m.div>
                <p className="text-[11.5px] font-semibold uppercase tracking-[0.07em] text-success">
                  Status · {placedOrder.status}
                </p>
                <h3 className="mt-1 text-[20px] font-bold text-ink">Simulated order placed</h3>
                <p className="mt-1 text-[13.5px] text-ink-secondary">
                  {placedOrder.restaurantName} · Estimated ~{placedOrder.estimatedEtaMinutes} min
                </p>
              </div>

              <div className="space-y-2.5 rounded-[14px] border border-border bg-surface p-4 text-[13px]">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-ink-muted">Order reference</span>
                  <span
                    className="font-mono text-[12px] font-semibold text-ink break-all"
                    title={placedOrder.orderId}
                  >
                    {placedOrder.orderId.slice(0, 8)}…{placedOrder.orderId.slice(-4)}
                  </span>
                </div>
                {placedOrder.items.length > 0 && (
                  <ul className="divide-y divide-border/70 border-y border-border/70 py-1.5">
                    {placedOrder.items.map((item) => (
                      <li
                        key={item.dish_id}
                        className="flex items-center justify-between gap-2 py-1 text-ink-secondary"
                      >
                        <span className="min-w-0 truncate">
                          {item.dish_name} × {item.quantity}
                        </span>
                        <span className="shrink-0 font-semibold text-ink tabular-nums">
                          {formatInr(item.line_total)}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
                <div className="flex items-center justify-between text-[15px] font-bold text-ink tabular-nums">
                  <span>Total paid (simulated)</span>
                  <span>{formatInr(placedOrder.total)}</span>
                </div>
                {placedOrder.extraApprovalConfirmed && (
                  <p className="flex items-center gap-1.5 rounded-[10px] bg-brand-50 px-2.5 py-1.5 text-[12px] font-medium text-brand-800">
                    <ShieldCheck className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                    Confirmed with two-step high-value approval.
                  </p>
                )}
                <p className="flex items-start gap-1.5 pt-1 text-[12px] text-ink-secondary">
                  <MapPin
                    className="mt-0.5 h-3.5 w-3.5 shrink-0 text-brand-500"
                    aria-hidden="true"
                  />
                  <span className="break-words">{placedOrder.deliveryAddress}</span>
                </p>
                {placedOrder.cartVerifiedEmpty !== null && (
                  <p className="text-[12px] text-ink-muted">
                    {placedOrder.cartVerifiedEmpty
                      ? 'Your cart has been cleared.'
                      : 'We are syncing your updated cart.'}
                  </p>
                )}
              </div>

              <p className="rounded-[12px] border border-dashed border-border-strong bg-surface-subtle/60 px-3.5 py-2.5 text-[12px] leading-relaxed text-ink-secondary">
                This is a simulated order. No real payment or delivery will occur.
              </p>
            </div>

            <div className="shrink-0 space-y-2 border-t border-border bg-surface px-4 pt-3 pb-[max(1rem,env(safe-area-inset-bottom))] sm:px-5">
              <Button
                key="track-placed-order-btn"
                fullWidth
                type="button"
                variant="primary"
                onClick={() => {
                  const id = placedOrder.orderId;
                  clearPlacedOrder();
                  closeSheet();
                  navigate(`/orders/${encodeURIComponent(id)}`);
                }}
              >
                Track order
              </Button>
              <Button
                key="continue-exploring-btn"
                fullWidth
                type="button"
                variant="secondary"
                onClick={() => {
                  clearPlacedOrder();
                  closeSheet();
                }}
              >
                Continue exploring
              </Button>
            </div>
          </>
        ) : uncertainOutcome ? (
          <>
            <div className="flex-1 min-h-0 overflow-y-auto space-y-4 px-4 pt-3.5 pb-6 sm:px-5 sm:pt-4">
              <div
                role="alert"
                className="rounded-[16px] border border-amber-200 bg-warning-soft p-4 text-amber-950"
              >
                <div className="flex items-start gap-2.5">
                  <AlertTriangle
                    className="mt-0.5 h-5 w-5 shrink-0 text-warning"
                    aria-hidden="true"
                  />
                  <div className="space-y-1">
                    <h3 className="text-[15px] font-bold">
                      {uncertainOutcome.stageWasFinal
                        ? "We couldn't verify your order status"
                        : 'First confirmation step unconfirmed'}
                    </h3>
                    <p className="text-[13px] leading-relaxed">{uncertainOutcome.message}</p>
                  </div>
                </div>
              </div>

              <div className="space-y-2 rounded-[14px] border border-border bg-surface p-4 text-[13px]">
                <p className="font-semibold text-ink">Latest account check</p>
                <p className="text-ink-secondary">
                  Orders:{' '}
                  <span className="font-medium text-ink">
                    {uncertainOutcome.checking
                      ? 'Checking…'
                      : uncertainOutcome.matchingOrder
                        ? `Confirmed order ${uncertainOutcome.matchingOrder.order_id.slice(0, 8)}… (${uncertainOutcome.matchingOrder.status})`
                        : uncertainOutcome.ordersChecked
                          ? 'No confirmed order link found yet'
                          : 'Unavailable right now'}
                  </span>
                </p>
                <p className="text-ink-secondary">
                  Cart:{' '}
                  <span className="font-medium text-ink">
                    {uncertainOutcome.checking
                      ? 'Checking…'
                      : uncertainOutcome.cartChecked
                        ? uncertainOutcome.cartEmpty
                          ? 'Empty (may indicate completion)'
                          : 'Still holds items'
                        : 'Unavailable right now'}
                  </span>
                </p>
                {uncertainOutcome.errorText && (
                  <p className="text-[12px] text-warning">{uncertainOutcome.errorText}</p>
                )}
              </div>

              <p className="text-[12px] leading-relaxed text-ink-muted">
                {uncertainOutcome.stageWasFinal
                  ? 'This is a simulated order. Confirmation stays paused until your latest order status is checked.'
                  : 'No order was placed in this step. Check your latest status before continuing.'}
              </p>
            </div>

            <div className="shrink-0 space-y-2 border-t border-border bg-surface px-4 pt-3 pb-[max(1rem,env(safe-area-inset-bottom))] sm:px-5">
              {uncertainOutcome.matchingOrder && (
                <Button
                  key="track-confirmed-match-btn"
                  fullWidth
                  type="button"
                  variant="primary"
                  onClick={() => {
                    const id = uncertainOutcome.matchingOrder!.order_id;
                    closeSheet();
                    navigate(`/orders/${encodeURIComponent(id)}`);
                  }}
                >
                  Track order
                </Button>
              )}
              <Button
                key="check-latest-status-btn"
                fullWidth
                type="button"
                variant="secondary"
                loading={uncertainOutcome.checking}
                leftIcon={<RefreshCw className="h-4 w-4" aria-hidden="true" />}
                onClick={() => void reconcileUncertainOutcome()}
              >
                Check latest status
              </Button>
              <Button fullWidth type="button" variant="ghost" onClick={closeSheet}>
                Close
              </Button>
            </div>
          </>
        ) : !pendingPreview ? (
          <div className="space-y-4 px-4 py-8 text-center sm:px-5">
            <p className="text-[14px] text-ink-secondary">
              No active order preview is open right now.
            </p>
            <Button variant="secondary" onClick={closeSheet}>
              Back to cart
            </Button>
          </div>
        ) : effectiveInvalidReason ? (
          <>
            <div className="flex-1 min-h-0 overflow-y-auto space-y-4 px-4 pt-3.5 pb-6 sm:px-5 sm:pt-4">
              <div
                role="alert"
                className="rounded-[16px] border border-amber-200 bg-warning-soft p-4 text-amber-950"
              >
                <div className="flex items-start gap-2.5">
                  <AlertTriangle
                    className="mt-0.5 h-5 w-5 shrink-0 text-warning"
                    aria-hidden="true"
                  />
                  <div className="space-y-1">
                    <h3 className="text-[15px] font-bold">
                      {effectiveInvalidReason === 'expired'
                        ? 'Preview expired'
                        : effectiveInvalidReason === 'closed'
                          ? 'Kitchen is closed'
                          : effectiveInvalidReason === 'used'
                            ? 'Confirmation already used'
                            : 'Preview needs an update'}
                    </h3>
                    <p className="text-[13px] leading-relaxed">{effectiveInvalidMessage}</p>
                  </div>
                </div>
              </div>
              <div className="space-y-2 rounded-[14px] border border-border bg-surface p-4 text-[13px]">
                <p className="font-semibold text-ink">Previous preview summary</p>
                <div className="flex items-center justify-between gap-2 text-ink-secondary">
                  <span className="truncate">
                    {pendingPreview.restaurant_name ?? 'Selected kitchen'}
                    {previewItemCount > 0 ? ` · ${formatItemCount(previewItemCount)}` : ''}
                  </span>
                  <span className="shrink-0 font-semibold text-ink tabular-nums">
                    {formatInr(pendingPreview.total)}
                  </span>
                </div>
                <p className="text-[12px] text-ink-muted">
                  No order was placed. Your cart remains available for editing.
                </p>
              </div>
            </div>

            <div className="shrink-0 space-y-2 border-t border-border bg-surface px-4 pt-3 pb-[max(1rem,env(safe-area-inset-bottom))] sm:px-5">
              {effectiveInvalidReason !== 'closed' && effectiveInvalidReason !== 'constraint' && (
                <Button fullWidth type="button" onClick={handleFreshPreview}>
                  Request fresh preview
                </Button>
              )}
              <Button fullWidth type="button" variant="secondary" onClick={closeSheet}>
                Edit cart
              </Button>
            </div>
          </>
        ) : isHighValueStage ? (
          <>
            <div className="flex-1 min-h-0 overflow-y-auto space-y-3 px-4 pt-3 pb-6 sm:px-5 sm:pt-4">
              <div className="rounded-[14px] border border-amber-300 bg-warning-soft/90 p-3 text-amber-950 sm:rounded-[16px] sm:p-4">
                <div className="flex items-start gap-2.5">
                  <ShieldAlert
                    className="mt-0.5 h-5 w-5 shrink-0 text-warning"
                    aria-hidden="true"
                  />
                  <div className="space-y-0.5">
                    <p className="text-[11px] font-semibold uppercase tracking-[0.07em] text-warning sm:text-[11.5px]">
                      Step 2 of 2 · High-value order
                    </p>
                    <h3 className="text-[15.5px] font-bold sm:text-[16.5px]">
                      Final confirmation required
                    </h3>
                    <p className="text-[12.5px] leading-snug sm:text-[13px] sm:leading-relaxed">
                      Above ₹2,000 — review details and confirm again to place this simulated order.
                      No order has been placed yet.
                    </p>
                  </div>
                </div>
              </div>

              <div className="space-y-2.5 rounded-[14px] border border-border bg-surface p-3.5 sm:rounded-[16px] sm:p-4">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="min-w-0">
                    <p className="text-[11px] font-semibold uppercase tracking-[0.06em] text-ink-muted sm:text-[11.5px]">
                      Exact payable total
                    </p>
                    <p className="text-[24px] font-bold leading-tight tracking-tight text-ink tabular-nums sm:text-[28px]">
                      {formatInr(pendingPreview.total)}
                    </p>
                  </div>
                  {Number.isFinite(remainingMs) && (
                    <span
                      aria-live="off"
                      aria-label={`Preview expires in ${formatCountdown(remainingMs)}`}
                      className="inline-flex shrink-0 items-center gap-1 rounded-full bg-surface-subtle px-2.5 py-1 text-[11.5px] font-medium whitespace-nowrap text-ink-secondary tabular-nums ring-1 ring-border sm:text-[12px]"
                    >
                      <Clock className="h-3.5 w-3.5" aria-hidden="true" />
                      Preview expires in {formatCountdown(remainingMs)}
                    </span>
                  )}
                </div>

                <div className="space-y-1.5 border-t border-border/70 pt-2">
                  {dietLabel && <DietaryBadge diet={dietLabel} compact />}
                  <AllergenTransparencyRows
                    allergenCodes={allergenCodes}
                    resolution={previewAllergens}
                  />
                </div>

                <div className="border-t border-border/70 pt-2 text-[12.5px] text-ink-secondary sm:text-[13px]">
                  <p className="flex items-center gap-1.5 font-semibold text-ink">
                    <Store className="h-4 w-4 shrink-0 text-brand-500" aria-hidden="true" />
                    <span className="break-words">
                      {pendingPreview.restaurant_name ?? 'Selected kitchen'}
                    </span>
                    {previewItemCount > 0 && (
                      <span className="font-normal text-ink-muted">
                        · {formatItemCount(previewItemCount)}
                      </span>
                    )}
                  </p>
                  {typeof pendingPreview.estimated_eta_minutes === 'number' && (
                    <p className="mt-1 flex items-center gap-1.5 text-[12.5px] text-ink-secondary tabular-nums">
                      <Clock className="h-3.5 w-3.5 text-ink-muted" aria-hidden="true" />
                      Estimated delivery: ~{pendingPreview.estimated_eta_minutes} min
                    </p>
                  )}
                </div>

                {pendingPreview.items && pendingPreview.items.length > 0 && (
                  <ul className="divide-y divide-border/70 border-y border-border/70 py-1 text-[12.5px] sm:text-[13px]">
                    {pendingPreview.items.map((item) => (
                      <li
                        key={item.dish_id}
                        className="flex items-start justify-between gap-3 py-1.5"
                      >
                        <span className="min-w-0 break-words text-ink">
                          <span className="font-medium">{item.dish_name}</span>{' '}
                          <span className="text-ink-muted tabular-nums">× {item.quantity}</span>
                        </span>
                        <span className="shrink-0 font-semibold text-ink tabular-nums">
                          {formatInr(item.line_total)}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}

                <p className="flex items-start gap-1.5 text-[12.5px] text-ink-secondary">
                  <MapPin
                    className="mt-0.5 h-3.5 w-3.5 shrink-0 text-brand-500"
                    aria-hidden="true"
                  />
                  <span className="break-words">
                    <span className="font-semibold text-ink">
                      {pendingPreview.delivery_address ||
                        pendingPreview.city ||
                        'Delivery location'}
                    </span>
                    {(pendingPreview.city ?? profile?.city)
                      ? ` · ${pendingPreview.city ?? profile?.city}`
                      : ''}
                    {pendingPreview.uses_city_fallback ? ' (central estimate)' : ''}
                  </span>
                </p>
              </div>

              {actionError && (
                <ErrorBanner title="Confirmation could not finish" message={actionError.message} />
              )}
            </div>

            <div className="shrink-0 space-y-2 border-t border-border bg-surface px-4 pt-3 pb-[max(1rem,env(safe-area-inset-bottom))] sm:px-5">
              <Button
                key="confirm-high-value-btn"
                fullWidth
                type="button"
                variant="primary"
                loading={isSubmitting}
                disabled={isSubmitting || !stageGuardReady || !stageKeyReleased}
                onKeyDown={(e) => {
                  if (e.repeat) e.preventDefault();
                }}
                onClick={handleHighValueConfirmClick}
              >
                Confirm {formatInr(pendingPreview.total)} order
              </Button>
              <Button
                key="cancel-high-value-btn"
                fullWidth
                type="button"
                variant="secondary"
                disabled={isSubmitting}
                onClick={handleRejectClick}
              >
                Go back &amp; cancel preview
              </Button>
              <p className="text-center text-[11.5px] text-ink-muted sm:text-[12px]">
                This is a simulated order. No real payment or delivery will occur.
              </p>
            </div>
          </>
        ) : (
          <>
            <div className="flex-1 min-h-0 overflow-y-auto space-y-3.5 px-4 pt-3.5 pb-6 sm:px-5 sm:pt-4">
              <div className="rounded-[14px] border border-border bg-surface-subtle/60 px-3.5 py-3">
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <p className="flex items-center gap-1.5 text-[14.5px] font-bold text-ink">
                      <Store className="h-4 w-4 shrink-0 text-brand-500" aria-hidden="true" />
                      <span className="break-words">
                        {pendingPreview.restaurant_name ?? 'Selected kitchen'}
                      </span>
                    </p>
                    {typeof pendingPreview.estimated_eta_minutes === 'number' && (
                      <p className="mt-1 flex items-center gap-1 text-[12.5px] text-ink-secondary tabular-nums">
                        <Clock className="h-3.5 w-3.5 text-ink-muted" aria-hidden="true" />
                        Estimated delivery: ~{pendingPreview.estimated_eta_minutes} min
                      </p>
                    )}
                  </div>
                  {Number.isFinite(remainingMs) && (
                    <span
                      aria-live="off"
                      aria-label={`Preview expires in ${formatCountdown(remainingMs)}`}
                      className="inline-flex shrink-0 items-center gap-1 rounded-full bg-surface px-2.5 py-1 text-[12px] font-semibold whitespace-nowrap text-ink-secondary tabular-nums ring-1 ring-border"
                    >
                      <Clock className="h-3 w-3 text-ink-muted" aria-hidden="true" />
                      Preview expires in {formatCountdown(remainingMs)}
                    </span>
                  )}
                </div>
              </div>

              {isHighValueThreshold && (
                <div className="flex items-start gap-2 rounded-[12px] border border-amber-200 bg-warning-soft px-3 py-2.5 text-[12.5px] text-amber-950">
                  <ShieldAlert
                    className="mt-0.5 h-4 w-4 shrink-0 text-warning"
                    aria-hidden="true"
                  />
                  <p>
                    Because this total exceeds ₹2,000, a second confirmation step is required after
                    this review.
                  </p>
                </div>
              )}

              {pendingPreview.items && pendingPreview.items.length > 0 && (
                <ul className="divide-y divide-border rounded-[14px] border border-border bg-surface">
                  {pendingPreview.items.map((item) => (
                    <li
                      key={item.dish_id}
                      className="flex items-start justify-between gap-3 px-3.5 py-2.5 text-[13.5px]"
                    >
                      <div className="min-w-0">
                        <p className="font-semibold text-ink break-words">{item.dish_name}</p>
                        <p className="text-[12px] text-ink-muted tabular-nums">
                          {item.quantity} × {formatInr(item.unit_price)}
                        </p>
                      </div>
                      <span className="shrink-0 font-bold text-ink tabular-nums">
                        {formatInr(item.line_total)}
                      </span>
                    </li>
                  ))}
                </ul>
              )}

              <div className="space-y-1.5 rounded-[14px] border border-border bg-surface px-3.5 py-3 text-[13px]">
                {pendingPreview.subtotal !== undefined && (
                  <div className="flex items-center justify-between text-ink-secondary tabular-nums">
                    <span>Subtotal</span>
                    <span>{formatInr(pendingPreview.subtotal)}</span>
                  </div>
                )}
                <div className="flex items-center justify-between text-ink-secondary tabular-nums">
                  <span>Delivery &amp; fees</span>
                  <span>{formatPaise(feesPaise)}</span>
                </div>
                <div className="flex items-center justify-between border-t border-border pt-2 text-[15px] font-bold text-ink tabular-nums">
                  <span>Final payable</span>
                  <span>{formatInr(pendingPreview.total)}</span>
                </div>
                {pendingPreview.effective_budget && (
                  <p className="flex items-center justify-between pt-1 text-[12px] text-ink-secondary tabular-nums">
                    <span className="inline-flex items-center gap-1">
                      <Wallet className="h-3.5 w-3.5 text-brand-500" aria-hidden="true" />
                      Active budget
                    </span>
                    <span>
                      {formatInr(pendingPreview.effective_budget)}
                      {pendingPreview.remaining_budget !== null &&
                      pendingPreview.remaining_budget !== undefined
                        ? ` (${formatInr(pendingPreview.remaining_budget)} left)`
                        : ''}
                    </span>
                  </p>
                )}
              </div>

              <div className="space-y-2 rounded-[14px] border border-border bg-surface px-3.5 py-3 text-[12.5px]">
                <div className="flex items-start gap-2">
                  <MapPin
                    className="mt-0.5 h-3.5 w-3.5 shrink-0 text-brand-500"
                    aria-hidden="true"
                  />
                  <div className="min-w-0">
                    <p className="font-semibold text-ink">
                      {pendingPreview.delivery_address ||
                        pendingPreview.city ||
                        'Delivery location'}
                    </p>
                    <p className="text-ink-muted">
                      {pendingPreview.city ?? profile?.city ?? ''}
                      {pendingPreview.uses_city_fallback ? ' · Central city estimate' : ''}
                    </p>
                  </div>
                </div>
                <div className="space-y-1.5 border-t border-border/70 pt-2">
                  {dietLabel && <DietaryBadge diet={dietLabel} compact />}
                  <AllergenTransparencyRows
                    allergenCodes={allergenCodes}
                    resolution={previewAllergens}
                  />
                </div>
              </div>

              {actionError && (
                <ErrorBanner title="Could not confirm preview" message={actionError.message} />
              )}
            </div>

            <div className="shrink-0 space-y-2 border-t border-border bg-surface px-4 pt-3 pb-[max(1rem,env(safe-area-inset-bottom))] sm:px-5">
              <Button
                key="confirm-standard-btn"
                fullWidth
                type="button"
                variant="primary"
                loading={isSubmitting}
                disabled={isSubmitting}
                onKeyDown={handleConfirmKeyDown}
                onClick={handleConfirmClick}
              >
                {isHighValueThreshold
                  ? `Continue to final confirmation · ${formatInr(pendingPreview.total)}`
                  : `Confirm order · ${formatInr(pendingPreview.total)}`}
              </Button>
              <div className="grid grid-cols-2 gap-2">
                <Button
                  type="button"
                  variant="secondary"
                  disabled={isSubmitting}
                  onClick={closeSheet}
                >
                  Edit cart
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  disabled={isSubmitting}
                  onClick={handleRejectClick}
                >
                  Cancel preview
                </Button>
              </div>
              <p className="text-center text-[11.5px] text-ink-muted sm:text-[12px]">
                This is a simulated order. No real payment or delivery will occur.
              </p>
            </div>
          </>
        )}
      </div>
    </Drawer>
  );
}
