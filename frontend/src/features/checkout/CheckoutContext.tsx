import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { getChatSessionDetailApi, getCheckoutStatusApi, streamChat } from '../../lib/api/chat';
import { ApiError, createClientRequestId } from '../../lib/api/client';
import { compareMoneyExact } from '../../lib/formatting';
import type {
  AgentEvent,
  ApprovalActionType,
  CartSnapshot,
  CheckoutStatusResponse,
  OrderPreviewLineItem,
  OrderSummary,
  PendingPreviewSummary,
} from '../../types/api';
import { useAuth } from '../auth/AuthContext';
import { useCart } from '../cart/CartContext';

export type PreviewInvalidReason =
  'expired' | 'stale' | 'closed' | 'constraint' | 'used' | 'missing';

export interface PlacedOrderSummary {
  orderId: string;
  status: 'PLACED';
  restaurantName: string;
  items: OrderPreviewLineItem[];
  total: string;
  estimatedEtaMinutes: number;
  deliveryAddress: string;
  extraApprovalConfirmed: boolean;
  placedAt: string;
  cartVerifiedEmpty: boolean | null;
}

export interface UncertainOrderState {
  code: string;
  message: string;
  conversationId: string | null;
  clientRequestId: string | null;
  checking: boolean;
  matchingOrder: OrderSummary | null;
  correlationSource?: CheckoutStatusResponse['correlation_source'];
  cartEmpty: boolean | null;
  ordersChecked: boolean;
  cartChecked: boolean;
  sessionChecked: boolean;
  errorText: string | null;
  stageWasFinal: boolean;
  previewSnapshot: {
    previewRef: string;
    restaurantId: string;
    total: string;
  } | null;
}

interface CheckoutContextValue {
  conversationId: string | null;
  pendingPreview: PendingPreviewSummary | null;
  placedOrder: PlacedOrderSummary | null;
  invalidReason: PreviewInvalidReason | null;
  invalidMessage: string | null;
  uncertainOutcome: UncertainOrderState | null;
  isSheetOpen: boolean;
  isSubmitting: boolean;
  actionError: { code: string; message: string } | null;
  stageEnteredAtMs: number;
  isPreviewFreshForCart: boolean;
  setActiveConversationId: (convId: string | null) => void;
  setPendingPreview: (
    preview: PendingPreviewSummary | null,
    options?: { openSheet?: boolean },
  ) => void;
  applyOrderPreviewEvent: (
    event: Extract<AgentEvent, { type: 'order_preview' }>,
    options?: { openSheet?: boolean },
  ) => void;
  applyExtraApprovalEvent: (
    event: Extract<AgentEvent, { type: 'extra_approval_required' }>,
    options?: { openSheet?: boolean },
  ) => void;
  applyOrderPlacedEvent: (
    event: Extract<AgentEvent, { type: 'order_placed' }>,
    options?: { openSheet?: boolean },
  ) => void;
  openSheet: () => void;
  closeSheet: () => void;
  clearPlacedOrder: () => void;
  clearCheckoutState: () => void;
  markPreviewStaleIfMismatched: (cart: CartSnapshot | null) => void;
  registerPreviewHandler: (handler: (() => void) | null) => void;
  registerApprovalEventListener: (listener: ((event: AgentEvent) => void) | null) => void;
  requestPreview: () => void;
  submitApprovalAction: (type: ApprovalActionType, previewRef: string) => Promise<void>;
  reconcileUncertainOutcome: () => Promise<void>;
}

const CheckoutContext = createContext<CheckoutContextValue | null>(null);

const RECOVERY_STORAGE_PREFIX = 'twiggy_pending_recovery:';

interface PersistedRecoveryHandle {
  code: string;
  conversationId: string | null;
  clientRequestId: string | null;
  stageWasFinal: boolean;
  previewSnapshot: UncertainOrderState['previewSnapshot'];
}

function recoveryKey(userId: string): string {
  return `${RECOVERY_STORAGE_PREFIX}${userId}`;
}

function readRecoveryHandle(userId: string): PersistedRecoveryHandle | null {
  try {
    const raw = window.sessionStorage.getItem(recoveryKey(userId));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    if (!parsed || typeof parsed.code !== 'string') return null;
    const snap =
      parsed.previewSnapshot && typeof parsed.previewSnapshot === 'object'
        ? (parsed.previewSnapshot as Record<string, unknown>)
        : null;
    return {
      code: parsed.code.slice(0, 64),
      conversationId: typeof parsed.conversationId === 'string' ? parsed.conversationId : null,
      clientRequestId: typeof parsed.clientRequestId === 'string' ? parsed.clientRequestId : null,
      stageWasFinal: Boolean(parsed.stageWasFinal),
      previewSnapshot:
        snap &&
        typeof snap.previewRef === 'string' &&
        typeof snap.restaurantId === 'string' &&
        typeof snap.total === 'string'
          ? {
              previewRef: snap.previewRef,
              restaurantId: snap.restaurantId,
              total: snap.total,
            }
          : null,
    };
  } catch {
    return null;
  }
}

function writeRecoveryHandle(userId: string, state: UncertainOrderState): void {
  try {
    // Strictly nonsecret handle — zero confirmation IDs, approval tokens, or PII.
    const handle: PersistedRecoveryHandle = {
      code: state.code.slice(0, 64),
      conversationId: state.conversationId,
      clientRequestId: state.clientRequestId,
      stageWasFinal: state.stageWasFinal,
      previewSnapshot: state.previewSnapshot,
    };
    window.sessionStorage.setItem(recoveryKey(userId), JSON.stringify(handle));
  } catch {
    // Ignore storage quota/privacy mode failures.
  }
}

function clearRecoveryHandle(userId: string | null): void {
  try {
    if (userId) {
      window.sessionStorage.removeItem(recoveryKey(userId));
    }
  } catch {
    // Ignore storage errors.
  }
}

function clearForeignRecoveryHandles(activeUserId: string | null): void {
  try {
    const keysToRemove: string[] = [];
    for (let i = 0; i < window.sessionStorage.length; i += 1) {
      const k = window.sessionStorage.key(i);
      if (
        k &&
        k.startsWith(RECOVERY_STORAGE_PREFIX) &&
        (!activeUserId || k !== recoveryKey(activeUserId))
      ) {
        keysToRemove.push(k);
      }
    }
    for (const k of keysToRemove) {
      window.sessionStorage.removeItem(k);
    }
  } catch {
    // Ignore storage errors.
  }
}

const INVALID_COPY: Record<PreviewInvalidReason, string> = {
  expired: 'Your confirmation has expired. Request a fresh preview.',
  stale: 'Your cart has changed. Review the updated order before confirming.',
  closed: 'This kitchen is currently closed. Update your cart before ordering.',
  constraint:
    'Your cart no longer matches your current preferences or budget. Review your cart first.',
  used: 'This confirmation has already been used. Check your cart or orders before continuing.',
  missing: 'That preview is no longer active. Request a fresh preview to continue.',
};

const STALE_ERROR_CODES = new Set([
  'CART_MODIFIED',
  'PRICE_CHANGED',
  'ADDRESS_CHANGED',
  'CART_EMPTY',
]);
const EXPIRED_ERROR_CODES = new Set([
  'APPROVAL_EXPIRED',
  'CONFIRMATION_EXPIRED',
  'PREVIEW_EXPIRED',
]);
const CONSTRAINT_ERROR_CODES = new Set([
  'DIET_VIOLATION',
  'ALLERGEN_VIOLATION',
  'BUDGET_EXCEEDED',
  'ETA_EXCEEDED',
]);

export function CheckoutProvider({ children }: { children: React.ReactNode }) {
  const { status, token, profile } = useAuth();
  const { cart, applyCartSnapshot, refreshCart } = useCart();
  const queryClient = useQueryClient();

  const [conversationId, setConversationId] = useState<string | null>(null);
  const [pendingPreview, setPendingPreviewState] = useState<PendingPreviewSummary | null>(null);
  const [placedOrder, setPlacedOrder] = useState<PlacedOrderSummary | null>(null);
  const [invalidReason, setInvalidReason] = useState<PreviewInvalidReason | null>(null);
  const [invalidMessage, setInvalidMessage] = useState<string | null>(null);
  const [uncertainOutcome, setUncertainOutcome] = useState<UncertainOrderState | null>(null);
  const [isSheetOpen, setIsSheetOpen] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [actionError, setActionError] = useState<{ code: string; message: string } | null>(null);
  const [stageEnteredAtMs, setStageEnteredAtMs] = useState(0);

  const currentUserId = status === 'authenticated' ? (profile?.user_id ?? null) : null;
  const activeUserIdRef = useRef<string | null>(currentUserId);
  const epochRef = useRef(0);
  const reconcileEpochRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const submittingRef = useRef(false);
  const pendingPreviewRef = useRef<PendingPreviewSummary | null>(null);
  pendingPreviewRef.current = pendingPreview;
  const previewHandlerRef = useRef<(() => void) | null>(null);
  const eventListenerRef = useRef<((event: AgentEvent) => void) | null>(null);

  const restoredRecoveryUserRef = useRef<string | null>(null);

  const clearCheckoutState = useCallback((options?: { preserveStorage?: boolean }) => {
    epochRef.current += 1;
    reconcileEpochRef.current += 1;
    abortRef.current?.abort();
    abortRef.current = null;
    submittingRef.current = false;
    pendingPreviewRef.current = null;
    restoredRecoveryUserRef.current = null;
    if (!options?.preserveStorage) {
      clearRecoveryHandle(activeUserIdRef.current);
      clearForeignRecoveryHandles(null);
    }
    setConversationId(null);
    setPendingPreviewState(null);
    setPlacedOrder(null);
    setInvalidReason(null);
    setInvalidMessage(null);
    setUncertainOutcome(null);
    setActionError(null);
    setIsSubmitting(false);
    setIsSheetOpen(false);
  }, []);

  // Wipe checkout state and abort any pending approval stream on logout / account switch.
  // On initial null -> user hydration, preserve this user's nonsecret recovery handle for M-05.
  useEffect(() => {
    const prevUserId = activeUserIdRef.current;
    if (prevUserId !== currentUserId) {
      activeUserIdRef.current = currentUserId;
      if (prevUserId !== null) {
        clearRecoveryHandle(prevUserId);
        clearForeignRecoveryHandles(currentUserId);
        clearCheckoutState({ preserveStorage: true });
      } else {
        clearForeignRecoveryHandles(currentUserId);
      }
    }
  }, [clearCheckoutState, currentUserId]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  const markInvalid = useCallback((reason: PreviewInvalidReason, customMessage?: string) => {
    setInvalidReason(reason);
    setInvalidMessage(customMessage ?? INVALID_COPY[reason]);
    setActionError(null);
  }, []);

  const setPendingPreview = useCallback(
    (preview: PendingPreviewSummary | null, options?: { openSheet?: boolean }) => {
      reconcileEpochRef.current += 1;
      setPendingPreviewState(preview);
      pendingPreviewRef.current = preview;
      if (preview) {
        setPlacedOrder(null);
        setActionError(null);
        setUncertainOutcome(null);
        clearRecoveryHandle(activeUserIdRef.current);
        const expMs = Date.parse(preview.expires_at);
        if (Number.isFinite(expMs) && expMs <= Date.now()) {
          markInvalid('expired');
        } else {
          setInvalidReason(null);
          setInvalidMessage(null);
        }
        if (preview.stage === 'high_value') {
          setStageEnteredAtMs(Date.now());
        }
        if (options?.openSheet) {
          setIsSheetOpen(true);
        }
      }
    },
    [markInvalid],
  );

  const applyOrderPreviewEvent = useCallback(
    (ev: Extract<AgentEvent, { type: 'order_preview' }>, options?: { openSheet?: boolean }) => {
      const merged: PendingPreviewSummary = {
        preview_ref: ev.preview.preview_ref,
        cart_version: ev.preview.cart_version,
        total: ev.total,
        restaurant_id: ev.restaurant_id,
        restaurant_name: ev.restaurant_name,
        delivery_address: ev.delivery_address,
        requires_extra_approval: ev.preview.requires_extra_approval,
        stage: ev.preview.stage,
        expires_at: ev.preview.expires_at,
        threshold: ev.preview.threshold,
        items: ev.items,
        subtotal: ev.subtotal,
        delivery_fee: ev.delivery_fee,
        platform_fee: ev.platform_fee,
        tax: ev.tax,
        city: ev.city ?? null,
        uses_city_fallback: ev.uses_city_fallback ?? null,
        estimated_eta_minutes: ev.estimated_eta_minutes,
        effective_budget: ev.effective_budget ?? null,
        remaining_budget: ev.remaining_budget ?? null,
        effective_diet: ev.effective_diet ?? null,
        excluded_allergens: ev.excluded_allergens ?? null,
        order_constraints: ev.order_constraints ?? null,
        special_instructions: ev.special_instructions ?? null,
        approval_instructions: ev.approval_instructions,
      };
      setConversationId(ev.conversation_id);
      setPendingPreview(merged, { openSheet: options?.openSheet ?? true });
      // preview_order can atomically bump cart.version when persisting stricter order constraints;
      // sync the authoritative cart immediately when our cached snapshot lags behind.
      if (cart && ev.preview.cart_version > cart.version) {
        void refreshCart();
      }
    },
    [cart, refreshCart, setPendingPreview],
  );

  const markPreviewStaleIfMismatched = useCallback(
    (liveCart: CartSnapshot | null) => {
      const preview = pendingPreviewRef.current;
      if (!preview || !liveCart || invalidReason === 'expired' || invalidReason === 'used') {
        return;
      }
      if (liveCart.is_empty) {
        markInvalid('stale');
        return;
      }
      // If cached cart lags behind the newer server preview (e.g. preview_order persisted
      // stricter constraints and bumped Cart.version), do not falsely mark the preview stale.
      if (liveCart.version < preview.cart_version) {
        return;
      }
      if (liveCart.version > preview.cart_version) {
        markInvalid('stale');
        return;
      }
      const totalCmp = compareMoneyExact(liveCart.total, preview.total);
      if (totalCmp !== null && totalCmp !== 0) {
        markInvalid('stale');
        return;
      }
      if (liveCart.is_open === false) {
        markInvalid('closed');
        return;
      }
      if (!liveCart.compatible_with_profile) {
        markInvalid('constraint');
      }
    },
    [invalidReason, markInvalid],
  );

  // React automatically when CartContext observes an updated version/price/availability.
  useEffect(() => {
    if (pendingPreview && cart && !placedOrder && !uncertainOutcome && !isSubmitting) {
      markPreviewStaleIfMismatched(cart);
    }
  }, [
    cart,
    isSubmitting,
    markPreviewStaleIfMismatched,
    pendingPreview,
    placedOrder,
    uncertainOutcome,
  ]);

  const isPreviewFreshForCart = useMemo(() => {
    if (!pendingPreview || invalidReason || uncertainOutcome) return false;
    const expMs = Date.parse(pendingPreview.expires_at);
    if (Number.isFinite(expMs) && expMs <= Date.now()) return false;
    if (!cart) return true;
    if (cart.is_empty || cart.version > pendingPreview.cart_version) return false;
    const cmp = compareMoneyExact(cart.total, pendingPreview.total);
    if (cmp !== null && cmp !== 0) return false;
    if (cart.is_open === false || !cart.compatible_with_profile) return false;
    return true;
  }, [cart, invalidReason, pendingPreview, uncertainOutcome]);

  const applyExtraApprovalEvent = useCallback(
    (
      ev: Extract<AgentEvent, { type: 'extra_approval_required' }>,
      options?: { openSheet?: boolean },
    ) => {
      reconcileEpochRef.current += 1;
      setUncertainOutcome(null);
      setInvalidReason(null);
      setInvalidMessage(null);
      setPendingPreviewState((prev) => {
        if (!prev || prev.preview_ref !== ev.preview_ref) return prev;
        const next = { ...prev, stage: 'high_value' as const, expires_at: ev.expires_at };
        pendingPreviewRef.current = next;
        return next;
      });
      setStageEnteredAtMs(Date.now());
      if (options?.openSheet) setIsSheetOpen(true);
    },
    [],
  );

  const applyOrderPlacedEvent = useCallback(
    (
      ev: Extract<AgentEvent, { type: 'order_placed' }>,
      options?: { openSheet?: boolean; capturedItems?: OrderPreviewLineItem[] },
    ) => {
      reconcileEpochRef.current += 1;
      const items =
        options?.capturedItems ??
        (pendingPreviewRef.current?.items ? [...pendingPreviewRef.current.items] : []);
      pendingPreviewRef.current = null;
      setPendingPreviewState(null);
      setInvalidReason(null);
      setInvalidMessage(null);
      setUncertainOutcome(null);
      setPlacedOrder({
        orderId: ev.order_id,
        status: ev.status,
        restaurantName: ev.restaurant_name,
        items,
        total: ev.total,
        estimatedEtaMinutes: ev.estimated_eta_minutes,
        deliveryAddress: ev.delivery_address,
        extraApprovalConfirmed: ev.extra_approval_confirmed,
        placedAt: ev.placed_at,
        cartVerifiedEmpty: null,
      });
      clearRecoveryHandle(activeUserIdRef.current);
      if (options?.openSheet) setIsSheetOpen(true);
    },
    [],
  );

  const reconcileWithReads = useCallback(
    async (
      convId: string | null,
      baseState: UncertainOrderState,
      previewSnapshot: UncertainOrderState['previewSnapshot'],
    ) => {
      if (!token) return;
      const myEpoch = epochRef.current;
      const myReconcileEpoch = ++reconcileEpochRef.current;
      const myUserId = activeUserIdRef.current;
      setUncertainOutcome({ ...baseState, checking: true, errorText: null });

      let cartChecked = false;
      let cartEmpty: boolean | null = null;
      let ordersChecked = false;
      let matchingOrder: OrderSummary | null = null;
      let correlationSource: CheckoutStatusResponse['correlation_source'] = 'none';
      let sessionChecked = false;
      let confirmedHighValueTransition = false;
      let verifiedNotPlacedCode: string | null = null;

      const statusPromise = baseState.clientRequestId
        ? getCheckoutStatusApi(token, {
            clientRequestId: baseState.clientRequestId,
            conversationId: convId,
            previewRef: previewSnapshot?.previewRef ?? null,
          })
        : Promise.resolve(null);

      const [cartRes, statusRes, sessionRes] = await Promise.allSettled([
        refreshCart(),
        statusPromise,
        convId
          ? getChatSessionDetailApi(token, convId, { messagesLimit: 10, messagesOffset: 0 })
          : Promise.resolve(null),
      ]);

      if (
        myEpoch !== epochRef.current ||
        myReconcileEpoch !== reconcileEpochRef.current ||
        activeUserIdRef.current !== myUserId
      ) {
        return;
      }

      if (cartRes.status === 'fulfilled' && cartRes.value !== null) {
        cartChecked = true;
        cartEmpty = cartRes.value.is_empty;
      }
      if (statusRes.status === 'fulfilled' && statusRes.value !== null) {
        const res = statusRes.value;
        ordersChecked = true;
        correlationSource = res.correlation_source;
        // Strictly trust exact server-side correlation; never match by restaurant+total.
        if (res.status === 'confirmed' && res.order) {
          matchingOrder = res.order;
        } else if (
          res.status === 'high_value_required' &&
          !baseState.stageWasFinal &&
          res.pending_preview &&
          (!previewSnapshot || res.pending_preview.preview_ref === previewSnapshot.previewRef)
        ) {
          setPendingPreviewState(res.pending_preview);
          pendingPreviewRef.current = res.pending_preview;
          setStageEnteredAtMs(Date.now());
          confirmedHighValueTransition = true;
        } else if (
          res.status === 'not_placed' &&
          (res.correlation_source === 'idempotency_event' ||
            res.correlation_source === 'idempotency_status')
        ) {
          verifiedNotPlacedCode = res.error_code ?? 'NOT_PLACED';
        }
      }
      if (sessionRes.status === 'fulfilled') {
        sessionChecked = true;
        const detail = sessionRes.value;
        if (detail && !confirmedHighValueTransition) {
          // M-06: Never let a Stage 1 recovery handle for Preview A adopt/authorize Preview B.
          const matchesOriginalPreview =
            !previewSnapshot ||
            (detail.pending_preview &&
              detail.pending_preview.preview_ref === previewSnapshot.previewRef);
          if (detail.pending_preview && matchesOriginalPreview) {
            setPendingPreviewState(detail.pending_preview);
            pendingPreviewRef.current = detail.pending_preview;
            if (detail.pending_preview.stage === 'high_value') {
              setStageEnteredAtMs(Date.now());
              if (!baseState.stageWasFinal) {
                confirmedHighValueTransition = true;
              }
            }
          } else if (!detail.pending_preview) {
            setPendingPreviewState(null);
            pendingPreviewRef.current = null;
          }
          void queryClient.invalidateQueries({ queryKey: ['chat-sessions', profile?.user_id] });
        } else if (detail) {
          void queryClient.invalidateQueries({ queryKey: ['chat-sessions', profile?.user_id] });
        }
      }

      if (confirmedHighValueTransition && !baseState.stageWasFinal) {
        clearRecoveryHandle(myUserId);
        setUncertainOutcome(null);
        setInvalidReason(null);
        setInvalidMessage(null);
        return;
      }

      if (verifiedNotPlacedCode !== null && !matchingOrder) {
        clearRecoveryHandle(myUserId);
        setUncertainOutcome(null);
        if (EXPIRED_ERROR_CODES.has(verifiedNotPlacedCode)) {
          markInvalid('expired', INVALID_COPY.expired);
        } else if (STALE_ERROR_CODES.has(verifiedNotPlacedCode)) {
          markInvalid('stale', INVALID_COPY.stale);
        } else if (verifiedNotPlacedCode === 'CLOSED_RESTAURANT') {
          markInvalid('closed', INVALID_COPY.closed);
        } else if (CONSTRAINT_ERROR_CODES.has(verifiedNotPlacedCode)) {
          markInvalid('constraint', INVALID_COPY.constraint);
        } else if (verifiedNotPlacedCode === 'CONFIRMATION_ALREADY_USED') {
          markInvalid('used', INVALID_COPY.used);
        } else {
          setActionError({
            code: verifiedNotPlacedCode,
            message: 'No order was placed. Review your cart and try again.',
          });
        }
        return;
      }

      if (matchingOrder && myUserId) {
        clearRecoveryHandle(myUserId);
      }

      const anyFailed =
        !cartChecked ||
        (Boolean(baseState.clientRequestId) && !ordersChecked) ||
        (Boolean(convId) && !sessionChecked);
      const nextUncertain: UncertainOrderState = {
        ...baseState,
        checking: false,
        matchingOrder,
        correlationSource,
        cartEmpty,
        ordersChecked,
        cartChecked,
        sessionChecked,
        errorText: anyFailed
          ? 'Could not refresh every record yet. Check again before submitting a new order.'
          : null,
      };
      if (!matchingOrder && myUserId) {
        writeRecoveryHandle(myUserId, nextUncertain);
      }
      setUncertainOutcome(nextUncertain);
    },
    [markInvalid, profile?.user_id, queryClient, refreshCart, token],
  );

  // M-05: Restore nonsecret uncertain-placement recovery handle automatically after hard reload.
  useEffect(() => {
    if (!currentUserId || !token || restoredRecoveryUserRef.current === currentUserId) {
      return;
    }
    restoredRecoveryUserRef.current = currentUserId;
    const saved = readRecoveryHandle(currentUserId);
    if (!saved) return;
    const restored: UncertainOrderState = {
      code: saved.code,
      message: saved.stageWasFinal
        ? "We couldn't verify your order status. To prevent duplicate orders, confirmation is temporarily paused. Check your latest status before trying again."
        : "We couldn't confirm whether your first review step finished. Check your latest status before continuing.",
      conversationId: saved.conversationId,
      clientRequestId: saved.clientRequestId,
      checking: true,
      matchingOrder: null,
      correlationSource: 'none',
      cartEmpty: null,
      ordersChecked: false,
      cartChecked: false,
      sessionChecked: false,
      errorText: null,
      stageWasFinal: saved.stageWasFinal,
      previewSnapshot: saved.previewSnapshot,
    };
    if (saved.conversationId) {
      setConversationId(saved.conversationId);
    }
    setIsSheetOpen(true);
    void reconcileWithReads(saved.conversationId, restored, saved.previewSnapshot);
  }, [currentUserId, reconcileWithReads, token]);

  const reconcileUncertainOutcome = useCallback(async () => {
    if (!uncertainOutcome) return;
    const snap =
      uncertainOutcome.previewSnapshot ??
      (pendingPreviewRef.current
        ? {
            previewRef: pendingPreviewRef.current.preview_ref,
            restaurantId: pendingPreviewRef.current.restaurant_id,
            total: pendingPreviewRef.current.total,
          }
        : null);
    await reconcileWithReads(
      uncertainOutcome.conversationId ?? conversationId,
      uncertainOutcome,
      snap,
    );
  }, [conversationId, reconcileWithReads, uncertainOutcome]);

  const submitApprovalAction = useCallback(
    async (type: ApprovalActionType, previewRef: string) => {
      const preview = pendingPreviewRef.current;
      if (!token || !conversationId || !preview || submittingRef.current || uncertainOutcome) {
        return;
      }
      if (preview.preview_ref !== previewRef) {
        markInvalid('missing');
        return;
      }
      const expMs = Date.parse(preview.expires_at);
      if (type !== 'reject_preview' && Number.isFinite(expMs) && expMs <= Date.now()) {
        markInvalid('expired');
        return;
      }

      const isFinalPlacement =
        type === 'confirm_high_value' ||
        (type === 'confirm_order' && !preview.requires_extra_approval);

      submittingRef.current = true;
      setIsSubmitting(true);
      setActionError(null);
      const myEpoch = epochRef.current;
      const myUserId = activeUserIdRef.current;
      const controller = new AbortController();
      abortRef.current = controller;

      const capturedItems: OrderPreviewLineItem[] = preview.items ? [...preview.items] : [];
      const requestId = createClientRequestId(type === 'reject_preview' ? 'rej' : 'apr');
      const previewSnap = {
        previewRef: preview.preview_ref,
        restaurantId: preview.restaurant_id,
        total: preview.total,
      };
      // Persist nonsecret recovery handle BEFORE streaming so a mid-flight hard reload reconciles.
      if (type !== 'reject_preview' && myUserId) {
        writeRecoveryHandle(myUserId, {
          code: 'REQUEST_OUTCOME_UNCERTAIN',
          message: isFinalPlacement
            ? "We couldn't verify your order status. To prevent duplicate orders, confirmation is temporarily paused. Check your latest status before trying again."
            : "We couldn't confirm whether your first review step finished. Check your latest status before continuing.",
          conversationId,
          clientRequestId: requestId,
          checking: true,
          matchingOrder: null,
          correlationSource: 'none',
          cartEmpty: null,
          ordersChecked: false,
          cartChecked: false,
          sessionChecked: false,
          errorText: null,
          stageWasFinal: isFinalPlacement,
          previewSnapshot: previewSnap,
        });
      }
      let sawOrderPlaced = false;
      let sawExtraApproval = false;
      let sawKnownSafeError = false;
      let sawAmbiguousError = false;
      let lastErrorCode = '';
      let lastErrorMsg = '';

      try {
        await streamChat({
          token,
          body: {
            conversation_id: conversationId,
            approval_action: { type, preview_ref: previewRef },
            client_request_id: requestId,
          },
          signal: controller.signal,
          onEvent: (ev) => {
            if (myEpoch !== epochRef.current || activeUserIdRef.current !== myUserId) return;
            eventListenerRef.current?.(ev);

            if (ev.type === 'cart_updated') {
              applyCartSnapshot(ev.cart, myUserId ?? undefined);
              return;
            }
            if (ev.type === 'extra_approval_required') {
              sawExtraApproval = true;
              clearRecoveryHandle(myUserId);
              setPendingPreviewState((prev) => {
                if (!prev || prev.preview_ref !== ev.preview_ref) return prev;
                const next = { ...prev, stage: 'high_value' as const, expires_at: ev.expires_at };
                pendingPreviewRef.current = next;
                return next;
              });
              setStageEnteredAtMs(Date.now());
              setInvalidReason(null);
              setInvalidMessage(null);
              return;
            }
            if (ev.type === 'order_placed') {
              sawOrderPlaced = true;
              clearRecoveryHandle(myUserId);
              pendingPreviewRef.current = null;
              setPendingPreviewState(null);
              setInvalidReason(null);
              setInvalidMessage(null);
              setUncertainOutcome(null);
              setPlacedOrder({
                orderId: ev.order_id,
                status: ev.status,
                restaurantName: ev.restaurant_name,
                items: capturedItems,
                total: ev.total,
                estimatedEtaMinutes: ev.estimated_eta_minutes,
                deliveryAddress: ev.delivery_address,
                extraApprovalConfirmed: ev.extra_approval_confirmed,
                placedAt: ev.placed_at,
                cartVerifiedEmpty: null,
              });
              return;
            }
            if (ev.type === 'error') {
              lastErrorCode = ev.code;
              lastErrorMsg = ev.message;
              // H-08: Unexpected INTERNAL_ERROR during final placement may follow a committed order.
              if (
                ev.code === 'PLACE_ORDER_AMBIGUOUS' ||
                (isFinalPlacement && ev.code === 'INTERNAL_ERROR')
              ) {
                sawAmbiguousError = true;
              } else {
                sawKnownSafeError = true;
              }
            }
          },
        });

        if (myEpoch !== epochRef.current || activeUserIdRef.current !== myUserId) return;

        if (type === 'reject_preview' && !sawKnownSafeError && !sawAmbiguousError) {
          pendingPreviewRef.current = null;
          setPendingPreviewState(null);
          setInvalidReason(null);
          setInvalidMessage(null);
          setIsSheetOpen(false);
          void queryClient.invalidateQueries({ queryKey: ['chat-sessions', profile?.user_id] });
          return;
        }

        if (sawOrderPlaced) {
          void queryClient.invalidateQueries({ queryKey: ['chat-sessions', profile?.user_id] });
          const refreshed = await refreshCart();
          if (myEpoch === epochRef.current && activeUserIdRef.current === myUserId) {
            setPlacedOrder((prev) =>
              prev ? { ...prev, cartVerifiedEmpty: refreshed ? refreshed.is_empty : null } : prev,
            );
          }
          return;
        }

        if (sawExtraApproval) {
          void queryClient.invalidateQueries({ queryKey: ['chat-sessions', profile?.user_id] });
          return;
        }

        if (sawAmbiguousError) {
          const base: UncertainOrderState = {
            code: lastErrorCode || 'PLACE_ORDER_AMBIGUOUS',
            message: isFinalPlacement
              ? "We couldn't verify your order status. To prevent duplicate orders, confirmation is temporarily paused. Check your latest status before trying again."
              : "We couldn't confirm whether your first review step finished. Check your latest status before continuing.",
            conversationId,
            clientRequestId: requestId,
            checking: true,
            matchingOrder: null,
            correlationSource: 'none',
            cartEmpty: null,
            ordersChecked: false,
            cartChecked: false,
            sessionChecked: false,
            errorText: null,
            stageWasFinal: isFinalPlacement,
            previewSnapshot: previewSnap,
          };
          if (myUserId) writeRecoveryHandle(myUserId, base);
          await reconcileWithReads(conversationId, base, previewSnap);
          return;
        }

        if (sawKnownSafeError) {
          clearRecoveryHandle(myUserId);
          if (EXPIRED_ERROR_CODES.has(lastErrorCode)) {
            markInvalid('expired', lastErrorMsg);
          } else if (STALE_ERROR_CODES.has(lastErrorCode)) {
            markInvalid('stale', INVALID_COPY.stale);
            void refreshCart();
          } else if (lastErrorCode === 'CLOSED_RESTAURANT') {
            markInvalid('closed', INVALID_COPY.closed);
            void refreshCart();
          } else if (CONSTRAINT_ERROR_CODES.has(lastErrorCode)) {
            markInvalid('constraint', lastErrorMsg || INVALID_COPY.constraint);
            void refreshCart();
          } else if (lastErrorCode === 'CONFIRMATION_ALREADY_USED') {
            markInvalid('used', INVALID_COPY.used);
            void refreshCart();
          } else if (
            lastErrorCode === 'APPROVAL_MISSING' ||
            lastErrorCode === 'APPROVAL_MISMATCH'
          ) {
            markInvalid('missing', INVALID_COPY.missing);
          } else {
            setActionError({ code: lastErrorCode, message: lastErrorMsg });
          }
          void queryClient.invalidateQueries({ queryKey: ['chat-sessions', profile?.user_id] });
        }
      } catch (err) {
        if (myEpoch !== epochRef.current || activeUserIdRef.current !== myUserId) return;
        const apiErr = err instanceof ApiError ? err : null;
        if (apiErr?.code === 'REQUEST_CANCELLED') return;

        // If order_placed already arrived before a trailing disconnect, preserve confirmed placement.
        if (sawOrderPlaced) {
          void queryClient.invalidateQueries({ queryKey: ['chat-sessions', profile?.user_id] });
          const refreshed = await refreshCart();
          if (myEpoch === epochRef.current && activeUserIdRef.current === myUserId) {
            setPlacedOrder((prev) =>
              prev ? { ...prev, cartVerifiedEmpty: refreshed ? refreshed.is_empty : null } : prev,
            );
          }
          return;
        }

        const code = apiErr?.code ?? 'NETWORK_ERROR';
        const isUncertain =
          code === 'REQUEST_OUTCOME_UNCERTAIN' ||
          code === 'STREAM_INTERRUPTED' ||
          code === 'STREAM_TIMEOUT' ||
          code === 'STREAM_IDLE_TIMEOUT' ||
          code === 'STREAM_TOO_LARGE' ||
          code === 'INVALID_STREAM_RESPONSE' ||
          code === 'NETWORK_ERROR';

        if (isUncertain && type !== 'reject_preview') {
          const base: UncertainOrderState = {
            code,
            message: isFinalPlacement
              ? "We couldn't verify your order status. To prevent duplicate orders, confirmation is temporarily paused. Check your latest status before trying again."
              : "We couldn't confirm whether your first review step finished. Check your latest status before continuing.",
            conversationId,
            clientRequestId: requestId,
            checking: true,
            matchingOrder: null,
            correlationSource: 'none',
            cartEmpty: null,
            ordersChecked: false,
            cartChecked: false,
            sessionChecked: false,
            errorText: null,
            stageWasFinal: isFinalPlacement,
            previewSnapshot: previewSnap,
          };
          if (myUserId) writeRecoveryHandle(myUserId, base);
          await reconcileWithReads(conversationId, base, previewSnap);
          return;
        }
        clearRecoveryHandle(myUserId);
        if (code === 'SESSION_EXPIRED') {
          markInvalid('missing', 'This conversation has expired. Start a new conversation.');
          return;
        }
        setActionError({
          code,
          message: apiErr?.message ?? 'Could not complete that step. Please try again.',
        });
      } finally {
        if (abortRef.current === controller) {
          abortRef.current = null;
          submittingRef.current = false;
          if (myEpoch === epochRef.current && activeUserIdRef.current === myUserId) {
            setIsSubmitting(false);
          }
        }
      }
    },
    [
      applyCartSnapshot,
      conversationId,
      markInvalid,
      profile?.user_id,
      queryClient,
      reconcileWithReads,
      refreshCart,
      token,
      uncertainOutcome,
    ],
  );

  const registerPreviewHandler = useCallback((handler: (() => void) | null) => {
    previewHandlerRef.current = handler;
  }, []);

  const registerApprovalEventListener = useCallback(
    (listener: ((event: AgentEvent) => void) | null) => {
      eventListenerRef.current = listener;
    },
    [],
  );

  const requestPreview = useCallback(() => {
    if (previewHandlerRef.current) {
      previewHandlerRef.current();
      return;
    }
    // M-03: Support "Review order" directly from Preferences, My orders, and Order details.
    if (!token || submittingRef.current || uncertainOutcome) {
      return;
    }
    submittingRef.current = true;
    setIsSubmitting(true);
    setActionError(null);
    const myEpoch = epochRef.current;
    const myUserId = activeUserIdRef.current;
    const controller = new AbortController();
    abortRef.current = controller;
    const requestId = createClientRequestId('prv');
    let sawPreview = false;

    void streamChat({
      token,
      body: {
        conversation_id: conversationId ?? undefined,
        message: 'Preview my order',
        client_request_id: requestId,
      },
      signal: controller.signal,
      onEvent: (ev) => {
        if (myEpoch !== epochRef.current || activeUserIdRef.current !== myUserId) return;
        if (ev.type === 'message_start') {
          setConversationId(ev.conversation_id);
        } else if (ev.type === 'cart_updated') {
          applyCartSnapshot(ev.cart, myUserId ?? undefined);
        } else if (ev.type === 'order_preview') {
          sawPreview = true;
          applyOrderPreviewEvent(ev, { openSheet: true });
        } else if (ev.type === 'error') {
          setActionError({ code: ev.code, message: ev.message });
          setIsSheetOpen(true);
        }
      },
    })
      .then(() => {
        if (myEpoch !== epochRef.current || activeUserIdRef.current !== myUserId) return;
        if (sawPreview) {
          void queryClient.invalidateQueries({ queryKey: ['chat-sessions', profile?.user_id] });
        }
      })
      .catch((err) => {
        if (myEpoch !== epochRef.current || activeUserIdRef.current !== myUserId) return;
        const apiErr = err instanceof ApiError ? err : null;
        if (apiErr?.code === 'REQUEST_CANCELLED') return;
        setActionError({
          code: apiErr?.code ?? 'PREVIEW_FAILED',
          message: apiErr?.message ?? 'Could not build an order preview right now.',
        });
        setIsSheetOpen(true);
      })
      .finally(() => {
        if (abortRef.current === controller) {
          abortRef.current = null;
          submittingRef.current = false;
          if (myEpoch === epochRef.current && activeUserIdRef.current === myUserId) {
            setIsSubmitting(false);
          }
        }
      });
  }, [
    applyCartSnapshot,
    applyOrderPreviewEvent,
    conversationId,
    profile?.user_id,
    queryClient,
    token,
    uncertainOutcome,
  ]);

  const value = useMemo<CheckoutContextValue>(
    () => ({
      conversationId,
      pendingPreview,
      placedOrder,
      invalidReason,
      invalidMessage,
      uncertainOutcome,
      isSheetOpen,
      isSubmitting,
      actionError,
      stageEnteredAtMs,
      isPreviewFreshForCart,
      setActiveConversationId: setConversationId,
      setPendingPreview,
      applyOrderPreviewEvent,
      applyExtraApprovalEvent,
      applyOrderPlacedEvent,
      openSheet: () => setIsSheetOpen(true),
      closeSheet: () => setIsSheetOpen(false),
      clearPlacedOrder: () => setPlacedOrder(null),
      clearCheckoutState,
      markPreviewStaleIfMismatched,
      registerPreviewHandler,
      registerApprovalEventListener,
      requestPreview,
      submitApprovalAction,
      reconcileUncertainOutcome,
    }),
    [
      actionError,
      applyExtraApprovalEvent,
      applyOrderPlacedEvent,
      applyOrderPreviewEvent,
      clearCheckoutState,
      conversationId,
      invalidMessage,
      invalidReason,
      isPreviewFreshForCart,
      isSheetOpen,
      isSubmitting,
      markPreviewStaleIfMismatched,
      pendingPreview,
      placedOrder,
      reconcileUncertainOutcome,
      registerApprovalEventListener,
      registerPreviewHandler,
      requestPreview,
      setPendingPreview,
      stageEnteredAtMs,
      submitApprovalAction,
      uncertainOutcome,
    ],
  );

  return <CheckoutContext.Provider value={value}>{children}</CheckoutContext.Provider>;
}

// eslint-disable-next-line react-refresh/only-export-components
export function useCheckout(): CheckoutContextValue {
  const ctx = useContext(CheckoutContext);
  if (!ctx) throw new Error('useCheckout must be used within CheckoutProvider.');
  return ctx;
}
