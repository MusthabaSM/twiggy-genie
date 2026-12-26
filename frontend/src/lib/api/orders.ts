import { apiRequest } from './client';
import type { CancelOrderResult, OrderListResponse, TrackOrderResult } from '../../types/api';

/** List authenticated user's orders (latest first); lazily advances active simulated statuses. */
export function listOrdersApi(token: string, signal?: AbortSignal): Promise<OrderListResponse> {
  return apiRequest<OrderListResponse>('/api/orders', {
    method: 'GET',
    token,
    signal,
  });
}

/** Retrieve immutable snapshot, timeline, and authoritative estimate for an owned order. */
export function getOrderApi(
  token: string,
  orderId: string,
  signal?: AbortSignal,
): Promise<TrackOrderResult> {
  return apiRequest<TrackOrderResult>(`/api/orders/${encodeURIComponent(orderId)}`, {
    method: 'GET',
    token,
    signal,
  });
}

/** Cancel an eligible (PLACED or ACCEPTED) owned order with an optional reason (<= 250 chars). */
export function cancelOrderApi(
  token: string,
  orderId: string,
  reason: string | null,
  signal?: AbortSignal,
): Promise<CancelOrderResult> {
  const trimmed = reason?.trim() ? reason.trim() : null;
  return apiRequest<CancelOrderResult>(`/api/orders/${encodeURIComponent(orderId)}/cancel`, {
    method: 'POST',
    token,
    body: trimmed ? { reason: trimmed } : {},
    signal,
  });
}
