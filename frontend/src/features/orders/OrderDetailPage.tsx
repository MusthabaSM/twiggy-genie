import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  ArrowLeft,
  Bike,
  CheckCircle2,
  ChefHat,
  Clock,
  MapPin,
  ReceiptText,
  RefreshCw,
  ShieldCheck,
  XCircle,
} from 'lucide-react';
import { useToast } from '../../components/feedback/ToastProvider';
import { Button } from '../../components/ui/Button';
import { EmptyState, ErrorBanner, Skeleton } from '../../components/ui/Display';
import { ApiError } from '../../lib/api/client';
import { getOrderApi } from '../../lib/api/orders';
import { formatInr, formatPaise, sumMoneyPaise } from '../../lib/formatting';
import type { OrderStatus, TrackOrderResult } from '../../types/api';
import { useAuth } from '../auth/AuthContext';
import { CancelOrderDialog } from './CancelOrderDialog';
import {
  eventsShareMinute,
  formatIndianDateTime,
  formatIndianDateTimeWithSeconds,
  formatIndianTimeOnly,
  formatOrderItemCount,
  formatShortOrderRef,
  isValidOrderUuid,
  ORDER_FLOW_STEPS,
  ORDER_STATUS_META,
} from './orderFormatting';
import { useOrderPolling } from './useOrderPolling';

function stepIcon(status: OrderStatus) {
  if (status === 'PLACED') return ReceiptText;
  if (status === 'ACCEPTED') return CheckCircle2;
  if (status === 'PREPARING') return ChefHat;
  if (status === 'OUT_FOR_DELIVERY') return Bike;
  if (status === 'DELIVERED') return CheckCircle2;
  return XCircle;
}

export function OrderDetailPage() {
  const { orderId } = useParams<{ orderId: string }>();
  const { token, profile, status: authStatus } = useAuth();
  const { notify } = useToast();
  const queryClient = useQueryClient();
  const [cancelOpen, setCancelOpen] = useState(false);
  const [isMobile, setIsMobile] = useState(() =>
    typeof window !== 'undefined' ? window.matchMedia('(max-width: 639px)').matches : false,
  );
  const fetchSeqRef = useRef(0);
  const appliedSeqRef = useRef(0);

  useEffect(() => {
    const mq = window.matchMedia('(max-width: 639px)');
    const onChange = (e: MediaQueryListEvent) => setIsMobile(e.matches);
    setIsMobile(mq.matches);
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);

  const validUuid = isValidOrderUuid(orderId);
  const queryKey = useMemo(
    () => ['order-detail', profile?.user_id ?? 'anon', orderId ?? 'none'],
    [orderId, profile?.user_id],
  );

  const orderQuery = useQuery<TrackOrderResult>({
    queryKey,
    queryFn: ({ signal }) => getOrderApi(token!, orderId!, signal),
    enabled: Boolean(authStatus === 'authenticated' && token && profile?.user_id && validUuid),
    staleTime: 0,
    retry: (count, err) => {
      if (
        err instanceof ApiError &&
        (err.status === 404 || err.status === 422 || err.isAuthExpired)
      ) {
        return false;
      }
      return count < 1;
    },
  });

  const order = orderQuery.data ?? null;

  const pollFetcher = useCallback(
    async (signal: AbortSignal) => {
      if (!token || !orderId || !validUuid) return;
      const mySeq = ++fetchSeqRef.current;
      const data = await getOrderApi(token, orderId, signal);
      if (signal.aborted || mySeq < appliedSeqRef.current) return;
      appliedSeqRef.current = mySeq;
      queryClient.setQueryData(queryKey, data);
      void queryClient.invalidateQueries({ queryKey: ['orders', profile?.user_id ?? 'anon'] });
    },
    [orderId, profile?.user_id, queryClient, queryKey, token, validUuid],
  );

  const polling = useOrderPolling({
    enabled: Boolean(
      authStatus === 'authenticated' &&
      token &&
      profile?.user_id &&
      validUuid &&
      !orderQuery.isError &&
      order !== null,
    ),
    isTerminal: Boolean(order?.is_terminal),
    resetKey: `${profile?.user_id ?? 'anon'}:${orderId ?? 'none'}`,
    fetcher: pollFetcher,
    baseIntervalMs: 5_000,
  });

  if (!validUuid) {
    return (
      <div className="mx-auto w-full max-w-[720px] px-4 py-10">
        <div className="rounded-[22px] border border-border bg-surface p-8 shadow-[var(--shadow-soft)]">
          <EmptyState
            illustration={
              <div className="flex h-14 w-14 items-center justify-center rounded-[16px] bg-danger-soft text-danger">
                <XCircle className="h-7 w-7" aria-hidden="true" />
              </div>
            }
            title="Invalid order link"
            description="That order link does not match a valid order identifier."
            action={
              <Link to="/orders">
                <Button variant="secondary">Back to My orders</Button>
              </Link>
            }
          />
        </div>
      </div>
    );
  }

  if (orderQuery.isLoading) {
    return (
      <div
        className="mx-auto w-full max-w-[820px] space-y-4 px-4 py-8 sm:px-6"
        aria-label="Loading order details"
      >
        <Skeleton className="h-5 w-32" />
        <Skeleton className="h-28 w-full rounded-[20px]" />
        <Skeleton className="h-64 w-full rounded-[20px]" />
      </div>
    );
  }

  if (orderQuery.isError || !order) {
    const apiErr = orderQuery.error instanceof ApiError ? orderQuery.error : null;
    const isNotFound = apiErr?.status === 404;
    return (
      <div className="mx-auto w-full max-w-[720px] px-4 py-10">
        {isNotFound ? (
          <div className="rounded-[22px] border border-border bg-surface p-8 shadow-[var(--shadow-soft)]">
            <EmptyState
              illustration={
                <div className="flex h-14 w-14 items-center justify-center rounded-[16px] bg-surface-subtle text-ink-muted">
                  <ReceiptText className="h-7 w-7" aria-hidden="true" />
                </div>
              }
              title="Order not found"
              description="We couldn't find this order in your account."
              action={
                <Link to="/orders">
                  <Button variant="secondary">Back to My orders</Button>
                </Link>
              }
            />
          </div>
        ) : (
          <div className="space-y-4">
            <Link
              to="/orders"
              className="inline-flex items-center gap-1.5 text-[13.5px] font-medium text-ink-secondary hover:text-ink"
            >
              <ArrowLeft className="h-4 w-4" aria-hidden="true" />
              Back to My orders
            </Link>
            <ErrorBanner
              title="Could not load order details"
              message={apiErr?.message ?? 'Check your connection and try again.'}
            />
            <Button size="sm" variant="secondary" onClick={() => void orderQuery.refetch()}>
              Try again
            </Button>
          </div>
        )}
      </div>
    );
  }

  const meta = ORDER_STATUS_META[order.status];
  const timelineByStatus = new Map(order.timeline.map((ev) => [ev.status, ev]));
  const totalItems = order.items.reduce((sum, line) => sum + line.quantity, 0);
  const platformAndTaxPaise = sumMoneyPaise([order.platform_fee, order.tax]);
  const isCancelled = order.status === 'CANCELLED';
  const currentStepIdx = ORDER_FLOW_STEPS.indexOf(order.status);
  const useSeconds = eventsShareMinute(order.timeline.map((ev) => ev.occurred_at));
  const formatTimelineTime = (iso: string | null | undefined) =>
    useSeconds ? formatIndianDateTimeWithSeconds(iso) : formatIndianDateTime(iso);
  const visibleSteps = isCancelled
    ? ORDER_FLOW_STEPS.filter((step) => timelineByStatus.has(step))
    : ORDER_FLOW_STEPS;

  return (
    <div className="mx-auto w-full max-w-[820px] px-4 py-4 sm:px-6 sm:py-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Link
          to="/orders"
          className="inline-flex items-center gap-1.5 text-[13.5px] font-medium text-ink-secondary hover:text-ink"
        >
          <ArrowLeft className="h-4 w-4" aria-hidden="true" />
          Back to My orders
        </Link>
        <div className="flex flex-wrap items-center gap-2">
          {!order.is_terminal && (
            <span
              className="inline-flex items-center gap-1.5 rounded-full bg-surface-subtle px-2.5 py-1 text-[12px] font-medium text-ink-secondary ring-1 ring-border"
              aria-live="polite"
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${polling.isPausedHidden ? 'bg-ink-muted' : 'bg-success'}`}
                aria-hidden="true"
              />
              {polling.isPausedHidden
                ? 'Auto-refresh paused'
                : polling.isRefreshing
                  ? 'Refreshing…'
                  : polling.lastCheckedAt
                    ? `Auto-refresh · ${formatIndianTimeOnly(polling.lastCheckedAt.toISOString())}`
                    : 'Auto-refresh every 5s'}
            </span>
          )}
          <Button
            size="sm"
            variant="secondary"
            loading={orderQuery.isFetching || polling.isRefreshing}
            leftIcon={<RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />}
            onClick={() => void polling.manualRefresh()}
          >
            Refresh
          </Button>
        </div>
      </div>

      {/* Status Summary Banner */}
      <section
        data-order-status={order.status}
        className="mt-3 rounded-[20px] border border-border bg-surface p-4 shadow-[var(--shadow-soft)] sm:p-5"
      >
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0 flex-1">
            <span
              data-testid="order-status-badge"
              className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[12px] font-semibold ring-1 ${meta.badgeClass}`}
            >
              <span className={`h-1.5 w-1.5 rounded-full ${meta.dotClass}`} aria-hidden="true" />
              {meta.label}
            </span>
            <h1 className="mt-2.5 text-[22px] font-bold tracking-tight text-ink sm:text-[25px]">
              {order.restaurant.name}
            </h1>
            <p className="mt-0.5 text-[13.5px] text-ink-secondary">
              {order.restaurant.cuisine} · {order.restaurant.city} ·{' '}
              <span className="font-mono text-[12.5px] text-ink-muted" title={order.order_id}>
                Ref {formatShortOrderRef(order.order_id)}
              </span>
            </p>
            <p className="mt-2 text-[13.5px] leading-relaxed text-ink-secondary">
              {meta.description}
            </p>
          </div>
          <div className="text-left sm:text-right">
            <p className="text-[11.5px] font-semibold uppercase tracking-[0.07em] text-ink-muted">
              Order total
            </p>
            <p className="text-[26px] font-bold tracking-tight text-ink tabular-nums">
              {formatInr(order.total)}
            </p>
            <p className="text-[12.5px] text-ink-muted tabular-nums">
              {formatOrderItemCount(totalItems)}
            </p>
          </div>
        </div>

        {!order.is_terminal && order.estimate.estimated_eta_minutes !== null && (
          <div className="mt-4 flex flex-wrap items-center justify-between gap-2 rounded-[14px] border border-brand-200/80 bg-brand-50/70 px-4 py-3 text-[13px] text-brand-900">
            <div className="flex items-center gap-2 font-semibold tabular-nums">
              <Clock className="h-4 w-4 shrink-0 text-brand-600" aria-hidden="true" />
              <span>
                {order.estimate.eta_remaining_minutes > 0
                  ? `Estimated ~${order.estimate.eta_remaining_minutes} min remaining`
                  : 'Simulated delivery expected momentarily'}
              </span>
            </div>
            {order.estimate.estimated_delivery_at && (
              <span className="text-[12.5px] text-brand-800">
                Checkout estimate around{' '}
                {formatIndianTimeOnly(order.estimate.estimated_delivery_at)}
                {order.estimate.uses_city_fallback ? ' (estimated from city centre)' : ''}
              </span>
            )}
          </div>
        )}

        {polling.pollError && (
          <div
            role="status"
            className="mt-3 rounded-[12px] border border-amber-200 bg-warning-soft px-3.5 py-2.5 text-[12.5px] text-amber-950"
          >
            {polling.pollError}
          </div>
        )}

        <div className="mt-4 flex flex-wrap items-center gap-2">
          {order.can_cancel && (
            <Button size="sm" variant="danger" onClick={() => setCancelOpen(true)}>
              Cancel order
            </Button>
          )}
          <Link to="/">
            <Button size="sm" variant="secondary">
              Back to Genie
            </Button>
          </Link>
        </div>
      </section>

      <div className="mt-4 grid gap-4 lg:grid-cols-[1.05fr_1fr]">
        {/* Vertical Status Timeline (reached timestamps ONLY — never fabricated!) */}
        <section
          aria-labelledby="order-timeline-heading"
          className="rounded-[20px] border border-border bg-surface p-4 shadow-[var(--shadow-soft)] sm:p-5"
        >
          <h2 id="order-timeline-heading" className="scroll-mt-20 text-[15.5px] font-bold text-ink">
            Order progress
          </h2>
          <p className="mt-0.5 text-[12.5px] text-ink-muted">
            {isCancelled
              ? 'This order was cancelled. No real payment was charged.'
              : order.status === 'DELIVERED'
                ? 'Your simulated order has been delivered.'
                : 'Updates automatically while this order is active.'}
          </p>

          <ol className="mt-5 space-y-4">
            {visibleSteps.map((step, idx) => {
              const ev = timelineByStatus.get(step);
              const reached = Boolean(ev);
              const isCurrent = !isCancelled && order.status === step;
              const Icon = stepIcon(step);
              const stepMeta = ORDER_STATUS_META[step];
              const isLast = idx === visibleSteps.length - 1 && !isCancelled;

              return (
                <li key={step} className="relative flex items-start gap-3">
                  {!isLast && (
                    <span
                      aria-hidden="true"
                      className={`absolute top-8 left-[15px] h-[calc(100%-0.5rem)] w-0.5 ${
                        isCancelled || (reached && idx < currentStepIdx)
                          ? 'bg-brand-500'
                          : 'bg-border'
                      }`}
                    />
                  )}
                  <span
                    className={`relative z-10 flex h-8 w-8 shrink-0 items-center justify-center rounded-full ring-2 ${
                      isCurrent
                        ? 'bg-brand-700 text-white ring-brand-200'
                        : reached
                          ? 'bg-success-soft text-success ring-emerald-200'
                          : 'bg-surface-subtle text-ink-muted ring-border'
                    }`}
                  >
                    <Icon className="h-4 w-4" aria-hidden="true" />
                  </span>
                  <div className="min-w-0 flex-1 pt-0.5">
                    <p
                      className={`text-[14px] font-semibold ${
                        reached ? 'text-ink' : 'text-ink-muted'
                      }`}
                    >
                      {stepMeta.label}
                    </p>
                    <p className="mt-0.5 text-[12px] text-ink-secondary tabular-nums">
                      {reached && ev ? formatTimelineTime(ev.occurred_at) : 'Pending'}
                    </p>
                  </div>
                </li>
              );
            })}

            {isCancelled &&
              (() => {
                const cancelEv = timelineByStatus.get('CANCELLED');
                return (
                  <li key="CANCELLED" className="relative flex items-start gap-3">
                    <span className="relative z-10 flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-danger text-white ring-2 ring-red-200">
                      <XCircle className="h-4 w-4" aria-hidden="true" />
                    </span>
                    <div className="min-w-0 flex-1 pt-0.5">
                      <p className="text-[14px] font-semibold text-danger">Cancelled</p>
                      <p className="mt-0.5 text-[12px] text-ink-secondary tabular-nums">
                        {formatTimelineTime(cancelEv?.occurred_at ?? order.cancelled_at)}
                      </p>
                      {cancelEv?.reason && (
                        <p className="mt-1 rounded-[10px] bg-danger-soft/70 px-2.5 py-1.5 text-[12px] text-red-950 break-words">
                          Reason: {cancelEv.reason}
                        </p>
                      )}
                      <p className="mt-1 text-[12px] text-ink-muted">
                        No real payment was charged or refunded.
                      </p>
                    </div>
                  </li>
                );
              })()}
          </ol>
        </section>

        {/* Immutable Order Snapshot */}
        <section
          aria-labelledby="order-receipt-heading"
          className="space-y-3.5 rounded-[20px] border border-border bg-surface p-4 shadow-[var(--shadow-soft)] sm:p-5"
        >
          <div>
            <h2
              id="order-receipt-heading"
              className="scroll-mt-20 text-[15.5px] font-bold text-ink"
            >
              Order summary
            </h2>
            <p className="mt-0.5 text-[12.5px] text-ink-muted">
              Placed {formatIndianDateTime(order.placed_at)}
            </p>
          </div>

          <ul className="divide-y divide-border/70 border-y border-border/70 py-1 text-[13.5px]">
            {order.items.map((item) => (
              <li
                key={`${item.dish_id}-${item.dish_name}`}
                className="flex items-start justify-between gap-3 py-2"
              >
                <div className="min-w-0">
                  <p className="font-semibold text-ink break-words">{item.dish_name}</p>
                  <p className="text-[12px] text-ink-muted tabular-nums">
                    {item.quantity} × {formatInr(item.unit_price)}
                  </p>
                </div>
                <span className="shrink-0 font-semibold text-ink tabular-nums">
                  {formatInr(item.line_total)}
                </span>
              </li>
            ))}
          </ul>

          <div className="space-y-1.5 text-[13px] tabular-nums">
            <div className="flex items-center justify-between text-ink-secondary">
              <span>Subtotal</span>
              <span>{formatInr(order.subtotal)}</span>
            </div>
            <div className="flex items-center justify-between text-ink-secondary">
              <span>Delivery fee</span>
              <span>{formatInr(order.delivery_fee)}</span>
            </div>
            <div className="flex items-center justify-between text-ink-secondary">
              <span>Platform &amp; taxes</span>
              <span>{formatPaise(platformAndTaxPaise)}</span>
            </div>
            <div className="flex items-center justify-between border-t border-border pt-2 text-[15px] font-bold text-ink">
              <span>Total payable (simulated)</span>
              <span>{formatInr(order.total)}</span>
            </div>
          </div>

          <div className="space-y-2.5 border-t border-border/70 pt-3 text-[12.5px]">
            <p className="flex items-start gap-2 text-ink-secondary">
              <MapPin className="mt-0.5 h-4 w-4 shrink-0 text-brand-500" aria-hidden="true" />
              <span className="break-words">
                <span className="font-semibold text-ink">{order.delivery_address}</span>
                {order.delivery_uses_fallback ? ' (estimated from city centre)' : ''}
              </span>
            </p>
            {order.extra_approval_confirmed && (
              <p className="flex items-center gap-1.5 rounded-[10px] bg-brand-50 px-2.5 py-1.5 text-[12px] font-medium text-brand-800">
                <ShieldCheck className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                Confirmed with two-step high-value approval.
              </p>
            )}
            {order.preferences_snapshot && (
              <p className="text-ink-secondary break-words">
                <span className="font-semibold text-ink">Preferences at checkout:</span>{' '}
                {order.preferences_snapshot}
              </p>
            )}
            {order.special_instructions && (
              <p className="text-ink-secondary break-words">
                <span className="font-semibold text-ink">Special instructions:</span>{' '}
                {order.special_instructions}
              </p>
            )}
            {order.estimate.estimated_eta_minutes !== null && (
              <p className="text-ink-muted">
                Checkout delivery estimate: ~{order.estimate.estimated_eta_minutes} min
                {!order.is_terminal && useSeconds
                  ? ' (order stages progress faster in simulation)'
                  : ''}
              </p>
            )}
          </div>
        </section>
      </div>

      <p className="mt-4 rounded-[12px] border border-dashed border-border-strong bg-surface-subtle/60 px-3.5 py-2 text-[12px] leading-relaxed text-ink-secondary">
        This is a simulated order. No real payment or delivery will occur. Prices and items above
        reflect the immutable snapshot captured when you placed the order.
      </p>

      <CancelOrderDialog
        open={cancelOpen}
        order={{
          orderId: order.order_id,
          restaurantName: order.restaurant.name,
          status: order.status,
          itemCount: totalItems,
          itemsPreview: order.items.map((i) => ({
            dish_name: i.dish_name,
            quantity: i.quantity,
          })),
          total: order.total,
        }}
        token={token}
        isMobile={isMobile}
        onClose={() => setCancelOpen(false)}
        onStatusChanged={() => {
          void polling.manualRefresh();
        }}
        onCancelled={() => {
          setCancelOpen(false);
          notify('Simulated order cancelled. No payment was charged.', 'info');
          void polling.manualRefresh();
        }}
      />
    </div>
  );
}
