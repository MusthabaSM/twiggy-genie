import { apiRequest } from './client';
import type { CartMutationResult, CartSnapshot } from '../../types/api';

export function getCartApi(token: string, signal?: AbortSignal): Promise<CartSnapshot> {
  return apiRequest<CartSnapshot>('/api/cart', {
    method: 'GET',
    token,
    signal,
  });
}

export function setCartItemQuantityApi(
  token: string,
  dishId: string,
  quantity: number,
  options?: { signal?: AbortSignal; clientRequestId?: string },
): Promise<CartMutationResult> {
  return apiRequest<CartMutationResult>(`/api/cart/items/${encodeURIComponent(dishId)}`, {
    method: 'PATCH',
    token,
    body: { quantity },
    signal: options?.signal,
    clientRequestId: options?.clientRequestId,
  });
}

export function removeCartItemApi(
  token: string,
  dishId: string,
  options?: { signal?: AbortSignal; clientRequestId?: string },
): Promise<CartMutationResult> {
  return apiRequest<CartMutationResult>(`/api/cart/items/${encodeURIComponent(dishId)}`, {
    method: 'DELETE',
    token,
    signal: options?.signal,
    clientRequestId: options?.clientRequestId,
  });
}

export function clearCartApi(
  token: string,
  options?: { signal?: AbortSignal; clientRequestId?: string },
): Promise<CartMutationResult> {
  return apiRequest<CartMutationResult>('/api/cart/items', {
    method: 'POST',
    token,
    body: { mode: 'clear' },
    signal: options?.signal,
    clientRequestId: options?.clientRequestId,
  });
}
