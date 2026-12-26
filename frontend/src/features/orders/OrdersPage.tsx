import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowRight, Clock, ReceiptText, RefreshCw, Store } from 'lucide-react';
import { useToast } from '../../components/feedback/ToastProvider';
import { Button } from '../../components/ui/Button';
import { EmptyState, ErrorBanner, Skeleton } from '../../components/ui/Display';
import { listOrdersApi } from '../../lib/api/orders';
import { formatInr } from '../../lib/formatting';
import type { OrderListResponse, OrderSummary } from '../../types/api';
import { useAuth } from '../auth/AuthContext';
import { CancelOrderDialog, type CancelTargetOrder } from './CancelOrderDialog';
import {
  formatDishSummary,
  formatIndianDateTime,
  formatIndianTimeOnly,
  formatOrderItemCount,
  formatShortOrderRef,
  ORDER_STATUS_META,
} from './orderFormatting';
import { useOrderPolling } from './useOrderPolling';

export function OrdersPage() {
  const { token, profile, status: authStatus } = useAuth();
  const { notify } = useToast();
  const queryClient = useQueryClient();
  const [cancelTarget, setCancelTarget] = useState<CancelTargetOrder | null>(null);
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

  const queryKey = useMemo(() => ['orders', profile?.user_id ?? 'anon'], [profile?.user_id]);

  const ordersQuery = useQuery<OrderListResponse>({
    queryKey,
    queryFn: ({ signal }) => listOrdersApi(token!, signal),
    enabled: Boolean(authStatus === 'authenticated' && token && profile?.user_id),
    staleTime: 0,
  });

  const orders = useMemo(() => ordersQuery.data?.orders ?? [], [ordersQuery.data?.orders]);
  const activeOrders = useMemo(() => orders.filter((o) => !o.is_terminal), [orders]);
  const previousOrders = useMemo(() => orders.filter((o) => o.is_terminal), [orders]);
  const hasActiveOrders = activeOrders.length > 0;

  const pollFetcher = useCallback(
    async (signal: AbortSignal) => {
      if (!token) return;
      const mySeq = ++fetchSeqRef.current;
      const data = await listOrdersApi(token, signal);
      if (signal.aborted || mySeq < appliedSeqRef.current) return;
      appliedSeqRef.current = mySeq;
      queryClient.setQueryData(queryKey, data);
    },
    [queryClient, queryKey, token],
  );

  const polling = useOrderPolling({
    enabled: Boolean(
      authStatus === 'authenticated' && token && profile?.user_id && !ordersQuery.isError,
    ),
    isTerminal: !hasActiveOrders,
    resetKey: profile?.user_id ?? 'anon',
    fetcher: pollFetcher,
    baseIntervalMs: 5_000,
  });

  const renderCard = (order: OrderSummary) => {
    const meta = ORDER_STATUS_META[order.status];
    return (
      <article
        key={order.order_id}
        data-order-id={order.order_id}
        className="rounded-[18px] border border-border bg-surface p-4 shadow-[var(--shadow-soft)] transition-colors hover:border-border-strong sm:p-5"
      >
        <div className="flex flex-wrap items-start justify-between gap-2.5">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <Store className="h-4 w-4 shrink-0 text-brand-500" aria-hidden="true" />
              <h3 className="truncate text-[15.5px] font-bold text-ink">{order.restaurant.name}</h3>
            </div>
            <p className="mt-0.5 text-[12.5px] text-ink-secondary">
              {order.restaurant.cuisine} · {order.restaurant.city}
            </p>
          </div>
          <span
            className={`inline-flex shrink-0 items-center gap-1.5 rounded-full px-2.5 py-1 text-[12px] font-semibold whitespace-nowrap ring-1 ${meta.badgeClass}`}
          >
            <span className={`h-1.5 w-1.5 rounded-full ${meta.dotClass}`} aria-hidden="true" />
            {meta.label}
          </span>
        </div>

        <div className="mt-3 space-y-1.5 border-y border-border/70 py-2.5 text-[13px] text-ink-secondary tabular-nums">
          <p className="font-medium text-ink break-words">
            {formatDishSummary(order.items_preview, order.item_count)}
          </p>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
            <span className="font-mono text-[12px] text-ink-muted" title={order.order_id}>
              Ref {formatShortOrderRef(order.order_id)}
            </span>
            <span>{formatOrderItemCount(order.item_count)}</span>
            {!order.is_terminal &&
              typeof order.eta_remaining_minutes === 'number' &&
              order.eta_remaining_minutes > 0 && (
                <span className="font-medium text-brand-700">
                  ~{order.eta_remaining_minutes} min est.
                </span>
              )}
            <span className="inline-flex items-center gap-1">
              <Clock className="h-3.5 w-3.5 text-ink-muted" aria-hidden="true" />
              {formatIndianDateTime(order.placed_at)}
            </span>
            <span className="ml-auto text-[15px] font-bold text-ink">{formatInr(order.total)}</span>
          </div>
        </div>

        <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <Link to={`/orders/${order.order_id}`}>
              <Button
                size="sm"
                variant={order.is_terminal ? 'secondary' : 'primary'}
                rightIcon={<ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />}
              >
                {order.is_terminal ? 'View details' : 'Track order'}
              </Button>
            </Link>
            {order.can_cancel && (
              <Button
                size="sm"
                variant="ghost"
                className="text-danger hover:bg-danger-soft hover:text-danger"
                onClick={() =>
                  setCancelTarget({
                    orderId: order.order_id,
                    restaurantName: order.restaurant.name,
                    status: order.status,
                    itemCount: order.item_count,
                    itemsPreview: order.items_preview,
                    total: order.total,
                  })
                }
              >
                Cancel order
              </Button>
            )}
          </div>
          {order.status === 'CANCELLED' && order.cancelled_at && (
            <p className="text-[12px] text-ink-muted">
              Cancelled {formatIndianDateTime(order.cancelled_at)}
            </p>
          )}
        </div>
      </article>
    );
  };

  return (
    <div className="mx-auto w-full max-w-[820px] px-4 py-6 sm:px-6 sm:py-8">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-[24px] font-bold tracking-tight text-ink sm:text-[26px]">
            My orders
          </h1>
          <p className="mt-1 text-[13.5px] text-ink-secondary">
            Track active orders and review past orders and receipts.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {hasActiveOrders && (
            <span
              className="inline-flex items-center gap-1.5 rounded-full bg-surface-subtle px-2.5 py-1 text-[12px] font-medium text-ink-secondary ring-1 ring-border"
              aria-live="polite"
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${polling.isPausedHidden ? 'bg-ink-muted' : 'bg-success'}`}
                aria-hidden="true"
              />
              {polling.isPausedHidden
                ? 'Refresh paused'
                : polling.isRefreshing
                  ? 'Refreshing status…'
                  : polling.lastCheckedAt
                    ? `Auto-refreshing · ${formatIndianTimeOnly(polling.lastCheckedAt.toISOString())}`
                    : 'Auto-refreshing every 5s'}
            </span>
          )}
          <Button
            size="sm"
            variant="secondary"
            loading={ordersQuery.isFetching || polling.isRefreshing}
            leftIcon={<RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />}
            onClick={() => {
              if (ordersQuery.isError) {
                void ordersQuery.refetch();
              } else {
                void polling.manualRefresh();
              }
            }}
          >
            Refresh
          </Button>
        </div>
      </header>

      {polling.pollError && !ordersQuery.isError && (
        <div
          role="status"
          className="mt-4 rounded-[12px] border border-amber-200 bg-warning-soft px-3.5 py-2.5 text-[12.5px] text-amber-950"
        >
          {polling.pollError}
        </div>
      )}

      <div className="mt-6 space-y-7">
        {ordersQuery.isLoading ? (
          <div className="space-y-3" aria-label="Loading orders">
            {[0, 1, 2].map((i) => (
              <div key={i} className="rounded-[18px] border border-border bg-surface p-5">
                <Skeleton className="h-5 w-48" />
                <Skeleton className="mt-2 h-4 w-32" />
                <Skeleton className="mt-4 h-9 w-full" />
              </div>
            ))}
          </div>
        ) : ordersQuery.isError ? (
          <div className="space-y-3">
            <ErrorBanner
              title="Could not load your orders"
              message={
                ordersQuery.error instanceof Error
                  ? ordersQuery.error.message
                  : 'Please check your connection and try again.'
              }
            />
            <Button size="sm" variant="secondary" onClick={() => void ordersQuery.refetch()}>
              Try again
            </Button>
          </div>
        ) : orders.length === 0 ? (
          <div className="rounded-[22px] border border-border bg-surface p-8 shadow-[var(--shadow-soft)]">
            <EmptyState
              illustration={
                <div className="flex h-14 w-14 items-center justify-center rounded-[16px] bg-brand-50 text-brand-600">
                  <ReceiptText className="h-7 w-7" aria-hidden="true" />
                </div>
              }
              title="No orders yet"
              description="Ask Genie for meal ideas, review your cart, and confirm an order to track every stage here."
              action={
                <Link to="/">
                  <Button variant="primary">Ask Genie for meal ideas</Button>
                </Link>
              }
            />
          </div>
        ) : (
          <>
            {activeOrders.length > 0 && (
              <section aria-labelledby="active-orders-heading" className="space-y-3">
                <div className="flex items-center justify-between">
                  <h2
                    id="active-orders-heading"
                    className="text-[13px] font-semibold uppercase tracking-[0.07em] text-ink-muted"
                  >
                    Active orders ({activeOrders.length})
                  </h2>
                </div>
                <div className="space-y-3">{activeOrders.map(renderCard)}</div>
              </section>
            )}

            {previousOrders.length > 0 && (
              <section aria-labelledby="previous-orders-heading" className="space-y-3">
                <h2
                  id="previous-orders-heading"
                  className="text-[13px] font-semibold uppercase tracking-[0.07em] text-ink-muted"
                >
                  Previous orders ({previousOrders.length})
                </h2>
                <div className="space-y-3">{previousOrders.map(renderCard)}</div>
              </section>
            )}

            <p className="rounded-[12px] border border-dashed border-border-strong bg-surface-subtle/60 px-3.5 py-2.5 text-[12px] leading-relaxed text-ink-secondary">
              Simulated order history. No real payment or physical delivery occurs. Active orders
              update automatically until delivered or cancelled.
            </p>
          </>
        )}
      </div>

      <CancelOrderDialog
        open={Boolean(cancelTarget)}
        order={cancelTarget}
        token={token}
        isMobile={isMobile}
        onClose={() => setCancelTarget(null)}
        onStatusChanged={() => {
          void polling.manualRefresh();
        }}
        onCancelled={() => {
          setCancelTarget(null);
          notify('Simulated order cancelled. No payment was charged.', 'info');
          void polling.manualRefresh();
        }}
      />
    </div>
  );
}
