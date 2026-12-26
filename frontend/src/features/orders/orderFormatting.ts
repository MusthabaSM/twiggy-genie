import type { OrderStatus } from '../../types/api';

export const ORDER_FLOW_STEPS: readonly OrderStatus[] = [
  'PLACED',
  'ACCEPTED',
  'PREPARING',
  'OUT_FOR_DELIVERY',
  'DELIVERED',
] as const;

export interface OrderStatusMeta {
  label: string;
  shortLabel: string;
  description: string;
  badgeClass: string;
  dotClass: string;
}

export const ORDER_STATUS_META: Record<OrderStatus, OrderStatusMeta> = {
  PLACED: {
    label: 'Order placed',
    shortLabel: 'Placed',
    description: 'Received and awaiting confirmation from the kitchen.',
    badgeClass: 'bg-brand-50 text-brand-800 ring-brand-200',
    dotClass: 'bg-brand-500',
  },
  ACCEPTED: {
    label: 'Restaurant accepted',
    shortLabel: 'Accepted',
    description: 'The kitchen accepted your simulated order. You can still cancel for now.',
    badgeClass: 'bg-amber-50 text-amber-900 ring-amber-200',
    dotClass: 'bg-warning',
  },
  PREPARING: {
    label: 'Preparing your food',
    shortLabel: 'Preparing',
    description: 'Preparation is underway, so cancellation is no longer available.',
    badgeClass: 'bg-orange-50 text-orange-900 ring-orange-200',
    dotClass: 'bg-brand-600',
  },
  OUT_FOR_DELIVERY: {
    label: 'Out for delivery',
    shortLabel: 'On the way',
    description: 'On its simulated route to your delivery location.',
    badgeClass: 'bg-sky-50 text-sky-900 ring-sky-200',
    dotClass: 'bg-sky-600',
  },
  DELIVERED: {
    label: 'Delivered',
    shortLabel: 'Delivered',
    description: 'Simulated delivery completed.',
    badgeClass: 'bg-success-soft text-success ring-emerald-200',
    dotClass: 'bg-success',
  },
  CANCELLED: {
    label: 'Cancelled',
    shortLabel: 'Cancelled',
    description: 'Simulated order cancelled. No real payment was charged.',
    badgeClass: 'bg-danger-soft text-danger ring-red-200',
    dotClass: 'bg-danger',
  },
};

export function formatShortOrderRef(orderId: string): string {
  if (orderId.length <= 14) return orderId;
  return `${orderId.slice(0, 8)}…${orderId.slice(-4)}`;
}

export function formatOrderItemCount(count: number): string {
  return `${count} ${count === 1 ? 'item' : 'items'}`;
}

export function formatIndianDateTime(iso: string | null | undefined): string {
  if (!iso) return '—';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '—';
  return new Intl.DateTimeFormat('en-IN', {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    hour12: true,
    timeZone: 'Asia/Kolkata',
  }).format(date);
}

export function formatIndianTimeOnly(iso: string | null | undefined): string {
  if (!iso) return '—';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '—';
  return new Intl.DateTimeFormat('en-IN', {
    hour: 'numeric',
    minute: '2-digit',
    hour12: true,
    timeZone: 'Asia/Kolkata',
  }).format(date);
}

export function formatIndianDateTimeWithSeconds(iso: string | null | undefined): string {
  if (!iso) return '—';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '—';
  return new Intl.DateTimeFormat('en-IN', {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    second: '2-digit',
    hour12: true,
    timeZone: 'Asia/Kolkata',
  }).format(date);
}

export function eventsShareMinute(timestamps: Array<string | null | undefined>): boolean {
  const seen = new Set<string>();
  for (const iso of timestamps) {
    if (!iso) continue;
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) continue;
    const bucket = Math.floor(date.getTime() / 60_000).toString();
    if (seen.has(bucket)) return true;
    seen.add(bucket);
  }
  return false;
}

export function formatDishSummary(
  itemsPreview: Array<{ dish_name: string; quantity: number }> | undefined,
  itemCount: number,
  maxLines = 2,
): string {
  if (!itemsPreview || itemsPreview.length === 0) {
    return formatOrderItemCount(itemCount);
  }
  const shown = itemsPreview
    .slice(0, maxLines)
    .map((line) => `${line.dish_name} × ${line.quantity}`);
  const remaining = itemsPreview.length - shown.length;
  return remaining > 0 ? `${shown.join(', ')} +${remaining} more` : shown.join(', ');
}

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function isValidOrderUuid(value: string | undefined): value is string {
  return Boolean(value && UUID_RE.test(value.trim()));
}
