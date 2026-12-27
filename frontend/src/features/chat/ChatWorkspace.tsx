import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate, useOutletContext, useParams } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle,
  ArrowDown,
  HelpCircle,
  Loader2,
  RefreshCw,
  ShieldCheck,
  X,
  Volume2,
  VolumeX,
} from 'lucide-react';
import { ErrorPresentationCard } from '../../components/feedback/ErrorPresentationCard';
import { useToast } from '../../components/feedback/ToastProvider';
import { TwiggyLogoMark } from '../../components/brand/TwiggyBrand';
import { Button } from '../../components/ui/Button';
import { ErrorBanner, Skeleton } from '../../components/ui/Display';
import { getChatMessagesApi, getChatSessionDetailApi, streamChat } from '../../lib/api/chat';
import { ApiError, createClientRequestId } from '../../lib/api/client';
import {
  presentError,
  type ErrorActionKind,
  type ErrorMetaInput,
} from '../../lib/errors/errorPresentation';
import { formatInr } from '../../lib/formatting';
import type {
  AgentEvent,
  ChatMessageItem,
  PendingPreviewSummary,
  RecommendationAction,
  ToolStructuredData,
} from '../../types/api';
import { VoiceInput } from '../bonus/VoiceInput';
import { speechLocales, type SpeechLocale } from '../bonus/speech';
import { useReadAloud } from '../bonus/useReadAloud';
import { useAuth } from '../auth/AuthContext';
import { useCart } from '../cart/CartContext';
import { useCheckout } from '../checkout/CheckoutContext';
import { MAX_MESSAGE_LENGTH, MessageComposer } from './MessageComposer';
import { RecommendationList } from './FoodRecommendations';
import { ToolActivityDisclosure, type ToolActivityItem } from './ToolActivityDisclosure';
import { WelcomeWorkspace } from './WelcomeWorkspace';

interface OutletContextValue {
  openCartDrawer?: () => void;
  onRecoveryBlockChange?: (blocked: boolean) => void;
  onStreamingChange?: (streaming: boolean) => void;
}

interface ChatTurnMessage {
  id: string;
  role: 'user' | 'assistant' | 'system_notice';
  content: string;
  displayText?: string | null;
  displaySummary?: string | null;
  status?: 'sending' | 'streaming' | 'done' | 'error' | 'stopped';
  tools?: ToolActivityItem[];
  recommendations?: ToolStructuredData[];
  errorMeta?: ErrorMetaInput | null;
  unresolvedErrors?: ErrorMetaInput[];
  clarification?: { question: string; reason: string; candidateIds: string[] };
  previewNotice?: {
    previewRef?: string;
    total: string;
    restaurantName: string;
    etaMinutes?: number;
  };
  orderNotice?: {
    orderId: string;
    restaurantName?: string;
    total?: string;
    status?: string;
  };
  errorMessage?: string;
  isHistorical?: boolean;
}

interface RetryableTurn {
  card?: RecommendationAction;
  message: string;
  displayText?: string | null;
  conversationId: string | null;
  clientRequestId: string;
}

function isSafeRecommendation(value: unknown): value is ToolStructuredData {
  if (!value || typeof value !== 'object') return false;
  const rec = value as Record<string, unknown>;
  if (rec.kind === 'search_results') {
    return Array.isArray(rec.restaurants) && typeof rec.total === 'number';
  }
  if (rec.kind === 'menu_results') {
    return Boolean(
      rec.restaurant && typeof rec.restaurant === 'object' && Array.isArray(rec.items),
    );
  }
  return false;
}

function isSafeToolEntry(value: unknown): value is ToolActivityItem {
  if (!value || typeof value !== 'object') return false;
  const row = value as Record<string, unknown>;
  return (
    typeof row.tool_call_id === 'string' &&
    typeof row.tool_name === 'string' &&
    (row.status === 'success' || row.status === 'error')
  );
}

function mapStoredMessage(item: ChatMessageItem): ChatTurnMessage {
  const payload =
    item.structured_payload && typeof item.structured_payload === 'object'
      ? item.structured_payload
      : null;

  const recommendations = Array.isArray(payload?.recommendations)
    ? payload.recommendations.filter(isSafeRecommendation).slice(0, 4)
    : undefined;

  const tools = Array.isArray(payload?.tool_activity)
    ? payload.tool_activity
        .filter(isSafeToolEntry)
        .slice(0, 10)
        .map((row) => {
          const raw = row as unknown as Record<string, unknown>;
          return {
            toolCallId: String(raw.tool_call_id),
            toolName: String(raw.tool_name),
            status: raw.status === 'error' ? ('error' as const) : ('success' as const),
            latencyMs: typeof raw.latency_ms === 'number' ? raw.latency_ms : undefined,
            sanitizedArgs:
              raw.sanitized_args && typeof raw.sanitized_args === 'object'
                ? (raw.sanitized_args as Record<string, unknown>)
                : undefined,
            sanitizedSummary:
              raw.sanitized_summary && typeof raw.sanitized_summary === 'object'
                ? (raw.sanitized_summary as Record<string, unknown>)
                : undefined,
            errorCode: typeof raw.error_code === 'string' ? raw.error_code : undefined,
            errorMessage: typeof raw.error_message === 'string' ? raw.error_message : undefined,
            truncated: Boolean(raw.truncated),
          };
        })
    : undefined;

  const parseErrorMeta = (raw: Record<string, unknown> | null): ErrorMetaInput | null =>
    raw && typeof raw.code === 'string'
      ? {
          code: raw.code,
          message: typeof raw.message === 'string' ? raw.message : null,
          toolName: typeof raw.tool_name === 'string' ? raw.tool_name : null,
          details:
            raw.details && typeof raw.details === 'object'
              ? (raw.details as Record<string, unknown>)
              : null,
          isHistorical: true,
        }
      : null;

  const rawErr =
    payload?.error_meta && typeof payload.error_meta === 'object'
      ? (payload.error_meta as Record<string, unknown>)
      : null;
  const errorMeta = parseErrorMeta(rawErr);

  const unresolvedErrors: ErrorMetaInput[] = Array.isArray(payload?.unresolved_errors)
    ? payload.unresolved_errors
        .filter((e): e is Record<string, unknown> => Boolean(e) && typeof e === 'object')
        .map((e) => parseErrorMeta(e))
        .filter((e): e is ErrorMetaInput => e !== null)
    : errorMeta
      ? [errorMeta]
      : [];

  const summary =
    typeof payload?.conversational_summary === 'string' && payload.conversational_summary.trim()
      ? payload.conversational_summary.trim()
      : null;

  const syntheticActionLabels: Record<string, string> = {
    '[action:confirm_order]': 'Confirmed order preview',
    '[action:confirm_high_value]': 'Confirmed high-value order',
    '[action:reject_preview]': 'Cancelled order preview',
  };
  const userDisplayText =
    item.role === 'user'
      ? typeof payload?.display_text === 'string' && payload.display_text.trim()
        ? payload.display_text.trim()
        : (syntheticActionLabels[item.content.trim()] ?? null)
      : null;

  const rawPreview =
    payload?.order_preview && typeof payload.order_preview === 'object'
      ? (payload.order_preview as Record<string, unknown>)
      : null;
  const rawPreviewRefObj =
    rawPreview?.preview && typeof rawPreview.preview === 'object'
      ? (rawPreview.preview as Record<string, unknown>)
      : null;
  const previewNotice =
    rawPreview &&
    typeof rawPreview.total === 'string' &&
    typeof rawPreview.restaurant_name === 'string'
      ? {
          previewRef:
            typeof rawPreviewRefObj?.preview_ref === 'string'
              ? rawPreviewRefObj.preview_ref
              : undefined,
          total: rawPreview.total,
          restaurantName: rawPreview.restaurant_name,
          etaMinutes:
            typeof rawPreview.estimated_eta_minutes === 'number'
              ? rawPreview.estimated_eta_minutes
              : undefined,
        }
      : undefined;

  const rawPlaced =
    payload?.placed_order && typeof payload.placed_order === 'object'
      ? (payload.placed_order as Record<string, unknown>)
      : null;
  const rawTracked =
    payload?.tracked_order && typeof payload.tracked_order === 'object'
      ? (payload.tracked_order as Record<string, unknown>)
      : null;
  const rawCancelled =
    payload?.cancelled_order && typeof payload.cancelled_order === 'object'
      ? (payload.cancelled_order as Record<string, unknown>)
      : null;
  const orderNotice =
    rawPlaced && typeof rawPlaced.order_id === 'string'
      ? {
          orderId: rawPlaced.order_id,
          restaurantName:
            typeof rawPlaced.restaurant_name === 'string' ? rawPlaced.restaurant_name : undefined,
          total: typeof rawPlaced.total === 'string' ? rawPlaced.total : undefined,
          status: typeof rawPlaced.status === 'string' ? rawPlaced.status : 'PLACED',
        }
      : rawTracked && typeof rawTracked.order_id === 'string'
        ? {
            orderId: rawTracked.order_id,
            restaurantName:
              typeof rawTracked.restaurant_name === 'string'
                ? rawTracked.restaurant_name
                : undefined,
            status: typeof rawTracked.status === 'string' ? rawTracked.status : undefined,
          }
        : rawCancelled && typeof rawCancelled.order_id === 'string'
          ? {
              orderId: rawCancelled.order_id,
              restaurantName:
                typeof rawCancelled.restaurant_name === 'string'
                  ? rawCancelled.restaurant_name
                  : undefined,
              status: 'CANCELLED',
            }
          : undefined;

  return {
    id: `hist-${item.seq}`,
    role: item.role,
    content: item.content,
    displayText: userDisplayText,
    displaySummary: summary,
    status: 'done',
    tools: tools && tools.length > 0 ? tools : undefined,
    recommendations: recommendations && recommendations.length > 0 ? recommendations : undefined,
    errorMeta:
      unresolvedErrors.length > 0 ? unresolvedErrors[unresolvedErrors.length - 1]! : errorMeta,
    unresolvedErrors: unresolvedErrors.length > 0 ? unresolvedErrors : undefined,
    previewNotice,
    orderNotice,
    isHistorical: true,
  };
}

function getMessageErrors(msg: ChatTurnMessage): ErrorMetaInput[] {
  if (msg.unresolvedErrors && msg.unresolvedErrors.length > 0) return msg.unresolvedErrors;
  return msg.errorMeta ? [msg.errorMeta] : [];
}

function hasWriteTool(tools?: ToolActivityItem[]): boolean {
  if (!tools) return false;
  return tools.some((t) => ['add_to_cart', 'place_order', 'cancel_order'].includes(t.toolName));
}

function stripDeterministicVerificationTail(content: string, isStreaming: boolean): string {
  const marker = '\n\nVerified options:';
  const markerIdx = content.indexOf(marker);
  if (markerIdx >= 0) return content.slice(0, markerIdx).trim();
  if (isStreaming) {
    // Hold back partial chunks of the deterministic "\n\nVerified options:" suffix while streaming.
    for (let k = marker.length - 1; k >= 3; k--) {
      if (content.endsWith(marker.slice(0, k))) {
        return content.slice(0, content.length - k).trimEnd();
      }
    }
  }
  return content;
}

function getPreferredSummary(msg: ChatTurnMessage): string | null {
  if (msg.displaySummary) return msg.displaySummary;
  const recs = msg.recommendations ?? [];
  const isStreaming = msg.status === 'streaming';
  const hasReplacementCards = recs.length > 0;
  // Strip deterministic verification tail only when replacement cards exist (or mid-stream).
  const cleaned =
    hasReplacementCards || isStreaming
      ? stripDeterministicVerificationTail(msg.content, isStreaming)
      : msg.content;
  const cleanedTrimmed = cleaned.trim();
  const isRawSearchDump =
    hasReplacementCards &&
    cleanedTrimmed.startsWith('Found ') &&
    (cleanedTrimmed.includes('| ₹') || (isStreaming && cleanedTrimmed.includes('matching option')));

  // Preserve usable assistant prose (e.g. a comparison across two menu calls) before card summary.
  if (cleanedTrimmed && !isRawSearchDump && !(isStreaming && /^Found\s*$/.test(cleanedTrimmed))) {
    return cleaned;
  }
  // Pick the LATEST non-empty recommendation summary only when no usable assistant prose remains.
  for (let i = recs.length - 1; i >= 0; i--) {
    const candidate = recs[i]?.summary_text;
    if (candidate) return candidate;
  }
  if (isRawSearchDump) {
    return 'Here are matching options based on your preferences.';
  }
  if (isStreaming && /^Found\s*$/.test(cleanedTrimmed)) {
    return null;
  }
  if (hasReplacementCards) {
    return cleaned || 'Here are matching options based on your preferences.';
  }
  return cleaned || null;
}

function shouldHideRawVerificationDump(msg: ChatTurnMessage): boolean {
  if (!msg.recommendations || msg.recommendations.length === 0) return false;
  return (
    msg.content.includes('Verified options:') ||
    (msg.content.startsWith('Found ') && msg.content.includes('| ₹'))
  );
}

export function ChatWorkspace({
  composerValue,
  onComposerChange,
  resetSignal,
}: {
  composerValue: string;
  onComposerChange: (next: string) => void;
  resetSignal: number;
}) {
  const { conversationId: routeConversationId } = useParams<{ conversationId?: string }>();
  const navigate = useNavigate();
  const outletCtx = useOutletContext<OutletContextValue | undefined>();
  const queryClient = useQueryClient();
  const { token, profile } = useAuth();
  const [speechLocale, setSpeechLocale] = useState<SpeechLocale>('en-IN');
  const { cart, applyCartSnapshot, refreshCart, lastCartActivity, dismissCartActivity } = useCart();
  const {
    pendingPreview,
    isPreviewFreshForCart,
    uncertainOutcome,
    setActiveConversationId: setCheckoutConvId,
    setPendingPreview,
    applyOrderPreviewEvent,
    applyExtraApprovalEvent,
    applyOrderPlacedEvent,
    openSheet: openCheckoutSheet,
    registerPreviewHandler,
    registerApprovalEventListener,
  } = useCheckout();
  const { notify } = useToast();

  const [activeConversationId, setActiveConversationId] = useState<string | null>(
    routeConversationId ?? null,
  );
  const [messages, setMessages] = useState<ChatTurnMessage[]>([]);
  const [isStreaming, setIsStreaming] = useState(false);
  const [liveStatus, setLiveStatus] = useState('');
  const [loadingSession, setLoadingSession] = useState(false);
  const [sessionError, setSessionError] = useState<string | null>(null);
  const [sessionExpired, setSessionExpired] = useState(false);
  const [hasOlderMessages, setHasOlderMessages] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [oldestOffset, setOldestOffset] = useState(0);
  const [retryableTurn, setRetryableTurn] = useState<RetryableTurn | null>(null);
  const [recoveryNotice, setRecoveryNotice] = useState<string | null>(null);
  const [reconciliationRequired, setReconciliationRequired] = useState(false);
  const [reconciling, setReconciling] = useState(false);
  const [showJumpToLatest, setShowJumpToLatest] = useState(false);

  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const msgNodeRefs = useRef<Map<string, HTMLDivElement>>(new Map());
  const scrolledRecIdsRef = useRef<Set<string>>(new Set());
  const userPinnedUpRef = useRef(false);
  const abortRef = useRef<AbortController | null>(null);
  const sendingRef = useRef(false);
  const streamTextBufferRef = useRef<{ msgId: string; pending: string } | null>(null);
  const rafIdRef = useRef<number | null>(null);
  const activeRouteCreatedRef = useRef<string | null>(null);
  const conversationEpochRef = useRef(0);
  const streamEpochRef = useRef(0);
  const lastResetRef = useRef(resetSignal);

  const flushBufferedText = useCallback(() => {
    rafIdRef.current = null;
    const buf = streamTextBufferRef.current;
    if (!buf || !buf.pending) return;
    const { msgId, pending } = buf;
    buf.pending = '';
    setMessages((prev) =>
      prev.map((m) => (m.id === msgId ? { ...m, content: m.content + pending } : m)),
    );
  }, []);

  const clearPendingTextBuffer = useCallback(() => {
    streamTextBufferRef.current = null;
    if (rafIdRef.current !== null) {
      if (typeof window.cancelAnimationFrame === 'function') {
        window.cancelAnimationFrame(rafIdRef.current);
      } else {
        window.clearTimeout(rafIdRef.current);
      }
      rafIdRef.current = null;
    }
  }, []);

  const scheduleTextFlush = useCallback(
    (msgId: string, chunk: string) => {
      if (!streamTextBufferRef.current || streamTextBufferRef.current.msgId !== msgId) {
        flushBufferedText();
        streamTextBufferRef.current = { msgId, pending: chunk };
      } else {
        streamTextBufferRef.current.pending += chunk;
      }
      if (rafIdRef.current === null) {
        if (typeof window.requestAnimationFrame === 'function') {
          rafIdRef.current = window.requestAnimationFrame(flushBufferedText);
        } else {
          rafIdRef.current = window.setTimeout(flushBufferedText, 0);
        }
      }
    },
    [flushBufferedText],
  );

  const invalidateActiveStream = useCallback(() => {
    streamEpochRef.current += 1;
    clearPendingTextBuffer();
    abortRef.current?.abort();
    abortRef.current = null;
    sendingRef.current = false;
    setIsStreaming(false);
  }, [clearPendingTextBuffer]);

  useEffect(() => {
    return () => {
      streamEpochRef.current += 1;
      conversationEpochRef.current += 1;
      abortRef.current?.abort();
      clearPendingTextBuffer();
    };
  }, [clearPendingTextBuffer]);

  // Keep shared CheckoutContext and AppShell informed of active conversation and recovery locks.
  useEffect(() => {
    setCheckoutConvId(activeConversationId);
  }, [activeConversationId, setCheckoutConvId]);

  const onRecoveryBlockChange = outletCtx?.onRecoveryBlockChange;
  const onStreamingChange = outletCtx?.onStreamingChange;

  useEffect(() => {
    onRecoveryBlockChange?.(reconciliationRequired);
    return () => onRecoveryBlockChange?.(false);
  }, [onRecoveryBlockChange, reconciliationRequired]);

  useEffect(() => {
    onStreamingChange?.(isStreaming);
    return () => onStreamingChange?.(false);
  }, [onStreamingChange, isStreaming]);

  // Respond to explicit "New conversation" or logout cleanup without clearing server cart.
  useEffect(() => {
    if (lastResetRef.current === resetSignal) return;
    lastResetRef.current = resetSignal;
    conversationEpochRef.current += 1;
    invalidateActiveStream();
    activeRouteCreatedRef.current = null;
    scrolledRecIdsRef.current.clear();
    setActiveConversationId(null);
    setMessages([]);
    setLoadingSession(false);
    setSessionError(null);
    setSessionExpired(false);
    setPendingPreview(null);
    setRetryableTurn(null);
    setRecoveryNotice(null);
    setReconciliationRequired(false);
    setHasOlderMessages(false);
    setLoadingOlder(false);
    setOldestOffset(0);
    userPinnedUpRef.current = false;
    setShowJumpToLatest(false);
  }, [invalidateActiveStream, resetSignal, setPendingPreview]);

  const loadSessionDetail = useCallback(
    async (
      convId: string,
      signal?: AbortSignal,
      options?: { silentOnError?: boolean; epoch?: number },
    ): Promise<boolean> => {
      if (!token) return false;
      const myEpoch = options?.epoch ?? conversationEpochRef.current;
      if (!options?.silentOnError) {
        setLoadingSession(true);
        setSessionError(null);
        setSessionExpired(false);
      }
      try {
        const detail = await getChatSessionDetailApi(
          token,
          convId,
          { messagesLimit: 50, messagesOffset: 0 },
          signal,
        );
        if (signal?.aborted || myEpoch !== conversationEpochRef.current) return false;
        let restoredMessages = detail.messages ?? [];
        if (detail.messages_total > restoredMessages.length) {
          const tailStart = Math.max(0, detail.messages_total - 50);
          const tail = await getChatMessagesApi(
            token,
            convId,
            { limit: 50, offset: tailStart },
            signal,
          );
          if (signal?.aborted || myEpoch !== conversationEpochRef.current) return false;
          restoredMessages = tail.messages ?? [];
          setHasOlderMessages(tailStart > 0);
          setOldestOffset(tailStart);
        } else {
          setHasOlderMessages(Boolean(detail.messages_has_more));
          setOldestOffset(restoredMessages.length);
        }
        setActiveConversationId(detail.conversation_id);
        setMessages(restoredMessages.map(mapStoredMessage));

        // Merge saved UI-safe order_preview details strictly by preview_ref (never auto-open).
        let mergedPreview: PendingPreviewSummary | null = detail.pending_preview ?? null;
        if (mergedPreview) {
          for (let i = restoredMessages.length - 1; i >= 0; i--) {
            const sp = restoredMessages[i]?.structured_payload;
            const rawPrev =
              sp &&
              typeof sp === 'object' &&
              sp.order_preview &&
              typeof sp.order_preview === 'object'
                ? (sp.order_preview as Record<string, unknown>)
                : null;
            const refObj =
              rawPrev?.preview && typeof rawPrev.preview === 'object'
                ? (rawPrev.preview as Record<string, unknown>)
                : null;
            if (refObj?.preview_ref === mergedPreview.preview_ref && rawPrev) {
              mergedPreview = {
                ...mergedPreview,
                restaurant_name:
                  typeof rawPrev.restaurant_name === 'string'
                    ? rawPrev.restaurant_name
                    : mergedPreview.restaurant_name,
                items: Array.isArray(rawPrev.items)
                  ? (rawPrev.items as PendingPreviewSummary['items'])
                  : undefined,
                subtotal: typeof rawPrev.subtotal === 'string' ? rawPrev.subtotal : undefined,
                delivery_fee:
                  typeof rawPrev.delivery_fee === 'string' ? rawPrev.delivery_fee : undefined,
                platform_fee:
                  typeof rawPrev.platform_fee === 'string' ? rawPrev.platform_fee : undefined,
                tax: typeof rawPrev.tax === 'string' ? rawPrev.tax : undefined,
                city: typeof rawPrev.city === 'string' ? rawPrev.city : null,
                uses_city_fallback:
                  typeof rawPrev.uses_city_fallback === 'boolean'
                    ? rawPrev.uses_city_fallback
                    : null,
                estimated_eta_minutes:
                  typeof rawPrev.estimated_eta_minutes === 'number'
                    ? rawPrev.estimated_eta_minutes
                    : null,
                effective_budget:
                  typeof rawPrev.effective_budget === 'string' ? rawPrev.effective_budget : null,
                remaining_budget:
                  typeof rawPrev.remaining_budget === 'string' ? rawPrev.remaining_budget : null,
                effective_diet:
                  typeof rawPrev.effective_diet === 'string' ? rawPrev.effective_diet : null,
                excluded_allergens: Array.isArray(rawPrev.excluded_allergens)
                  ? (rawPrev.excluded_allergens as string[])
                  : null,
                special_instructions:
                  typeof rawPrev.special_instructions === 'string'
                    ? rawPrev.special_instructions
                    : null,
                approval_instructions:
                  typeof rawPrev.approval_instructions === 'string'
                    ? rawPrev.approval_instructions
                    : null,
              };
              break;
            }
          }
        }
        setPendingPreview(mergedPreview, { openSheet: false });
        setRetryableTurn(null);
        return true;
      } catch (err) {
        if (signal?.aborted || myEpoch !== conversationEpochRef.current) return false;
        if (err instanceof ApiError && err.code === 'REQUEST_CANCELLED') return false;
        if (options?.silentOnError) return false;
        if (err instanceof ApiError && err.status === 410) {
          setSessionExpired(true);
          setSessionError('This conversation has expired. Start a new conversation to continue.');
          return false;
        }
        setSessionError(
          err instanceof ApiError ? err.message : 'Unable to load this conversation right now.',
        );
        return false;
      } finally {
        if (
          !signal?.aborted &&
          myEpoch === conversationEpochRef.current &&
          !options?.silentOnError
        ) {
          setLoadingSession(false);
        }
      }
    },
    [setPendingPreview, token],
  );

  // Restore conversation on external route changes; skip exactly once for self-navigation from message_start.
  useEffect(() => {
    if (!routeConversationId) {
      conversationEpochRef.current += 1;
      invalidateActiveStream();
      activeRouteCreatedRef.current = null;
      scrolledRecIdsRef.current.clear();
      setActiveConversationId(null);
      setMessages([]);
      setLoadingSession(false);
      setSessionError(null);
      setSessionExpired(false);
      setPendingPreview(null);
      setRetryableTurn(null);
      setRecoveryNotice(null);
      setReconciliationRequired(false);
      setHasOlderMessages(false);
      setLoadingOlder(false);
      setOldestOffset(0);
      return;
    }
    if (activeRouteCreatedRef.current === routeConversationId) {
      activeRouteCreatedRef.current = null;
      return;
    }
    conversationEpochRef.current += 1;
    const myEpoch = conversationEpochRef.current;
    invalidateActiveStream();
    scrolledRecIdsRef.current.clear();
    setRetryableTurn(null);
    setRecoveryNotice(null);
    setReconciliationRequired(false);
    setLoadingOlder(false);
    const controller = new AbortController();
    void loadSessionDetail(routeConversationId, controller.signal, { epoch: myEpoch });
    return () => controller.abort();
  }, [invalidateActiveStream, routeConversationId, loadSessionDetail, setPendingPreview]);

  const handleLoadOlder = async () => {
    if (!token || !activeConversationId || loadingOlder || !hasOlderMessages) return;
    const myEpoch = conversationEpochRef.current;
    setLoadingOlder(true);
    try {
      const nextOffset = Math.max(0, oldestOffset - 50);
      const count = oldestOffset - nextOffset;
      const page = await getChatMessagesApi(token, activeConversationId, {
        limit: count > 0 ? count : 50,
        offset: nextOffset,
      });
      if (myEpoch !== conversationEpochRef.current) return;
      setMessages((prev) => [...page.messages.map(mapStoredMessage), ...prev]);
      setOldestOffset(nextOffset);
      setHasOlderMessages(nextOffset > 0);
    } catch {
      if (myEpoch !== conversationEpochRef.current) return;
      setRecoveryNotice('Could not load earlier messages right now. Please try again.');
    } finally {
      if (myEpoch === conversationEpochRef.current) {
        setLoadingOlder(false);
      }
    }
  };

  // Track scroll position cleanly so reading older messages isn't hijacked by streaming.
  useEffect(() => {
    const onScroll = () => {
      const distanceFromBottom =
        document.documentElement.scrollHeight - window.scrollY - window.innerHeight;
      const pinnedUp = distanceFromBottom > 160;
      userPinnedUpRef.current = pinnedUp;
      setShowJumpToLatest(pinnedUp && messages.length > 0);
    };
    window.addEventListener('scroll', onScroll, { passive: true });
    return () => window.removeEventListener('scroll', onScroll);
  }, [messages.length]);

  // Smart scroll: reveal the start of new recommendation turns (summary + first card)
  // rather than jumping past them to the bottom; keep ordinary replies scrolled cleanly.
  useEffect(() => {
    if (messages.length === 0 || userPinnedUpRef.current) return;
    const last = messages[messages.length - 1];
    if (!last) return;
    if (
      last.role === 'assistant' &&
      !last.isHistorical &&
      last.recommendations &&
      last.recommendations.length > 0
    ) {
      if (!scrolledRecIdsRef.current.has(last.id)) {
        scrolledRecIdsRef.current.add(last.id);
        const node = msgNodeRefs.current.get(last.id);
        node?.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
      }
      return;
    }
    bottomRef.current?.scrollIntoView?.({ behavior: 'auto', block: 'end' });
  }, [messages]);

  const jumpToLatest = () => {
    userPinnedUpRef.current = false;
    setShowJumpToLatest(false);
    bottomRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'end' });
  };

  const reconcileAfterUncertainty = useCallback(
    async (convId: string | null, myConvEpoch: number): Promise<boolean> => {
      setReconciling(true);
      try {
        const cartSnap = await refreshCart();
        const cartOk = cartSnap !== null;
        let sessionOk = true;
        if (convId && token && myConvEpoch === conversationEpochRef.current) {
          await queryClient.invalidateQueries({ queryKey: ['chat-sessions', profile?.user_id] });
          sessionOk = await loadSessionDetail(convId, undefined, {
            silentOnError: true,
            epoch: myConvEpoch,
          });
        }
        const ok = cartOk && sessionOk;
        if (myConvEpoch === conversationEpochRef.current) {
          setReconciliationRequired(!ok);
          if (ok) {
            setRecoveryNotice(
              'Completion could not be confirmed earlier. We checked your latest cart and conversation — review them before sending again.',
            );
          } else {
            setRecoveryNotice(
              'We could not refresh your latest cart and conversation yet. Actions stay paused until both checks succeed.',
            );
          }
        }
        return ok;
      } finally {
        if (myConvEpoch === conversationEpochRef.current) {
          setReconciling(false);
        }
      }
    },
    [loadSessionDetail, profile?.user_id, queryClient, refreshCart, token],
  );

  const routeTargetId = routeConversationId ?? null;
  const routeConversationReady =
    !loadingSession &&
    !sessionError &&
    !sessionExpired &&
    !reconciliationRequired &&
    !uncertainOutcome &&
    activeConversationId === routeTargetId;

  const sendMessage = useCallback(
    async (
      rawText: string,
      options?: {
        reuseRequestId?: string;
        isRetry?: boolean;
        displayText?: string;
        card?: RecommendationAction;
      },
    ) => {
      const text = rawText.trim();
      const displayText = options?.displayText?.trim().slice(0, 500) || undefined;
      if (
        !text ||
        rawText.length > MAX_MESSAGE_LENGTH ||
        !token ||
        sendingRef.current ||
        isStreaming ||
        !routeConversationReady
      ) {
        return;
      }

      sendingRef.current = true;
      const myStreamEpoch = ++streamEpochRef.current;
      const myConvEpoch = conversationEpochRef.current;
      const myUserId = profile?.user_id;
      const isCurrentStream = () => myStreamEpoch === streamEpochRef.current;

      setIsStreaming(true);
      setLiveStatus('Genie is responding…');
      setRecoveryNotice(null);
      setRetryableTurn(null);
      userPinnedUpRef.current = false;

      const clientRequestId = options?.reuseRequestId ?? createClientRequestId('msg');
      const targetConvId = activeConversationId;
      const userMsgId = `u-${clientRequestId}`;
      const assistantMsgId = `a-${clientRequestId}`;

      if (!options?.isRetry) {
        onComposerChange('');
        setMessages((prev) => [
          ...prev,
          {
            id: userMsgId,
            role: 'user',
            content: text,
            displayText: displayText ?? null,
            status: 'sending',
          },
          {
            id: assistantMsgId,
            role: 'assistant',
            content: '',
            status: 'streaming',
            tools: [],
            recommendations: [],
          },
        ]);
      } else {
        setMessages((prev) => [
          ...prev.filter((m) => m.id !== assistantMsgId),
          {
            id: assistantMsgId,
            role: 'assistant',
            content: '',
            status: 'streaming',
            tools: [],
            recommendations: [],
          },
        ]);
      }

      const controller = new AbortController();
      abortRef.current = controller;
      let resolvedConvId: string | null = targetConvId;
      let sawStreamError = false;
      let sawPostWriteUncertainError = false;
      let observedTools: ToolActivityItem[] = [];

      const handleEvent = (ev: AgentEvent) => {
        if (!isCurrentStream()) return;
        if (ev.type === 'message_start') {
          resolvedConvId = ev.conversation_id;
          setActiveConversationId(ev.conversation_id);
          setMessages((prev) =>
            prev.map((m) => (m.id === userMsgId ? { ...m, status: 'done' } : m)),
          );
          if (ev.is_new_conversation) {
            activeRouteCreatedRef.current = ev.conversation_id;
            navigate(`/c/${ev.conversation_id}`, { replace: true });
          }
          return;
        }
        if (ev.type === 'text_delta') {
          scheduleTextFlush(assistantMsgId, ev.text);
          return;
        }
        if (ev.type === 'tool_call_start') {
          const started: ToolActivityItem = {
            toolCallId: ev.tool_call_id,
            toolName: ev.tool_name,
            status: 'running',
            sanitizedArgs: ev.sanitized_args,
          };
          observedTools = [...observedTools, started];
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantMsgId ? { ...m, tools: [...(m.tools ?? []), started] } : m,
            ),
          );
          return;
        }
        if (ev.type === 'tool_call_result') {
          observedTools = observedTools.map((t) =>
            t.toolCallId === ev.tool_call_id
              ? {
                  ...t,
                  status: 'success',
                  latencyMs: ev.latency_ms,
                  sanitizedSummary: ev.sanitized_summary,
                  truncated: ev.truncated,
                }
              : t,
          );
          setMessages((prev) =>
            prev.map((m) => {
              if (m.id !== assistantMsgId) return m;
              const nextTools = (m.tools ?? []).map((t) =>
                t.toolCallId === ev.tool_call_id
                  ? {
                      ...t,
                      status: 'success' as const,
                      latencyMs: ev.latency_ms,
                      sanitizedSummary: ev.sanitized_summary,
                      truncated: ev.truncated,
                    }
                  : t,
              );
              const result = ev.structured_data;
              const priorRecs = m.recommendations ?? [];
              const nextRecs = result
                ? [
                    ...(result.kind === 'search_results'
                      ? priorRecs.filter((entry) => entry.kind !== 'search_results')
                      : priorRecs),
                    result,
                  ]
                : m.recommendations;
              // Clear only the resolved tool's error so unrelated tool failures stay visible.
              const prevErrors = getMessageErrors(m);
              const nextErrors = prevErrors.filter((e) => e.toolName !== ev.tool_name);
              const nextLast = nextErrors.length > 0 ? nextErrors[nextErrors.length - 1]! : null;
              const sumObj = ev.sanitized_summary as Record<string, unknown> | undefined;
              const liveOrderNotice =
                ev.tool_name === 'track_order' && typeof sumObj?.order_id === 'string'
                  ? {
                      orderId: sumObj.order_id,
                      restaurantName:
                        typeof sumObj.restaurant_name === 'string'
                          ? sumObj.restaurant_name
                          : undefined,
                      status: typeof sumObj.status === 'string' ? sumObj.status : undefined,
                    }
                  : m.orderNotice;
              return {
                ...m,
                tools: nextTools,
                recommendations: nextRecs,
                orderNotice: liveOrderNotice,
                errorMeta: nextLast,
                unresolvedErrors: nextErrors.length > 0 ? nextErrors : undefined,
              };
            }),
          );
          return;
        }
        if (ev.type === 'tool_call_error') {
          observedTools = observedTools.map((t) =>
            t.toolCallId === ev.tool_call_id
              ? {
                  ...t,
                  status: 'error',
                  latencyMs: ev.latency_ms,
                  errorCode: ev.error_code,
                  errorMessage: ev.message,
                  errorDetails: ev.details ?? null,
                }
              : t,
          );
          setMessages((prev) =>
            prev.map((m) => {
              if (m.id !== assistantMsgId) return m;
              const nextTools = (m.tools ?? []).map((t) =>
                t.toolCallId === ev.tool_call_id
                  ? {
                      ...t,
                      status: 'error' as const,
                      latencyMs: ev.latency_ms,
                      errorCode: ev.error_code,
                      errorMessage: ev.message,
                      errorDetails: ev.details ?? null,
                    }
                  : t,
              );
              const newErr: ErrorMetaInput = {
                code: ev.error_code,
                message: ev.message,
                toolName: ev.tool_name,
                details: ev.details ?? null,
                retryable: ev.retryable,
              };
              const nextErrors = [
                ...getMessageErrors(m).filter((e) => e.toolName !== ev.tool_name),
                newErr,
              ];
              return {
                ...m,
                tools: nextTools,
                errorMeta: newErr,
                unresolvedErrors: nextErrors,
              };
            }),
          );
          return;
        }
        if (ev.type === 'cart_updated') {
          applyCartSnapshot(ev.cart, myUserId);
          return;
        }
        if (ev.type === 'clarification_required') {
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantMsgId
                ? {
                    ...m,
                    clarification: {
                      question: ev.clarification.question,
                      reason: ev.clarification.reason,
                      candidateIds: ev.clarification.candidate_ids,
                    },
                  }
                : m,
            ),
          );
          return;
        }
        if (ev.type === 'order_preview') {
          applyOrderPreviewEvent(ev, { openSheet: true });
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantMsgId
                ? {
                    ...m,
                    previewNotice: {
                      previewRef: ev.preview.preview_ref,
                      total: ev.total,
                      restaurantName: ev.restaurant_name,
                      etaMinutes: ev.estimated_eta_minutes,
                    },
                  }
                : m,
            ),
          );
          return;
        }
        if (ev.type === 'extra_approval_required') {
          applyExtraApprovalEvent(ev, { openSheet: true });
          return;
        }
        if (ev.type === 'order_placed') {
          dismissCartActivity();
          applyOrderPlacedEvent(ev, { openSheet: true });
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantMsgId
                ? {
                    ...m,
                    orderNotice: {
                      orderId: ev.order_id,
                      restaurantName: ev.restaurant_name,
                      total: ev.total,
                      status: ev.status,
                    },
                  }
                : m,
            ),
          );
          void queryClient.invalidateQueries({ queryKey: ['chat-sessions', profile?.user_id] });
          void queryClient.invalidateQueries({ queryKey: ['orders', profile?.user_id] });
          void refreshCart();
          return;
        }
        if (ev.type === 'error') {
          sawStreamError = true;
          flushBufferedText();
          if (
            !ev.retryable &&
            (hasWriteTool(observedTools) || /may have committed/i.test(ev.message))
          ) {
            sawPostWriteUncertainError = true;
          }
          setMessages((prev) =>
            prev.map((m) => {
              if (m.id !== assistantMsgId) return m;
              const turnErr: ErrorMetaInput = {
                code: ev.code,
                message: ev.message,
                retryable: ev.retryable && !hasWriteTool(observedTools),
              };
              const nextErrors = [
                ...getMessageErrors(m).filter((e) => e.code !== turnErr.code || e.toolName),
                turnErr,
              ];
              return {
                ...m,
                status: 'error',
                errorMessage: ev.message,
                errorMeta: turnErr,
                unresolvedErrors: nextErrors,
              };
            }),
          );
          if (ev.retryable && !hasWriteTool(observedTools)) {
            setRetryableTurn({
              message: text,
              card: options?.card,
              displayText: displayText ?? null,
              conversationId: resolvedConvId,
              clientRequestId,
            });
          }
          return;
        }
        if (ev.type === 'done') {
          flushBufferedText();
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantMsgId && m.status === 'streaming' ? { ...m, status: 'done' } : m,
            ),
          );
        }
      };

      try {
        await streamChat({
          token,
          body: {
            conversation_id: targetConvId,
            ...(options?.card ? { recommendation_action: options.card } : { message: text }),
            ...(displayText ? { display_text: displayText } : {}),
            client_request_id: clientRequestId,
          },
          signal: controller.signal,
          onEvent: handleEvent,
          onMalformed: () => {
            if (!isCurrentStream()) return;
            setRecoveryNotice(
              'A malformed update was skipped safely. Refreshing your cart if needed.',
            );
          },
        });
        if (!isCurrentStream()) return;
        setLiveStatus('Response complete.');
        void queryClient.invalidateQueries({ queryKey: ['chat-sessions', profile?.user_id] });
        if (sawPostWriteUncertainError) {
          setReconciliationRequired(true);
          setRecoveryNotice(
            'Could not confirm whether every cart update finished. Checking your latest cart and conversation now.',
          );
          await reconcileAfterUncertainty(resolvedConvId, myConvEpoch);
        } else if (!sawStreamError) {
          setRetryableTurn(null);
        }
      } catch (err) {
        if (!isCurrentStream()) return;
        flushBufferedText();
        const apiErr = err instanceof ApiError ? err : null;
        if (apiErr?.code === 'REQUEST_CANCELLED') {
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantMsgId
                ? { ...m, status: 'stopped' }
                : m.id === userMsgId
                  ? { ...m, status: 'done' }
                  : m,
            ),
          );
          setReconciliationRequired(true);
          setRecoveryNotice(
            'Response display stopped. Checking your latest cart and conversation before continuing.',
          );
          await reconcileAfterUncertainty(resolvedConvId, myConvEpoch);
          if (isCurrentStream()) setLiveStatus('Response stopped.');
          return;
        }

        const isUncertain =
          apiErr?.code === 'REQUEST_OUTCOME_UNCERTAIN' ||
          apiErr?.code === 'STREAM_INTERRUPTED' ||
          apiErr?.code === 'STREAM_TIMEOUT' ||
          apiErr?.code === 'STREAM_IDLE_TIMEOUT' ||
          apiErr?.code === 'STREAM_TOO_LARGE' ||
          hasWriteTool(observedTools);

        const friendlyMsg = apiErr?.message ?? 'Unable to reach Genie right now. Please try again.';

        setMessages((prev) =>
          prev.map((m) => {
            if (m.id === assistantMsgId) {
              const netErr: ErrorMetaInput = {
                code: apiErr?.code ?? 'NETWORK_ERROR',
                message: friendlyMsg,
                details: apiErr?.details ?? null,
                retryable: !isUncertain,
              };
              return {
                ...m,
                status: 'error',
                errorMessage: friendlyMsg,
                errorMeta: netErr,
                unresolvedErrors: [netErr],
              };
            }
            return m.id === userMsgId ? { ...m, status: 'done' } : m;
          }),
        );

        if (apiErr?.code === 'SESSION_EXPIRED') {
          setSessionExpired(true);
        }

        if (isUncertain) {
          setRetryableTurn(null);
          setReconciliationRequired(true);
          setRecoveryNotice(
            'Completion could not be confirmed. Checking your latest cart and conversation before continuing.',
          );
          await reconcileAfterUncertainty(resolvedConvId, myConvEpoch);
        } else if (
          apiErr &&
          apiErr.code !== 'REQUEST_ID_CONFLICT' &&
          apiErr.code !== 'UNAUTHENTICATED' &&
          apiErr.code !== 'SESSION_EXPIRED'
        ) {
          setRetryableTurn({
            message: text,
            card: options?.card,
            displayText: displayText ?? null,
            conversationId: targetConvId,
            clientRequestId,
          });
        }
        if (isCurrentStream()) setLiveStatus('Genie encountered an error.');
      } finally {
        if (isCurrentStream()) {
          abortRef.current = null;
          sendingRef.current = false;
          setIsStreaming(false);
        }
      }
    },
    [
      activeConversationId,
      applyCartSnapshot,
      applyExtraApprovalEvent,
      applyOrderPlacedEvent,
      applyOrderPreviewEvent,
      dismissCartActivity,
      flushBufferedText,
      isStreaming,
      navigate,
      onComposerChange,
      profile?.user_id,
      queryClient,
      reconcileAfterUncertainty,
      refreshCart,
      routeConversationReady,
      scheduleTextFlush,
      token,
    ],
  );

  // Allow CartPanel "Review order" and CheckoutSheet "Request fresh preview" to flow through Genie/MCP.
  useEffect(() => {
    registerPreviewHandler(() => {
      void sendMessage('Preview my order');
    });
    return () => registerPreviewHandler(null);
  }, [registerPreviewHandler, sendMessage]);

  // Mirror CheckoutSheet approval outcomes straight into the visible conversation transcript.
  useEffect(() => {
    registerApprovalEventListener((ev: AgentEvent) => {
      if (ev.type === 'text_delta') {
        setMessages((prev) => {
          const id = `apr-txt-${ev.turn_id}`;
          if (prev.some((m) => m.id === id)) {
            return prev.map((m) => (m.id === id ? { ...m, content: m.content + ev.text } : m));
          }
          return [...prev, { id, role: 'assistant', content: ev.text, status: 'done' }];
        });
      } else if (ev.type === 'order_placed') {
        dismissCartActivity();
        setMessages((prev) => {
          const id = `apr-txt-${ev.turn_id}`;
          const notice = {
            orderId: ev.order_id,
            restaurantName: ev.restaurant_name,
            total: ev.total,
            status: ev.status,
          };
          if (prev.some((m) => m.id === id)) {
            return prev.map((m) => (m.id === id ? { ...m, orderNotice: notice } : m));
          }
          return [
            ...prev,
            {
              id,
              role: 'assistant',
              content: '',
              status: 'done',
              orderNotice: notice,
            },
          ];
        });
      } else if (ev.type === 'error') {
        setMessages((prev) => [
          ...prev,
          {
            id: `apr-err-${ev.turn_id}-${ev.seq}`,
            role: 'assistant',
            content: '',
            status: 'error',
            errorMessage: ev.message,
            errorMeta: { code: ev.code, message: ev.message, retryable: false },
          },
        ]);
      }
    });
    return () => registerApprovalEventListener(null);
  }, [dismissCartActivity, registerApprovalEventListener]);

  const handleErrorAction = useCallback(
    (action: ErrorActionKind, contextCode?: string | null) => {
      if (action === 'keep_current') {
        void refreshCart();
        notify('Kept your current cart unchanged.', 'info');
        return;
      }
      if (action === 'view_cart') {
        if (window.matchMedia('(max-width: 1279px)').matches && outletCtx?.openCartDrawer) {
          outletCtx.openCartDrawer();
        } else {
          document.querySelector('aside[aria-label="Live cart"]')?.scrollIntoView?.({
            behavior: 'smooth',
            block: 'nearest',
          });
          notify('Your current cart is shown on the right.', 'info');
        }
        return;
      }
      if (action === 'refresh_cart') {
        void refreshCart();
        notify('Refreshing your cart.', 'info');
        return;
      }
      if (action === 'review_preferences') {
        navigate('/profile');
        return;
      }
      if (action === 'sign_in') {
        navigate('/login');
        return;
      }
      if (action === 'new_conversation') {
        navigate('/');
        return;
      }
      if (action === 'retry_safely' && retryableTurn) {
        void sendMessage(retryableTurn.message, {
          reuseRequestId: retryableTurn.clientRequestId,
          isRetry: true,
          displayText: retryableTurn.displayText ?? undefined,
          card: retryableTurn.card,
        });
        return;
      }
      if (action === 'find_alternatives') {
        const prompt =
          contextCode === 'BUDGET_EXCEEDED'
            ? 'Show lower-priced options that match my preferences'
            : contextCode === 'ETA_EXCEEDED'
              ? 'Show faster options that match my preferences'
              : contextCode === 'CLOSED_RESTAURANT'
                ? 'Show open kitchens that match my preferences'
                : 'Show compatible alternatives that match my preferences';
        void sendMessage(prompt);
      }
    },
    [navigate, notify, outletCtx, refreshCart, retryableTurn, sendMessage],
  );

  const handleStop = () => {
    abortRef.current?.abort();
  };

  const handleSelectSuggestion = (prompt: string) => {
    onComposerChange(prompt);
    window.requestAnimationFrame(() => {
      const el = composerRef.current;
      if (el) {
        el.focus();
        el.setSelectionRange(prompt.length, prompt.length);
      }
    });
  };

  const speechScope = JSON.stringify([profile?.user_id, routeConversationId, resetSignal]);
  const playback = useReadAloud(speechScope, speechLocale);
  const voiceDisabled = !routeConversationReady || isStreaming;
  const [dictating, setDictating] = useState(false);
  const latestDraft = useRef(composerValue);
  useEffect(() => {
    latestDraft.current = composerValue;
  }, [composerValue]);
  const showWelcome = messages.length === 0 && !loadingSession && !sessionError;
  const hasActiveCart = Boolean(cart && !cart.is_empty && cart.items.length > 0);

  return (
    <div className="relative flex min-h-[calc(100dvh-4rem)] flex-col">
      <span className="sr-only" aria-live="polite">
        {liveStatus}
      </span>

      <div className="flex flex-1 flex-col">
        {loadingSession && (
          <div className="mx-auto w-full max-w-[760px] space-y-4 px-4 py-8 sm:px-8">
            <Skeleton className="ml-auto h-12 w-2/3" />
            <Skeleton className="h-24 w-5/6" />
            <Skeleton className="h-20 w-3/4" />
          </div>
        )}

        {sessionError && (
          <div className="mx-auto w-full max-w-[680px] space-y-4 px-4 py-12 sm:px-8">
            <ErrorBanner title="Could not open conversation" message={sessionError} />
            <Button
              variant="secondary"
              onClick={() => {
                setSessionError(null);
                setSessionExpired(false);
                navigate('/');
              }}
            >
              Start a new conversation
            </Button>
          </div>
        )}

        {!loadingSession && !sessionError && recoveryNotice && (
          <div className="mx-auto w-full max-w-[760px] px-4 pt-5 sm:px-8 sm:pt-6">
            <div
              role="status"
              className="flex flex-wrap items-start justify-between gap-2.5 rounded-[14px] border border-amber-200 bg-warning-soft px-3.5 py-3 text-[13px] text-warning"
            >
              <div className="flex min-w-0 flex-1 items-start gap-2.5">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
                <p>{recoveryNotice}</p>
              </div>
              {reconciliationRequired && (
                <Button
                  size="sm"
                  variant="secondary"
                  loading={reconciling}
                  leftIcon={<RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />}
                  onClick={() =>
                    void reconcileAfterUncertainty(
                      activeConversationId,
                      conversationEpochRef.current,
                    )
                  }
                >
                  Check latest state
                </Button>
              )}
            </div>
          </div>
        )}

        {showWelcome && (
          <WelcomeWorkspace
            profile={profile}
            token={token}
            onSelectSuggestion={handleSelectSuggestion}
          />
        )}

        {!loadingSession && !sessionError && messages.length > 0 && (
          <div
            role="log"
            aria-label="Conversation with Genie"
            aria-busy={isStreaming}
            className="mx-auto w-full max-w-[760px] flex-1 space-y-5 px-4 py-5 sm:px-8 sm:py-6"
          >
            {hasOlderMessages && (
              <div className="flex justify-center">
                <Button
                  size="sm"
                  variant="secondary"
                  loading={loadingOlder}
                  onClick={() => void handleLoadOlder()}
                >
                  Load earlier messages
                </Button>
              </div>
            )}

            {pendingPreview && !messages.some((m) => m.previewNotice) && (
              <div className="flex flex-wrap items-center justify-between gap-2.5 rounded-[14px] border border-brand-200 bg-brand-50 px-4 py-3 text-[13px] text-brand-800">
                <div className="flex min-w-0 items-start gap-2.5">
                  <ShieldCheck
                    className="mt-0.5 h-4 w-4 shrink-0 text-brand-600"
                    aria-hidden="true"
                  />
                  <div>
                    <p className="font-semibold">
                      Order preview ready · {formatInr(pendingPreview.total)}
                    </p>
                    <p className="mt-0.5 text-[12.5px]">
                      No order has been placed automatically. Confirm explicitly before any order is
                      submitted.
                    </p>
                  </div>
                </div>
                <Button size="sm" variant="primary" onClick={openCheckoutSheet}>
                  {pendingPreview.stage === 'high_value'
                    ? 'One more confirmation'
                    : isPreviewFreshForCart
                      ? 'Review & confirm'
                      : 'View preview'}
                </Button>
              </div>
            )}

            {messages.map((msg, idx) => {
              if (msg.role === 'user') {
                return (
                  <div key={msg.id} className="flex justify-end">
                    <div className="max-w-[85%] rounded-[18px] rounded-tr-[5px] bg-ink px-4 py-2.5 text-[14.5px] leading-relaxed text-white shadow-[var(--shadow-soft)] break-words whitespace-pre-wrap sm:max-w-[75%]">
                      {msg.displayText ?? msg.content}
                    </div>
                  </div>
                );
              }

              const hasRunningTool = Boolean(msg.tools?.some((t) => t.status === 'running'));
              const summaryText = getPreferredSummary(msg);
              const msgErrors = getMessageErrors(msg);
              const hideProseForError = Boolean(
                msgErrors.length > 0 &&
                (msg.status !== 'streaming' || !msg.tools?.some((t) => t.status === 'running')),
              );
              const rawTranscript = shouldHideRawVerificationDump(msg) ? msg.content : null;
              const presentedErrors = msgErrors.map((errItem) => ({
                item: errItem,
                presented: presentError({
                  ...errItem,
                  hasActiveCart,
                  isHistorical: msg.isHistorical,
                }),
              }));

              return (
                <div
                  key={msg.id}
                  ref={(node) => {
                    if (node) msgNodeRefs.current.set(msg.id, node);
                    else msgNodeRefs.current.delete(msg.id);
                  }}
                  className="flex scroll-mt-20 items-start gap-2.5 sm:gap-3"
                >
                  <TwiggyLogoMark size={28} className="mt-0.5 shrink-0" />
                  <div className="min-w-0 flex-1">
                    <div className="mb-1 flex min-h-8 items-center gap-2">
                      <p className="text-[12.5px] font-semibold text-ink">Genie</p>
                      {playback.available &&
                        msg.role === 'assistant' &&
                        (msg.status === 'done' || msg.isHistorical) &&
                        summaryText?.trim() &&
                        !hideProseForError && (
                          <button
                            type="button"
                            disabled={dictating}
                            onClick={() => playback.read(msg.id, summaryText)}
                            aria-label={
                              playback.speaking === msg.id
                                ? 'Stop reading response'
                                : 'Read response aloud'
                            }
                            className="inline-flex min-h-9 min-w-9 items-center justify-center rounded-lg text-ink-muted hover:bg-surface-subtle hover:text-ink disabled:opacity-45"
                          >
                            {playback.speaking === msg.id ? (
                              <VolumeX size={16} aria-hidden="true" />
                            ) : (
                              <Volume2 size={16} aria-hidden="true" />
                            )}
                          </button>
                        )}
                    </div>

                    {msg.tools && msg.tools.length > 0 && (
                      <ToolActivityDisclosure
                        items={msg.tools}
                        rawTranscript={rawTranscript}
                        isHistorical={msg.isHistorical}
                      />
                    )}

                    {/* ONE calm spinner only when no tool disclosure is already spinning */}
                    {!hideProseForError &&
                    !msg.previewNotice &&
                    summaryText &&
                    msg.status !== 'error' ? (
                      <div className="text-[14.5px] leading-[1.6] text-ink break-words whitespace-pre-wrap">
                        {summaryText}
                        {msg.status === 'streaming' && !hasRunningTool && (
                          <span
                            aria-hidden="true"
                            className="ml-0.5 inline-block h-4 w-1.5 animate-pulse rounded-sm bg-brand-500 align-middle"
                          />
                        )}
                      </div>
                    ) : msg.status === 'streaming' && !hasRunningTool ? (
                      <div className="flex items-center gap-2 py-1 text-[13.5px] text-ink-muted">
                        <Loader2
                          className="h-3.5 w-3.5 animate-spin text-brand-500"
                          aria-hidden="true"
                        />
                        <span>
                          {/\b(?:preview|review)\b/i.test(messages[idx - 1]?.content ?? '')
                            ? 'Reviewing your order…'
                            : /\b(?:add|cart)\b/i.test(messages[idx - 1]?.content ?? '')
                              ? 'Updating your cart…'
                              : 'Finding the best match…'}
                        </span>
                      </div>
                    ) : null}

                    {msg.clarification && (
                      <div className="mt-2.5 flex items-start gap-2 rounded-[14px] border border-brand-200 bg-brand-50/70 px-3.5 py-2.5 text-[13px] text-brand-800">
                        <HelpCircle
                          className="mt-0.5 h-4 w-4 shrink-0 text-brand-600"
                          aria-hidden="true"
                        />
                        <span>{msg.clarification.question}</span>
                      </div>
                    )}

                    {msg.recommendations && msg.recommendations.length > 0 && (
                      <RecommendationList
                        dataList={msg.recommendations}
                        disabled={isStreaming || !routeConversationReady}
                        isHistorical={msg.isHistorical}
                        onSendMessage={(card, display) =>
                          void sendMessage(display, { displayText: display, card })
                        }
                      />
                    )}

                    {msg.orderNotice && (
                      <div
                        className={`mt-3 flex flex-wrap items-center justify-between gap-2.5 rounded-[14px] border px-4 py-3 text-[13px] ${
                          msg.orderNotice.status === 'CANCELLED'
                            ? 'border-red-200 bg-danger-soft/60 text-red-950'
                            : 'border-emerald-200 bg-success-soft/70 text-emerald-950'
                        }`}
                      >
                        <div className="min-w-0">
                          <p className="font-semibold">
                            {msg.orderNotice.restaurantName ?? 'Simulated order'}
                            {msg.orderNotice.total ? ` · ${formatInr(msg.orderNotice.total)}` : ''}
                          </p>
                          <p
                            className={`mt-0.5 text-[12px] ${
                              msg.orderNotice.status === 'CANCELLED'
                                ? 'text-red-900'
                                : 'text-emerald-900'
                            }`}
                          >
                            {msg.orderNotice.status
                              ? ((
                                  {
                                    PLACED: 'Order placed',
                                    ACCEPTED: 'Restaurant accepted',
                                    PREPARING: 'Preparing your food',
                                    OUT_FOR_DELIVERY: 'Out for delivery',
                                    DELIVERED: 'Delivered',
                                    CANCELLED: 'Cancelled',
                                  } as Record<string, string>
                                )[msg.orderNotice.status] ?? `Status: ${msg.orderNotice.status}`)
                              : 'Ready to track'}
                          </p>
                        </div>
                        <Button
                          size="sm"
                          variant={msg.orderNotice.status === 'CANCELLED' ? 'secondary' : 'primary'}
                          onClick={() =>
                            navigate(`/orders/${encodeURIComponent(msg.orderNotice!.orderId)}`)
                          }
                        >
                          {msg.orderNotice.status === 'CANCELLED' ? 'View details' : 'Track order'}
                        </Button>
                      </div>
                    )}

                    {msg.previewNotice && (
                      <div className="mt-3 flex flex-wrap items-center justify-between gap-2.5 rounded-[14px] border border-brand-200 bg-brand-50 px-4 py-3 text-[13px] text-brand-800">
                        <div className="min-w-0">
                          <p className="font-semibold">
                            Order preview ready · {msg.previewNotice.restaurantName} ·{' '}
                            {formatInr(msg.previewNotice.total)}
                          </p>
                          <p className="mt-0.5 text-[12.5px]">
                            No order has been placed automatically. Confirm explicitly before any
                            order is submitted.
                          </p>
                        </div>
                        {pendingPreview &&
                          (!msg.previewNotice.previewRef ||
                            msg.previewNotice.previewRef === pendingPreview.preview_ref) && (
                            <Button size="sm" variant="primary" onClick={openCheckoutSheet}>
                              {pendingPreview.stage === 'high_value'
                                ? 'One more confirmation'
                                : isPreviewFreshForCart
                                  ? 'Review & confirm'
                                  : 'View preview'}
                            </Button>
                          )}
                      </div>
                    )}

                    {msg.status === 'stopped' && (
                      <p className="mt-1.5 text-[12px] text-ink-muted">Response stopped.</p>
                    )}

                    {presentedErrors.length > 0 && (
                      <div className="mt-2 space-y-2">
                        {presentedErrors.map(({ item, presented }, errIdx) => (
                          <ErrorPresentationCard
                            key={`${item.toolName ?? 'turn'}-${item.code ?? 'err'}-${errIdx}`}
                            presented={presented}
                            disabled={isStreaming || !routeConversationReady}
                            onAction={(kind) => handleErrorAction(kind, item.code)}
                          />
                        ))}
                      </div>
                    )}

                    {presentedErrors.length === 0 && msg.status === 'error' && msg.errorMessage && (
                      <div className="mt-2">
                        <ErrorBanner
                          title="Could not complete response"
                          message={msg.errorMessage}
                        />
                      </div>
                    )}
                  </div>
                </div>
              );
            })}

            {retryableTurn &&
              !isStreaming &&
              routeConversationReady &&
              !(messages.length > 0
                ? getMessageErrors(messages[messages.length - 1]!).some((e) => e.retryable)
                : false) && (
                <div className="flex justify-start pl-9 sm:pl-10">
                  <Button
                    size="sm"
                    variant="secondary"
                    leftIcon={<RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />}
                    onClick={() =>
                      void sendMessage(retryableTurn.message, {
                        reuseRequestId: retryableTurn.clientRequestId,
                        isRetry: true,
                        displayText: retryableTurn.displayText ?? undefined,
                        card: retryableTurn.card,
                      })
                    }
                  >
                    Retry same message
                  </Button>
                </div>
              )}

            <div ref={bottomRef} className="h-4 scroll-mb-40" />
          </div>
        )}
      </div>

      {/* Dedicated sticky footer holding Jump-to-latest ABOVE the composer so it never overlaps cards */}
      <div className="sticky bottom-0 z-10 border-t border-border/70 bg-canvas px-4 pt-2 pb-2.5 safe-area-bottom sm:px-8 sm:pt-2.5 sm:pb-3">
        {showJumpToLatest && (
          <div className="mx-auto mb-2 flex w-full max-w-[760px] justify-center">
            <button
              type="button"
              onClick={jumpToLatest}
              className="inline-flex cursor-pointer items-center gap-1.5 rounded-full border border-border-strong bg-surface px-3.5 py-1 text-xs font-semibold text-ink shadow-[var(--shadow-soft)] transition-colors hover:bg-surface-subtle"
            >
              <ArrowDown className="h-3.5 w-3.5" aria-hidden="true" />
              Jump to latest
            </button>
          </div>
        )}
        {lastCartActivity && (
          <div className="mx-auto mb-2 flex w-full max-w-[760px] items-center justify-between gap-2 rounded-[12px] border border-border bg-surface px-3 py-2 text-[12.5px] text-ink-secondary shadow-[0_1px_2px_rgb(28_25_23/0.04)]">
            <span role="status" aria-live="polite" className="min-w-0 break-words">
              {lastCartActivity.message}
            </span>
            <button
              type="button"
              aria-label="Dismiss cart update notice"
              onClick={dismissCartActivity}
              className="inline-flex h-7 w-7 shrink-0 cursor-pointer items-center justify-center rounded-[8px] text-ink-muted transition-colors hover:bg-surface-subtle hover:text-ink"
            >
              <X className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          </div>
        )}
        <MessageComposer
          inputRef={composerRef}
          value={composerValue}
          isStreaming={isStreaming}
          disabled={!routeConversationReady}
          onChange={(next) => {
            latestDraft.current = next;
            onComposerChange(next);
          }}
          onSubmit={() => void sendMessage(composerValue)}
          onStop={handleStop}
          voiceControls={
            <div className="flex flex-wrap items-center justify-between gap-2 px-2 py-1">
              <VoiceInput
                key={JSON.stringify([speechScope, speechLocale, voiceDisabled])}
                scope={speechScope}
                locale={speechLocale}
                disabled={voiceDisabled}
                onStart={playback.stop}
                onRecordingChange={setDictating}
                onTranscript={(transcript) => {
                  const current = latestDraft.current;
                  const combined = current ? current.trimEnd() + ' ' + transcript : transcript;
                  latestDraft.current = combined;
                  onComposerChange(combined);
                }}
              />
              <label className="flex items-center gap-1.5 text-xs text-ink-secondary">
                Speech language
                <select
                  value={speechLocale}
                  onChange={(event) => {
                    playback.stop();
                    setSpeechLocale(event.target.value as SpeechLocale);
                  }}
                  className="min-h-9 rounded-lg border border-border bg-surface px-1.5 text-ink"
                >
                  {speechLocales.map(([locale, label]) => (
                    <option key={locale} value={locale}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
              {playback.error && (
                <p role="status" className="w-full text-xs text-ink-muted">
                  {playback.error}
                </p>
              )}
            </div>
          }
        />
      </div>
    </div>
  );
}
