import type { ApiErrorEnvelope } from '../../types/api';

export class ApiError extends Error {
  constructor(
    message: string,
    public readonly status: number,
    public readonly code: string,
    public readonly details: Record<string, unknown> | null = null,
    public readonly requestId: string | null = null,
  ) {
    super(message);
    this.name = 'ApiError';
  }

  get isAuthExpired(): boolean {
    return this.status === 401 || this.code === 'UNAUTHENTICATED';
  }

  get isIdempotencyState(): boolean {
    return (
      this.code === 'REQUEST_IN_PROGRESS' ||
      this.code === 'REQUEST_ID_CONFLICT' ||
      this.code === 'REQUEST_OUTCOME_UNCERTAIN'
    );
  }
}

export function createClientRequestId(prefix = 'tg'): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `${prefix}-${crypto.randomUUID()}`.slice(0, 64);
  }
  const rand = Math.random().toString(36).slice(2, 12);
  return `${prefix}-${Date.now()}-${rand}`.slice(0, 64);
}

const DEFAULT_TIMEOUT_MS = 15_000;

export function getApiBaseUrl(): string {
  const raw = (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? '';
  return raw.trim().replace(/\/+$/, '');
}

/**
 * Tab-scoped bearer token storage.
 * Trade-off: sessionStorage clears when the tab closes and avoids persisting tokens
 * indefinitely across browser restarts (safer than localStorage on shared devices).
 * Note: HttpOnly cookies would be stronger against XSS, but the current FastAPI backend
 * issues opaque bearer tokens for both web and external MCP clients.
 */
const TOKEN_STORAGE_KEY = 'twiggy_genie_bearer_token';
const ONBOARDING_KEY_PREFIX = 'twiggy_genie_onboarding_done:';

export function readStoredToken(): string | null {
  try {
    return window.sessionStorage.getItem(TOKEN_STORAGE_KEY);
  } catch {
    return null;
  }
}

export function writeStoredToken(token: string | null): void {
  try {
    if (token) {
      window.sessionStorage.setItem(TOKEN_STORAGE_KEY, token);
    } else {
      window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  } catch {
    // Private/restricted storage falls back cleanly to in-memory React state.
  }
}

export function hasCompletedOnboarding(userId: string): boolean {
  try {
    return window.sessionStorage.getItem(`${ONBOARDING_KEY_PREFIX}${userId}`) === '1';
  } catch {
    return false;
  }
}

export function markOnboardingCompleted(userId: string): void {
  try {
    window.sessionStorage.setItem(`${ONBOARDING_KEY_PREFIX}${userId}`, '1');
  } catch {
    // Non-critical UX hint only.
  }
}

export interface RequestOptions {
  method?: 'GET' | 'POST' | 'PATCH' | 'DELETE';
  body?: unknown;
  token?: string | null;
  signal?: AbortSignal;
  timeoutMs?: number;
  clientRequestId?: string;
}

type AuthExpiredListener = (failedToken?: string) => void;
let authExpiredListener: AuthExpiredListener | null = null;

export function registerAuthExpiredListener(listener: AuthExpiredListener | null): void {
  authExpiredListener = listener;
}

export function notifyAuthExpired(failedToken?: string): void {
  authExpiredListener?.(failedToken);
}

function buildFriendlyMessage(status: number, code: string, fallback: string): string {
  if (code === 'EMAIL_EXISTS') return 'An account with this email already exists. Try signing in.';
  if (code === 'RATE_LIMITED') return 'Too many requests. Please wait a moment and try again.';
  if (code === 'REQUEST_IN_PROGRESS')
    return 'That request is still processing. Please wait a moment.';
  if (code === 'REQUEST_ID_CONFLICT') {
    return 'This request identifier conflicted with another action. Please retry.';
  }
  if (code === 'REQUEST_OUTCOME_UNCERTAIN') {
    return 'We could not confirm whether your previous action finished. Check your cart or orders before retrying.';
  }
  if (status === 401) return fallback || 'Your session has expired. Please sign in again.';
  if (status >= 500) return 'Twiggy Genie ran into a temporary server issue. Please try again.';
  return fallback;
}

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const baseUrl = getApiBaseUrl();
  const url = `${baseUrl}${path}`;
  const controller = new AbortController();
  const timeoutId = window.setTimeout(
    () => controller.abort(new DOMException('Request timed out', 'TimeoutError')),
    options.timeoutMs ?? DEFAULT_TIMEOUT_MS,
  );

  const onExternalAbort = () => controller.abort(options.signal?.reason);
  if (options.signal) {
    if (options.signal.aborted) {
      window.clearTimeout(timeoutId);
      throw new ApiError('Request cancelled.', 0, 'REQUEST_CANCELLED');
    }
    options.signal.addEventListener('abort', onExternalAbort, { once: true });
  }

  const headers: Record<string, string> = {
    Accept: 'application/json',
  };
  if (options.body !== undefined) {
    headers['Content-Type'] = 'application/json';
  }
  if (options.token) {
    headers.Authorization = `Bearer ${options.token}`;
  }
  if (options.clientRequestId) {
    headers['X-Client-Request-Id'] = options.clientRequestId;
  }

  try {
    const response = await fetch(url, {
      method: options.method ?? 'GET',
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      signal: controller.signal,
    });

    const requestIdHeader = response.headers.get('X-Request-ID');
    if (!response.ok) {
      const payload = (await response.json().catch(() => null)) as ApiErrorEnvelope | null;
      const err = payload?.error;
      const code = err?.code ?? 'HTTP_ERROR';
      const rawMessage = err?.message ?? `Request failed (${response.status}).`;
      const apiErr = new ApiError(
        buildFriendlyMessage(response.status, code, rawMessage),
        response.status,
        code,
        err?.details ?? null,
        err?.request_id ?? requestIdHeader,
      );
      // Do not trigger global expiry reset during login/signup invalid-credential checks.
      if (apiErr.isAuthExpired && options.token) {
        authExpiredListener?.(options.token);
      }
      throw apiErr;
    }

    if (response.status === 204) {
      return undefined as T;
    }
    return (await response.json()) as T;
  } catch (err) {
    if (err instanceof ApiError) throw err;
    if (err instanceof DOMException && err.name === 'TimeoutError') {
      throw new ApiError('The server took too long to respond. Please try again.', 408, 'TIMEOUT');
    }
    if (err instanceof DOMException && err.name === 'AbortError') {
      throw new ApiError('Request cancelled.', 0, 'REQUEST_CANCELLED');
    }
    throw new ApiError(
      'Unable to reach Twiggy Genie right now. Check your connection and try again.',
      0,
      'NETWORK_ERROR',
    );
  } finally {
    window.clearTimeout(timeoutId);
    options.signal?.removeEventListener('abort', onExternalAbort);
  }
}
