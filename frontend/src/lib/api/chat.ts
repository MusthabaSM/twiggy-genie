import { apiRequest, ApiError, getApiBaseUrl, notifyAuthExpired } from './client';
import { SseLimitError, SseStreamParser } from '../sse/parser';
import type {
  AgentEvent,
  ApiErrorEnvelope,
  ChatMessagePageResponse,
  ChatSessionDetailResponse,
  ChatSessionListResponse,
  ChatStreamRequest,
  CheckoutStatusResponse,
} from '../../types/api';

/**
 * Dedicated streaming timeouts compatible with the backend's 120s turn deadline + 15s cleanup
 * reserve and 15s SSE keep-alive heartbeat cadence. Never reuse the 15s generic REST timeout!
 */
export const STREAM_TOTAL_TIMEOUT_MS = 140_000;
export const STREAM_IDLE_TIMEOUT_MS = 45_000;

export interface StreamChatOptions {
  token: string;
  body: ChatStreamRequest;
  signal?: AbortSignal;
  onEvent: (event: AgentEvent) => void;
  onReplayHeader?: (isReplay: boolean) => void;
  onMalformed?: (reason: string) => void;
  totalTimeoutMs?: number;
  idleTimeoutMs?: number;
}

export interface StreamChatResult {
  completedWithDone: boolean;
  isReplay: boolean;
  requestId: string | null;
}

function buildStreamHttpError(
  status: number,
  payload: ApiErrorEnvelope | null,
  reqId: string | null,
): ApiError {
  const code = payload?.error?.code ?? 'HTTP_ERROR';
  const rawMessage = payload?.error?.message ?? `Request failed (${status}).`;
  let friendly = rawMessage;
  if (code === 'TURN_CONFLICT') {
    friendly = 'Your previous message is still being processed. Wait a moment and try again.';
  } else if (code === 'REQUEST_IN_PROGRESS') {
    friendly = 'This request is still running. Please wait a moment.';
  } else if (code === 'REQUEST_ID_CONFLICT') {
    friendly =
      'This message could not be matched to the earlier request. Send it again as a new message.';
  } else if (code === 'REQUEST_OUTCOME_UNCERTAIN') {
    friendly =
      'We could not confirm whether your previous action completed. Checking your cart and conversation now.';
  } else if (code === 'SESSION_EXPIRED') {
    friendly = 'This conversation has expired. Start a new conversation to keep ordering.';
  } else if (code === 'PROVIDER_RATE_LIMITED' || status === 429) {
    friendly = 'Genie is briefly busy. Please wait a moment and try again.';
  } else if (status === 401) {
    friendly = 'Your session has expired. Please sign in again.';
  } else if (status >= 500) {
    friendly = 'Genie ran into a temporary issue. Please try again in a moment.';
  }
  return new ApiError(
    friendly,
    status,
    code,
    payload?.error?.details ?? null,
    payload?.error?.request_id ?? reqId,
  );
}

/**
 * Authenticated fetch + ReadableStream consumer for POST /api/chat/stream.
 * Stops reading cleanly upon terminal `done`, never auto-retries mutations,
 * and never treats unexpected EOF as successful completion.
 */
export async function streamChat(options: StreamChatOptions): Promise<StreamChatResult> {
  const url = `${getApiBaseUrl()}/api/chat/stream`;
  const controller = new AbortController();
  let timedOutReason: 'total' | 'idle' | null = null;
  let userAborted = false;

  const totalTimer = window.setTimeout(() => {
    timedOutReason = 'total';
    controller.abort();
  }, options.totalTimeoutMs ?? STREAM_TOTAL_TIMEOUT_MS);

  let idleTimer = window.setTimeout(() => {
    timedOutReason = 'idle';
    controller.abort();
  }, options.idleTimeoutMs ?? STREAM_IDLE_TIMEOUT_MS);

  const resetIdleTimer = () => {
    window.clearTimeout(idleTimer);
    idleTimer = window.setTimeout(() => {
      timedOutReason = 'idle';
      controller.abort();
    }, options.idleTimeoutMs ?? STREAM_IDLE_TIMEOUT_MS);
  };

  const onExternalAbort = () => {
    userAborted = true;
    controller.abort(options.signal?.reason);
  };
  if (options.signal) {
    if (options.signal.aborted) {
      window.clearTimeout(totalTimer);
      window.clearTimeout(idleTimer);
      throw new ApiError('Stream cancelled.', 0, 'REQUEST_CANCELLED');
    }
    options.signal.addEventListener('abort', onExternalAbort, { once: true });
  }

  try {
    const response = await fetch(url, {
      method: 'POST',
      headers: {
        Accept: 'text/event-stream',
        'Content-Type': 'application/json',
        Authorization: `Bearer ${options.token}`,
      },
      body: JSON.stringify(options.body),
      signal: controller.signal,
    });

    const requestId = response.headers.get('X-Request-ID');
    const isReplay = response.headers.get('X-Idempotent-Replay')?.toLowerCase() === 'true';

    if (!response.ok) {
      const payload = (await response.json().catch(() => null)) as ApiErrorEnvelope | null;
      const err = buildStreamHttpError(response.status, payload, requestId);
      if (err.isAuthExpired) {
        notifyAuthExpired(options.token);
      }
      throw err;
    }

    const contentType = response.headers.get('Content-Type') ?? '';
    if (!contentType.includes('text/event-stream')) {
      throw new ApiError(
        'Unexpected response format from chat service.',
        response.status,
        'INVALID_STREAM_RESPONSE',
        null,
        requestId,
      );
    }

    options.onReplayHeader?.(isReplay);

    if (!response.body) {
      throw new ApiError(
        'The response stream closed before sending any data.',
        0,
        'STREAM_INTERRUPTED',
        null,
        requestId,
      );
    }

    const reader = response.body.getReader();
    const parser = new SseStreamParser();

    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        resetIdleTimer();
        if (value && value.byteLength > 0) {
          for (const note of parser.push(value)) {
            if (note.kind === 'event') {
              options.onEvent(note.event);
              if (note.event.type === 'done') {
                void reader.cancel().catch(() => undefined);
                return { completedWithDone: true, isReplay, requestId };
              }
            } else if (note.kind === 'malformed') {
              options.onMalformed?.(note.reason);
            }
          }
        }
      }
    } catch (innerErr) {
      if (innerErr instanceof SseLimitError) {
        void reader.cancel().catch(() => undefined);
        throw new ApiError(
          'Response stream exceeded safe size limits. Refreshing your cart and conversation.',
          0,
          'STREAM_TOO_LARGE',
          null,
          requestId,
        );
      }
      throw innerErr;
    } finally {
      reader.releaseLock();
    }

    for (const note of parser.finish()) {
      if (note.kind === 'event') {
        options.onEvent(note.event);
      } else if (note.kind === 'malformed') {
        options.onMalformed?.(note.reason);
      }
    }

    if (!parser.sawDone) {
      throw new ApiError(
        'The connection dropped before Genie finished responding. Checking your latest cart and conversation.',
        0,
        'STREAM_INTERRUPTED',
        null,
        requestId,
      );
    }

    return { completedWithDone: true, isReplay, requestId };
  } catch (err) {
    if (err instanceof ApiError) throw err;
    if (timedOutReason === 'total') {
      throw new ApiError(
        'This request took longer than expected. Checking your latest cart and conversation.',
        408,
        'STREAM_TIMEOUT',
      );
    }
    if (timedOutReason === 'idle') {
      throw new ApiError(
        'The live connection went quiet. Checking your latest cart and conversation.',
        408,
        'STREAM_IDLE_TIMEOUT',
      );
    }
    if (userAborted || (err instanceof DOMException && err.name === 'AbortError')) {
      throw new ApiError('Generation stopped.', 0, 'REQUEST_CANCELLED');
    }
    throw new ApiError(
      'Unable to reach Genie right now. Check your connection and try again.',
      0,
      'NETWORK_ERROR',
    );
  } finally {
    window.clearTimeout(totalTimer);
    window.clearTimeout(idleTimer);
    options.signal?.removeEventListener('abort', onExternalAbort);
    if (!controller.signal.aborted) {
      controller.abort();
    }
  }
}

export function listChatSessionsApi(
  token: string,
  params: { limit?: number; offset?: number } = {},
  signal?: AbortSignal,
): Promise<ChatSessionListResponse> {
  const qs = new URLSearchParams();
  if (params.limit !== undefined) qs.set('limit', String(params.limit));
  if (params.offset !== undefined) qs.set('offset', String(params.offset));
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  return apiRequest<ChatSessionListResponse>(`/api/chat/sessions${suffix}`, {
    method: 'GET',
    token,
    signal,
  });
}

export function getChatSessionDetailApi(
  token: string,
  conversationId: string,
  params: { messagesLimit?: number; messagesOffset?: number } = {},
  signal?: AbortSignal,
): Promise<ChatSessionDetailResponse> {
  const qs = new URLSearchParams();
  if (params.messagesLimit !== undefined) qs.set('messages_limit', String(params.messagesLimit));
  if (params.messagesOffset !== undefined) qs.set('messages_offset', String(params.messagesOffset));
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  return apiRequest<ChatSessionDetailResponse>(
    `/api/chat/sessions/${encodeURIComponent(conversationId)}${suffix}`,
    { method: 'GET', token, signal },
  );
}

export function getChatMessagesApi(
  token: string,
  conversationId: string,
  params: { limit?: number; offset?: number } = {},
  signal?: AbortSignal,
): Promise<ChatMessagePageResponse> {
  const qs = new URLSearchParams();
  if (params.limit !== undefined) qs.set('limit', String(params.limit));
  if (params.offset !== undefined) qs.set('offset', String(params.offset));
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  return apiRequest<ChatMessagePageResponse>(
    `/api/chat/sessions/${encodeURIComponent(conversationId)}/messages${suffix}`,
    { method: 'GET', token, signal },
  );
}

export function getCheckoutStatusApi(
  token: string,
  params: {
    clientRequestId: string;
    conversationId?: string | null;
    previewRef?: string | null;
  },
  signal?: AbortSignal,
): Promise<CheckoutStatusResponse> {
  const qs = new URLSearchParams();
  qs.set('client_request_id', params.clientRequestId);
  if (params.conversationId) qs.set('conversation_id', params.conversationId);
  if (params.previewRef) qs.set('preview_ref', params.previewRef);
  return apiRequest<CheckoutStatusResponse>(`/api/chat/checkout-status?${qs.toString()}`, {
    method: 'GET',
    token,
    signal,
  });
}
