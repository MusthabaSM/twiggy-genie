import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import {
  clearCartApi,
  getCartApi,
  removeCartItemApi,
  setCartItemQuantityApi,
} from '../../lib/api/cart';
import { ApiError, createClientRequestId } from '../../lib/api/client';
import type { ErrorMetaInput } from '../../lib/errors/errorPresentation';
import { formatInr } from '../../lib/formatting';
import type { CartSnapshot } from '../../types/api';
import { useAuth } from '../auth/AuthContext';

export interface CartMutationOutcome {
  ok: boolean;
  cart: CartSnapshot | null;
  changed: boolean;
  errorMeta: ErrorMetaInput | null;
}

export interface CartActivityNotice {
  id: string;
  message: string;
  version: number;
}

interface CartContextValue {
  cart: CartSnapshot | null;
  itemCount: number;
  loading: boolean;
  error: string | null;
  isMutating: boolean;
  pendingDishIds: ReadonlySet<string>;
  clearing: boolean;
  actionError: ErrorMetaInput | null;
  lastCartActivity: CartActivityNotice | null;
  clearActionError: () => void;
  dismissCartActivity: () => void;
  applyCartSnapshot: (snapshot: CartSnapshot, expectedUserId?: string) => void;
  refreshCart: () => Promise<CartSnapshot | null>;
  setItemQuantity: (dishId: string, quantity: number) => Promise<CartMutationOutcome>;
  removeItem: (dishId: string) => Promise<CartMutationOutcome>;
  clearCart: () => Promise<CartMutationOutcome>;
  cancelCartRequests: () => void;
}

const CartContext = createContext<CartContextValue | null>(null);

function isAmbiguousCartMutationError(err: unknown): boolean {
  if (!(err instanceof ApiError)) return true;
  return (
    err.status === 0 ||
    err.status >= 500 ||
    err.code === 'NETWORK_ERROR' ||
    err.code === 'REQUEST_OUTCOME_UNCERTAIN'
  );
}

function extractActionErrorMeta(
  err: unknown,
  toolName: string,
  currentCart: CartSnapshot | null,
  dishId?: string,
  attemptedQuantity?: number,
): ErrorMetaInput {
  if (err instanceof ApiError) {
    const ambiguous = isAmbiguousCartMutationError(err);
    const details: Record<string, unknown> = { ...(err.details ?? {}) };
    if (attemptedQuantity !== undefined) {
      details.attempted_quantity = attemptedQuantity;
    }
    if (dishId && currentCart) {
      const line = currentCart.items.find((i) => i.dish_id === dishId);
      if (line) {
        if (details.dish_name === undefined) details.dish_name = line.name;
        if (details.unit_price === undefined) details.unit_price = line.unit_price;
        if (details.preserved_quantity === undefined) details.preserved_quantity = line.quantity;
        if (details.preserved_total === undefined) details.preserved_total = currentCart.total;
      }
    }
    return {
      code: ambiguous ? 'CART_UPDATE_UNCERTAIN' : err.code,
      message: ambiguous
        ? "We couldn't confirm whether that cart update finished. Refreshed your latest cart so you can verify before trying again."
        : err.message,
      toolName,
      details,
      // Never blindly encourage retrying an ambiguous increment/mutation.
      retryable: !ambiguous && err.status === 429,
      hasActiveCart: Boolean(currentCart && !currentCart.is_empty),
    };
  }
  return {
    code: 'CART_UPDATE_UNCERTAIN',
    message:
      "We couldn't confirm whether that cart update finished. Refreshed your latest cart so you can verify before trying again.",
    toolName,
    retryable: false,
    hasActiveCart: Boolean(currentCart && !currentCart.is_empty),
  };
}

export function CartProvider({ children }: { children: React.ReactNode }) {
  const { status, token, profile } = useAuth();
  const [cart, setCart] = useState<CartSnapshot | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pendingDishIds, setPendingDishIds] = useState<Set<string>>(() => new Set());
  const [clearing, setClearing] = useState(false);
  const [actionError, setActionError] = useState<ErrorMetaInput | null>(null);
  const [lastCartActivity, setLastCartActivity] = useState<CartActivityNotice | null>(null);

  const epochRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const mutationAbortRef = useRef<AbortController | null>(null);
  const mutatingRef = useRef(false);
  const lastAnnouncedVersionRef = useRef<number | null>(null);
  const activeUserIdRef = useRef<string | null>(null);
  const cartRef = useRef<CartSnapshot | null>(null);
  cartRef.current = cart;

  const currentUserId = status === 'authenticated' ? (profile?.user_id ?? null) : null;

  const cancelCartRequests = useCallback(() => {
    epochRef.current += 1;
    abortRef.current?.abort();
    abortRef.current = null;
    mutationAbortRef.current?.abort();
    mutationAbortRef.current = null;
    mutatingRef.current = false;
    setLoading(false);
    setPendingDishIds(new Set());
    setClearing(false);
  }, []);

  // Reset cart immediately and abort any in-flight request on logout or account switch.
  useEffect(() => {
    if (activeUserIdRef.current !== currentUserId) {
      cancelCartRequests();
      activeUserIdRef.current = currentUserId;
      cartRef.current = null;
      lastAnnouncedVersionRef.current = null;
      setCart(null);
      setError(null);
      setActionError(null);
      setLastCartActivity(null);
    }
  }, [cancelCartRequests, currentUserId]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
      mutationAbortRef.current?.abort();
    };
  }, []);

  const clearActionError = useCallback(() => setActionError(null), []);
  const dismissCartActivity = useCallback(() => setLastCartActivity(null), []);

  const applyCartSnapshot = useCallback((snapshot: CartSnapshot, expectedUserId?: string) => {
    if (expectedUserId && expectedUserId !== activeUserIdRef.current) {
      return;
    }
    const current = cartRef.current;
    // Strictly ignore stale snapshots so older SSE/REST responses never revert newer carts.
    if (current && snapshot.version < current.version) {
      return;
    }
    cartRef.current = snapshot;
    setCart(snapshot);
    setError(null);
    // Clear stale mutation activity when an external transition (e.g. checkout) empties the cart.
    if (snapshot.is_empty && current && !current.is_empty) {
      setLastCartActivity(null);
    }
  }, []);

  const refreshCart = useCallback(async (): Promise<CartSnapshot | null> => {
    if (status !== 'authenticated' || !token || !currentUserId) return null;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const epoch = epochRef.current;
    const reqUserId = currentUserId;
    setLoading(true);
    try {
      const snap = await getCartApi(token, controller.signal);
      if (
        controller.signal.aborted ||
        epoch !== epochRef.current ||
        activeUserIdRef.current !== reqUserId
      ) {
        return null;
      }
      applyCartSnapshot(snap, reqUserId);
      return snap;
    } catch (err) {
      if (
        controller.signal.aborted ||
        epoch !== epochRef.current ||
        activeUserIdRef.current !== reqUserId
      ) {
        return null;
      }
      if (err instanceof ApiError && err.code === 'REQUEST_CANCELLED') return null;
      setError(
        err instanceof ApiError
          ? err.message
          : 'Could not refresh your cart right now. Please try again.',
      );
      return null;
    } finally {
      // Only the currently active request may clear loading or abortRef.
      if (abortRef.current === controller) {
        abortRef.current = null;
        if (epoch === epochRef.current && activeUserIdRef.current === reqUserId) {
          setLoading(false);
        }
      }
    }
  }, [applyCartSnapshot, currentUserId, status, token]);

  const runMutation = useCallback(
    async (
      kind: 'set' | 'remove' | 'clear',
      dishId: string | undefined,
      quantity: number | undefined,
      execute: (
        signal: AbortSignal,
        requestId: string,
      ) => Promise<{ changed: boolean; cart: CartSnapshot }>,
    ): Promise<CartMutationOutcome> => {
      if (status !== 'authenticated' || !token || !currentUserId || mutatingRef.current) {
        return { ok: false, cart: cartRef.current, changed: false, errorMeta: null };
      }
      mutatingRef.current = true;
      setActionError(null);
      const controller = new AbortController();
      mutationAbortRef.current = controller;
      const epoch = epochRef.current;
      const reqUserId = currentUserId;
      const requestId = createClientRequestId('cart');

      if (kind === 'clear') {
        setClearing(true);
      } else if (dishId) {
        setPendingDishIds((prev) => {
          const next = new Set(prev);
          next.add(dishId);
          return next;
        });
      }

      try {
        const prevCart = cartRef.current;
        const prevLine = dishId ? prevCart?.items.find((i) => i.dish_id === dishId) : undefined;
        const res = await execute(controller.signal, requestId);
        if (
          controller.signal.aborted ||
          epoch !== epochRef.current ||
          activeUserIdRef.current !== reqUserId
        ) {
          return { ok: false, cart: null, changed: false, errorMeta: null };
        }
        applyCartSnapshot(res.cart, reqUserId);
        // Emit lightweight read-only activity feedback strictly when server state actually changed.
        if (res.changed && lastAnnouncedVersionRef.current !== res.cart.version) {
          lastAnnouncedVersionRef.current = res.cart.version;
          let activityMsg = '';
          if (kind === 'clear') {
            activityMsg = 'Cleared your cart.';
          } else if (kind === 'remove' || (kind === 'set' && quantity === 0)) {
            const name = prevLine?.name ?? 'item';
            activityMsg = res.cart.is_empty
              ? `Removed ${name}. Your cart is now empty.`
              : `Removed ${name}. Your new total is ${formatInr(res.cart.total)}.`;
          } else {
            const updatedLine = res.cart.items.find((i) => i.dish_id === dishId);
            const name = updatedLine?.name ?? prevLine?.name ?? 'item';
            const qty = updatedLine?.quantity ?? quantity ?? 1;
            const unitLabel = qty === 1 ? 'portion' : 'portions';
            activityMsg = `Updated ${name} to ${qty} ${unitLabel}. Your new total is ${formatInr(res.cart.total)}.`;
          }
          setLastCartActivity({
            id: `${res.cart.cart_id ?? 'cart'}-v${res.cart.version}`,
            message: activityMsg,
            version: res.cart.version,
          });
        }
        return { ok: true, cart: res.cart, changed: res.changed, errorMeta: null };
      } catch (err) {
        if (
          controller.signal.aborted ||
          epoch !== epochRef.current ||
          activeUserIdRef.current !== reqUserId
        ) {
          return { ok: false, cart: null, changed: false, errorMeta: null };
        }
        if (err instanceof ApiError && err.code === 'REQUEST_CANCELLED') {
          return { ok: false, cart: cartRef.current, changed: false, errorMeta: null };
        }
        const meta = extractActionErrorMeta(err, 'add_to_cart', cartRef.current, dishId, quantity);
        setActionError(meta);
        if (isAmbiguousCartMutationError(err)) {
          // M-04: Reconcile authoritative cart state read-only after ambiguous network failure.
          void refreshCart();
        }
        return { ok: false, cart: cartRef.current, changed: false, errorMeta: meta };
      } finally {
        if (mutationAbortRef.current === controller) {
          mutationAbortRef.current = null;
          mutatingRef.current = false;
          if (epoch === epochRef.current && activeUserIdRef.current === reqUserId) {
            if (kind === 'clear') {
              setClearing(false);
            } else if (dishId) {
              setPendingDishIds((prev) => {
                const next = new Set(prev);
                next.delete(dishId);
                return next;
              });
            }
          }
        }
      }
    },
    [applyCartSnapshot, currentUserId, refreshCart, status, token],
  );

  const setItemQuantity = useCallback(
    (dishId: string, quantity: number) => {
      if (!token) {
        return Promise.resolve({ ok: false, cart: null, changed: false, errorMeta: null });
      }
      const safeQty = Math.max(0, Math.trunc(quantity));
      return runMutation('set', dishId, safeQty, (signal, clientRequestId) =>
        setCartItemQuantityApi(token, dishId, safeQty, { signal, clientRequestId }),
      );
    },
    [runMutation, token],
  );

  const removeItem = useCallback(
    (dishId: string) => {
      if (!token) {
        return Promise.resolve({ ok: false, cart: null, changed: false, errorMeta: null });
      }
      return runMutation('remove', dishId, 0, (signal, clientRequestId) =>
        removeCartItemApi(token, dishId, { signal, clientRequestId }),
      );
    },
    [runMutation, token],
  );

  const clearCart = useCallback(() => {
    if (!token) {
      return Promise.resolve({ ok: false, cart: null, changed: false, errorMeta: null });
    }
    return runMutation('clear', undefined, undefined, (signal, clientRequestId) =>
      clearCartApi(token, { signal, clientRequestId }),
    );
  }, [runMutation, token]);

  useEffect(() => {
    if (status === 'authenticated' && token && currentUserId) {
      void refreshCart();
    }
  }, [status, token, currentUserId, refreshCart]);

  const itemCount = useMemo(
    () => (cart?.items ?? []).reduce((sum, item) => sum + item.quantity, 0),
    [cart],
  );

  const isMutating = clearing || pendingDishIds.size > 0;

  const value = useMemo<CartContextValue>(
    () => ({
      cart,
      itemCount,
      loading,
      error,
      isMutating,
      pendingDishIds,
      clearing,
      actionError,
      lastCartActivity,
      clearActionError,
      dismissCartActivity,
      applyCartSnapshot,
      refreshCart,
      setItemQuantity,
      removeItem,
      clearCart,
      cancelCartRequests,
    }),
    [
      cart,
      itemCount,
      loading,
      error,
      isMutating,
      pendingDishIds,
      clearing,
      actionError,
      lastCartActivity,
      clearActionError,
      dismissCartActivity,
      applyCartSnapshot,
      refreshCart,
      setItemQuantity,
      removeItem,
      clearCart,
      cancelCartRequests,
    ],
  );

  return <CartContext.Provider value={value}>{children}</CartContext.Provider>;
}

// eslint-disable-next-line react-refresh/only-export-components
export function useCart(): CartContextValue {
  const ctx = useContext(CartContext);
  if (!ctx) throw new Error('useCart must be used within CartProvider.');
  return ctx;
}
