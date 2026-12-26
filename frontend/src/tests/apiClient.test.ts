import { describe, expect, it, vi } from 'vitest';
import {
  ApiError,
  apiRequest,
  createClientRequestId,
  registerAuthExpiredListener,
} from '../lib/api/client';

describe('API client foundation', () => {
  it('generates distinct safe client_request_id values within 64 chars', () => {
    const a = createClientRequestId('chat');
    const b = createClientRequestId('chat');
    expect(a).not.toBe(b);
    expect(a.length).toBeLessThanOrEqual(64);
    expect(a).toMatch(/^[A-Za-z0-9_.:-]+$/);
  });

  it('preserves structured ApiError code, status, details, and requestId', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          error: {
            code: 'REQUEST_OUTCOME_UNCERTAIN',
            message: 'Earlier attempt may have mutated state.',
            request_id: 'req-abc',
            details: { cart: { version: 2 } },
          },
        }),
        { status: 409, headers: { 'Content-Type': 'application/json' } },
      ),
    );

    try {
      await expect(
        apiRequest('/api/chat/stream', {
          method: 'POST',
          token: 'tok-123',
          clientRequestId: 'tg-1',
          body: { message: 'Add D2114' },
        }),
      ).rejects.toMatchObject({
        name: 'ApiError',
        status: 409,
        code: 'REQUEST_OUTCOME_UNCERTAIN',
        requestId: 'req-abc',
        details: { cart: { version: 2 } },
        isIdempotencyState: true,
      });
    } finally {
      fetchMock.mockRestore();
    }
  });

  it('recognizes REQUEST_IN_PROGRESS and REQUEST_ID_CONFLICT codes', () => {
    expect(new ApiError('busy', 409, 'REQUEST_IN_PROGRESS').isIdempotencyState).toBe(true);
    expect(new ApiError('conflict', 409, 'REQUEST_ID_CONFLICT').isIdempotencyState).toBe(true);
    expect(new ApiError('other', 400, 'VALIDATION_ERROR').isIdempotencyState).toBe(false);
  });

  it('triggers auth expiry listener on authenticated 401 but not on unauthenticated login 401', async () => {
    const listener = vi.fn();
    registerAuthExpiredListener(listener);
    const fetchMock = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ error: { code: 'UNAUTHENTICATED', message: 'Bad login' } }), {
          status: 401,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ error: { code: 'UNAUTHENTICATED', message: 'Expired' } }), {
          status: 401,
          headers: { 'Content-Type': 'application/json' },
        }),
      );

    try {
      await expect(apiRequest('/api/auth/login', { method: 'POST', body: {} })).rejects.toThrow();
      expect(listener).not.toHaveBeenCalled();

      await expect(apiRequest('/api/profile', { token: 'expired-tok' })).rejects.toThrow();
      expect(listener).toHaveBeenCalledTimes(1);
    } finally {
      registerAuthExpiredListener(null);
      fetchMock.mockRestore();
    }
  });

  it('handles AbortController cancellation cleanly', async () => {
    const controller = new AbortController();
    controller.abort();
    await expect(apiRequest('/api/profile', { signal: controller.signal })).rejects.toMatchObject({
      code: 'REQUEST_CANCELLED',
    });
  });
});
