import { useEffect, useRef, useState } from 'react';
import { AlertTriangle } from 'lucide-react';
import { Button } from '../../components/ui/Button';
import { Drawer } from '../../components/ui/Drawer';
import { ApiError } from '../../lib/api/client';
import { cancelOrderApi } from '../../lib/api/orders';
import { formatInr } from '../../lib/formatting';
import type { CancelOrderResult, OrderItemPreview, OrderStatus } from '../../types/api';
import { formatOrderItemCount, formatShortOrderRef, ORDER_STATUS_META } from './orderFormatting';

export interface CancelTargetOrder {
  orderId: string;
  restaurantName: string;
  status: OrderStatus;
  itemCount: number;
  itemsPreview?: OrderItemPreview[];
  total: string;
}

interface CancelOrderDialogProps {
  open: boolean;
  order: CancelTargetOrder | null;
  token: string | null;
  isMobile: boolean;
  onClose: () => void;
  onCancelled: (result: CancelOrderResult) => void;
  onStatusChanged: () => void;
}

const MAX_REASON_LENGTH = 250;

export function CancelOrderDialog({
  open,
  order,
  token,
  isMobile,
  onClose,
  onCancelled,
  onStatusChanged,
}: CancelOrderDialogProps) {
  const [reason, setReason] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [uncertainCancel, setUncertainCancel] = useState(false);
  const submittingRef = useRef(false);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    if (open) {
      setReason('');
      setErrorText(null);
      setUncertainCancel(false);
      setSubmitting(false);
      submittingRef.current = false;
    } else {
      abortRef.current?.abort();
      abortRef.current = null;
    }
  }, [open, order?.orderId]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  if (!order) return null;

  const meta = ORDER_STATUS_META[order.status];

  const handleConfirm = async () => {
    if (!token || submittingRef.current || uncertainCancel) return;
    submittingRef.current = true;
    setSubmitting(true);
    setErrorText(null);
    const controller = new AbortController();
    abortRef.current = controller;

    try {
      const result = await cancelOrderApi(token, order.orderId, reason, controller.signal);
      if (controller.signal.aborted) return;
      onCancelled(result);
    } catch (err) {
      if (controller.signal.aborted) return;
      const apiErr = err instanceof ApiError ? err : null;
      if (apiErr?.code === 'REQUEST_CANCELLED') return;

      if (apiErr?.code === 'CANCELLATION_NOT_ELIGIBLE') {
        setErrorText(
          'This order has moved into preparation or beyond and can no longer be cancelled. We refreshed your latest order status.',
        );
        onStatusChanged();
      } else if (apiErr?.code === 'ALREADY_CANCELLED') {
        setErrorText('This order was already cancelled. We refreshed your latest order status.');
        onStatusChanged();
      } else if (apiErr?.code === 'ORDER_NOT_FOUND' || apiErr?.code === 'INVALID_ORDER_ID') {
        setErrorText('This order could not be found in your account.');
        onStatusChanged();
      } else if (apiErr?.isAuthExpired) {
        setErrorText('Your session has expired. Please sign in again.');
      } else if (!apiErr || apiErr.status === 0 || apiErr.status >= 500) {
        // Network interruption during POST: never blindly retry cancellation.
        setUncertainCancel(true);
        setErrorText(
          "We couldn't confirm whether the cancellation finished. Refresh the order status before trying again.",
        );
        onStatusChanged();
      } else {
        setErrorText(apiErr.message);
      }
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
        submittingRef.current = false;
        setSubmitting(false);
      }
    }
  };

  return (
    <Drawer
      open={open}
      onClose={() => {
        if (!submitting) onClose();
      }}
      title="Cancel simulated order"
      side={isMobile ? 'bottom' : 'right'}
      className={isMobile ? '' : 'w-[min(430px,94vw)]'}
      bodyClassName="flex flex-1 min-h-0 flex-col overflow-hidden"
    >
      <div className="flex flex-1 min-h-0 flex-col">
        <div className="flex-1 min-h-0 overflow-y-auto space-y-4 px-4 pt-4 pb-6 sm:px-5">
          <div className="flex items-start gap-2.5 rounded-[14px] border border-red-200 bg-danger-soft/75 p-3.5 text-red-950">
            <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-danger" aria-hidden="true" />
            <div className="space-y-0.5 text-[13px] leading-snug">
              <p className="font-semibold">Confirm cancellation</p>
              <p>
                Once cancelled, this simulated order cannot be restored. No real payment was charged
                or refunded.
              </p>
            </div>
          </div>

          <div className="space-y-2 rounded-[14px] border border-border bg-surface p-4 text-[13px]">
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <p className="font-bold text-ink break-words">{order.restaurantName}</p>
                <p className="mt-0.5 font-mono text-[12px] text-ink-muted">
                  Ref {formatShortOrderRef(order.orderId)}
                </p>
              </div>
              <span
                className={`inline-flex shrink-0 items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11.5px] font-semibold ring-1 ${meta.badgeClass}`}
              >
                <span className={`h-1.5 w-1.5 rounded-full ${meta.dotClass}`} aria-hidden="true" />
                {meta.shortLabel}
              </span>
            </div>
            {order.itemsPreview && order.itemsPreview.length > 0 && (
              <ul className="space-y-1 border-t border-border/70 pt-2 text-[12.5px] text-ink">
                {order.itemsPreview.map((item, idx) => (
                  <li
                    key={`${item.dish_name}-${idx}`}
                    className="flex items-start justify-between gap-2"
                  >
                    <span className="min-w-0 break-words font-medium">{item.dish_name}</span>
                    <span className="shrink-0 text-ink-secondary tabular-nums">
                      × {item.quantity}
                    </span>
                  </li>
                ))}
              </ul>
            )}
            <div className="flex items-center justify-between border-t border-border/70 pt-2 text-ink-secondary tabular-nums">
              <span>{formatOrderItemCount(order.itemCount)}</span>
              <span className="font-bold text-ink">{formatInr(order.total)}</span>
            </div>
          </div>

          <div className="space-y-1.5">
            <label
              htmlFor="cancel-order-reason"
              className="block text-[13px] font-semibold text-ink"
            >
              Reason <span className="font-normal text-ink-muted">(optional)</span>
            </label>
            <textarea
              id="cancel-order-reason"
              value={reason}
              onChange={(e) => setReason(e.target.value.slice(0, MAX_REASON_LENGTH))}
              maxLength={MAX_REASON_LENGTH}
              rows={3}
              disabled={submitting || uncertainCancel}
              placeholder="Changed plans, ordered the wrong dish…"
              className="w-full resize-none rounded-[12px] border border-border-strong bg-surface px-3 py-2.5 text-[14px] text-ink placeholder:text-ink-muted focus:border-brand-600 focus:outline-none focus:ring-2 focus:ring-brand-500/20 disabled:opacity-60"
            />
            <p className="text-right text-[11.5px] text-ink-muted tabular-nums">
              {reason.length}/{MAX_REASON_LENGTH}
            </p>
          </div>

          {errorText && (
            <div
              role="alert"
              className="rounded-[12px] border border-amber-200 bg-warning-soft px-3.5 py-2.5 text-[12.5px] leading-snug text-amber-950"
            >
              {errorText}
            </div>
          )}
        </div>

        <div className="shrink-0 space-y-2 border-t border-border bg-surface px-4 pt-3 pb-[max(1rem,env(safe-area-inset-bottom))] sm:px-5">
          {!uncertainCancel ? (
            <Button
              key="confirm-cancel-order-btn"
              fullWidth
              type="button"
              variant="danger"
              loading={submitting}
              disabled={submitting}
              onClick={() => void handleConfirm()}
            >
              Confirm cancellation
            </Button>
          ) : (
            <Button
              key="refresh-after-uncertain-cancel-btn"
              fullWidth
              type="button"
              variant="secondary"
              onClick={onClose}
            >
              Back to updated order
            </Button>
          )}
          <Button
            key="keep-order-btn"
            fullWidth
            type="button"
            variant="secondary"
            disabled={submitting}
            onClick={onClose}
          >
            {uncertainCancel ? 'Close' : 'Keep order'}
          </Button>
        </div>
      </div>
    </Drawer>
  );
}
