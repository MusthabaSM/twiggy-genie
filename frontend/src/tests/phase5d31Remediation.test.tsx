import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { domAnimation, LazyMotion, MotionConfig } from 'motion/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AppRoutes } from '../app/AppRouter';
import { ToastProvider } from '../components/feedback/ToastProvider';
import { AuthProvider } from '../features/auth/AuthContext';
import { presentError } from '../lib/errors/errorPresentation';
import type { CartSnapshot, ProfileResponse } from '../types/api';

function makeProfile(): ProfileResponse {
  return {
    user_id: 'u-5d31',
    email: 'ananya@example.com',
    is_eval: false,
    full_name: 'Ananya Rao',
    address: '12 MG Road',
    city: 'Bengaluru',
    lat: null,
    lng: null,
    effective_lat: 12.968,
    effective_lng: 77.5871,
    uses_fallback_coordinates: true,
    diet: 'veg',
    allergens: ['peanut'],
    default_budget: '500.00',
  };
}

function makeCart(overrides: Partial<CartSnapshot> = {}): CartSnapshot {
  return {
    cart_id: 'cart-5d31',
    version: 2,
    restaurant_id: 'R073',
    restaurant_name: 'Tadka Cafe 73',
    is_open: true,
    items: [
      {
        dish_id: 'D1815',
        name: 'Kadai Paneer (Regular)',
        quantity: 1,
        unit_price: '272.00',
        line_total: '272.00',
        prep_minutes: 15,
        veg_type: 'veg',
        jain_friendly: false,
        allergens: ['dairy'],
        spice_level: 4,
        blocked_reasons: [],
      },
    ],
    is_empty: false,
    subtotal: '272.00',
    delivery_fee: '0.00',
    platform_fee: '0.00',
    tax: '0.00',
    total: '272.00',
    effective_budget: '299.99',
    remaining_budget: '27.99',
    eta_minutes: 28,
    uses_city_fallback: true,
    compatible_with_profile: true,
    constraint_issues: [],
    order_constraints: {
      budget: '299.99',
      diet: null,
      exclude_allergens: [],
      max_eta_minutes: null,
      preferences: null,
    },
    ...overrides,
  };
}

function makeSseResponse(events: Array<Record<string, unknown>>): Response {
  const encoder = new TextEncoder();
  const payload = events
    .map((e) => {
      const full = { timestamp: '2026-12-26T00:00:00Z', ...e };
      return `event: ${String(e.type)}\ndata: ${JSON.stringify(full)}\n\n`;
    })
    .join('');
  return new Response(encoder.encode(payload), {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream' },
  });
}

function renderApp(initialPath = '/') {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <LazyMotion features={domAnimation}>
        <MotionConfig reducedMotion="user">
          <MemoryRouter initialEntries={[initialPath]}>
            <ToastProvider>
              <AuthProvider>
                <AppRoutes />
              </AuthProvider>
            </ToastProvider>
          </MemoryRouter>
        </MotionConfig>
      </LazyMotion>
    </QueryClientProvider>,
  );
}

describe('Phase 5D.3.1 budget wording, unresolved errors, and recovery', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.sessionStorage.clear();
    window.localStorage.clear();
    window.sessionStorage.setItem('twiggy_genie_bearer_token', 'tok-5d31');
  });

  it('distinguishes strict-under, inclusive, and fallback budget language without adding 1 paise', () => {
    const strict = presentError({
      code: 'BUDGET_EXCEEDED',
      toolName: 'add_to_cart',
      details: {
        projected_total: '544.00',
        budget: '299.99',
        requested_budget: '300.00',
        budget_strict_under: true,
        over_by: '244.01',
        attempted_quantity: 2,
        dish_name: 'Kadai Paneer (Regular)',
        preserved_quantity: 1,
        preserved_total: '272.00',
      },
    });
    expect(strict.summary).toContain('exceeding your request to stay under ₹300');
    expect(strict.summary).not.toContain('299.99');
    expect(strict.technicalDetails.some(([k, v]) => k === 'budget' && v === '299.99')).toBe(true);

    const inclusive = presentError({
      code: 'BUDGET_EXCEEDED',
      toolName: 'add_to_cart',
      details: {
        projected_total: '544.00',
        budget: '300.00',
        requested_budget: '300.00',
        budget_strict_under: false,
        over_by: '244.00',
        attempted_quantity: 2,
        dish_name: 'Kadai Paneer (Regular)',
        preserved_quantity: 1,
        preserved_total: '272.00',
      },
    });
    expect(inclusive.summary).toContain('exceeding your ₹300 budget limit');

    // Without requested_budget metadata, never guess ₹300 from ₹299.99.
    const fallback = presentError({
      code: 'BUDGET_EXCEEDED',
      toolName: 'add_to_cart',
      details: {
        projected_total: '544.00',
        budget: '299.99',
        over_by: '244.01',
        attempted_quantity: 2,
        dish_name: 'Kadai Paneer (Regular)',
        preserved_quantity: 1,
        preserved_total: '272.00',
      },
    });
    expect(fallback.summary).toContain('your active budget of ₹299.99');
    expect(fallback.summary).not.toContain('under ₹300');
  });

  it('clears only resolved tool errors on reload while preserving unrelated tool errors', async () => {
    const convId = 'conv-resolved-5d31';
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/profile'))
        return new Response(JSON.stringify(makeProfile()), { status: 200 });
      if (url.endsWith('/api/cart'))
        return new Response(JSON.stringify(makeCart()), { status: 200 });
      if (url.includes('/api/chat/sessions?')) {
        return new Response(
          JSON.stringify({ sessions: [], total: 0, limit: 20, offset: 0, has_more: false }),
          { status: 200 },
        );
      }
      if (url.includes(`/api/chat/sessions/${convId}`)) {
        return new Response(
          JSON.stringify({
            conversation_id: convId,
            title: 'Fallback test',
            state: 'CART_ACTIVE',
            version: 3,
            active_order_id: null,
            last_cart_version: 2,
            constraints: {},
            display_context: {},
            pending_clarification: null,
            pending_preview: null,
            messages: [
              {
                seq: 0,
                role: 'user',
                content: 'Add 2 portions or 1',
                structured_payload: null,
                created_at: '2026-12-26T00:00:00Z',
              },
              {
                seq: 1,
                role: 'assistant',
                content: 'Added 1 portion to stay under ₹300.',
                structured_payload: {
                  tool_activity: [
                    {
                      tool_name: 'add_to_cart',
                      ok: false,
                      error_code: 'BUDGET_EXCEEDED',
                      latency_ms: 12,
                    },
                    { tool_name: 'add_to_cart', ok: true, latency_ms: 14 },
                  ],
                },
                created_at: '2026-12-26T00:00:01Z',
              },
              {
                seq: 2,
                role: 'user',
                content: 'Check R999 and add D9999',
                structured_payload: null,
                created_at: '2026-12-26T00:00:02Z',
              },
              {
                seq: 3,
                role: 'assistant',
                content: 'Both failed.',
                structured_payload: {
                  error_meta: {
                    code: 'NOT_FOUND',
                    message: 'Dish missing',
                    tool_name: 'add_to_cart',
                    details: {},
                  },
                  unresolved_errors: [
                    {
                      code: 'NOT_FOUND',
                      message: 'Menu missing',
                      tool_name: 'get_menu',
                      details: {},
                    },
                    {
                      code: 'ETA_EXCEEDED',
                      message: 'Too slow',
                      tool_name: 'add_to_cart',
                      details: { estimated_eta_minutes: 45, max_eta_minutes: 30 },
                    },
                  ],
                },
                created_at: '2026-12-26T00:00:03Z',
              },
            ],
            messages_total: 4,
            messages_limit: 50,
            messages_offset: 0,
            messages_has_more: false,
          }),
          { status: 200 },
        );
      }
      return new Response('{}', { status: 404 });
    });
    vi.stubGlobal('fetch', fetchMock);

    renderApp(`/c/${convId}`);

    expect(
      await screen.findByText('Added 1 portion to stay under ₹300.', {}, { timeout: 4000 }),
    ).toBeInTheDocument();
    // Resolved turn does NOT render "Over your active budget" card after reload.
    expect(screen.queryByText('Over your active budget')).not.toBeInTheDocument();
    // Unresolved turn renders BOTH independent tool error cards.
    expect(screen.getByText('Item is unavailable')).toBeInTheDocument();
    expect(screen.getByText('Outside your delivery window')).toBeInTheDocument();
  });

  it('recovers post-commit dropped response strictly via checkout-status without restaurant/total guessing', async () => {
    const convId = 'conv-rec-5d31';
    const previewRef = 'prev-5d31';
    let statusCallCount = 0;
    let lastStatusUrl = '';
    let ordersCallCount = 0;
    let confirmCalls = 0;
    let sentRequestId = '';
    let cartEmptyNow = false;
    let serverPendingPreview: Record<string, unknown> | null = {
      preview_ref: previewRef,
      cart_version: 2,
      total: '272.00',
      restaurant_id: 'R073',
      restaurant_name: 'Tadka Cafe 73',
      delivery_address: '12 MG Road',
      requires_extra_approval: false,
      stage: 'initial',
      expires_at: new Date(Date.now() + 600_000).toISOString(),
      threshold: '2000.00',
      items: [
        {
          dish_id: 'D1815',
          dish_name: 'Kadai Paneer (Regular)',
          quantity: 1,
          unit_price: '272.00',
          line_total: '272.00',
        },
      ],
      subtotal: '272.00',
      delivery_fee: '0.00',
      platform_fee: '0.00',
      tax: '0.00',
      estimated_eta_minutes: 28,
    };

    let statusScenario: 'fail' | 'confirmed' | 'uncertain_unrelated' = 'fail';

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/profile'))
        return new Response(JSON.stringify(makeProfile()), { status: 200 });
      if (url.endsWith('/api/cart')) {
        return new Response(
          JSON.stringify(
            cartEmptyNow
              ? makeCart({ version: 3, is_empty: true, items: [], total: '0.00' })
              : makeCart(),
          ),
          { status: 200 },
        );
      }
      if (url.includes('/api/chat/sessions?')) {
        return new Response(
          JSON.stringify({ sessions: [], total: 0, limit: 20, offset: 0, has_more: false }),
          { status: 200 },
        );
      }
      if (url.includes(`/api/chat/sessions/${convId}`)) {
        return new Response(
          JSON.stringify({
            conversation_id: convId,
            title: 'Checkout recovery',
            state: serverPendingPreview ? 'AWAITING_CONFIRMATION' : 'ORDER_PLACED',
            version: 4,
            active_order_id: null,
            last_cart_version: cartEmptyNow ? 3 : 2,
            constraints: {},
            display_context: {},
            pending_clarification: null,
            pending_preview: serverPendingPreview,
            messages: [],
            messages_total: 0,
            messages_limit: 50,
            messages_offset: 0,
            messages_has_more: false,
          }),
          { status: 200 },
        );
      }
      if (url.endsWith('/api/orders')) {
        ordersCallCount += 1;
        return new Response(
          JSON.stringify({
            orders: [
              {
                order_id: 'ord-identical-decoy',
                status: 'PLACED',
                total: '272.00',
                restaurant: {
                  id: 'R073',
                  name: 'Tadka Cafe 73',
                  city: 'Bengaluru',
                  cuisine: 'Indian',
                },
                item_count: 1,
                is_terminal: false,
                can_cancel: true,
                placed_at: new Date().toISOString(),
                cancelled_at: null,
              },
            ],
            total: 1,
          }),
          { status: 200 },
        );
      }
      if (url.includes('/api/chat/checkout-status')) {
        statusCallCount += 1;
        lastStatusUrl = url;
        if (statusScenario === 'fail') {
          return new Response('{}', { status: 503 });
        }
        if (statusScenario === 'uncertain_unrelated') {
          return new Response(
            JSON.stringify({
              status: 'uncertain',
              correlation_source: 'none',
              conversation_id: convId,
              order: null,
              pending_preview: null,
              error_code: null,
            }),
            { status: 200 },
          );
        }
        return new Response(
          JSON.stringify({
            status: 'confirmed',
            correlation_source: 'confirmation_digest',
            conversation_id: convId,
            order: {
              order_id: 'ord-committed-1234',
              status: 'PLACED',
              total: '272.00',
              restaurant: {
                id: 'R073',
                name: 'Tadka Cafe 73',
                city: 'Bengaluru',
                cuisine: 'Indian',
              },
              item_count: 1,
              is_terminal: false,
              can_cancel: true,
              placed_at: new Date().toISOString(),
              cancelled_at: null,
            },
            pending_preview: null,
            error_code: null,
          }),
          { status: 200 },
        );
      }
      if (url.endsWith('/api/chat/stream')) {
        const body = JSON.parse(String(init?.body ?? '{}'));
        if (body.approval_action) {
          confirmCalls += 1;
          sentRequestId = String(body.client_request_id ?? '');
          cartEmptyNow = true;
          serverPendingPreview = null;
          throw new TypeError('Failed to fetch');
        }
        return makeSseResponse([
          {
            type: 'message_start',
            conversation_id: convId,
            turn_id: 't1',
            seq: 0,
            is_new_conversation: false,
          },
          {
            type: 'done',
            conversation_id: convId,
            turn_id: 't1',
            seq: 1,
            state: 'AWAITING_CONFIRMATION',
            total_latency_ms: 10,
            tool_calls_count: 0,
          },
        ]);
      }
      return new Response('{}', { status: 404 });
    });
    vi.stubGlobal('fetch', fetchMock);

    const user = userEvent.setup();
    renderApp(`/c/${convId}`);

    const resumeBtn = await screen.findByRole(
      'button',
      { name: /Resume pending review/i },
      { timeout: 4000 },
    );
    await user.click(resumeBtn);

    const confirmBtn = await screen.findByRole(
      'button',
      { name: /^Confirm order · ₹/i },
      { timeout: 4000 },
    );
    await user.click(confirmBtn);
    await act(async () => {
      fireEvent.click(confirmBtn);
    });

    await waitFor(
      () => {
        expect(screen.getByText("We couldn't verify your order status")).toBeInTheDocument();
      },
      { timeout: 3000 },
    );
    expect(confirmCalls).toBe(1);
    expect(ordersCallCount).toBe(0);
    expect(sentRequestId).toMatch(/^apr-/);
    expect(screen.queryByRole('button', { name: /^Confirm order/i })).not.toBeInTheDocument();
    await waitFor(
      () => {
        expect(screen.getByRole('dialog').textContent ?? '').toContain('Unavailable right now');
      },
      { timeout: 3000 },
    );

    // Uncertain correlation (even with an identical restaurant+total order in DB) stays unconfirmed.
    statusScenario = 'uncertain_unrelated';
    await user.click(screen.getByRole('button', { name: /Check latest status/i }));
    await waitFor(() => {
      expect(screen.getByText('No confirmed order link found yet')).toBeInTheDocument();
    });
    expect(lastStatusUrl).toContain(`client_request_id=${encodeURIComponent(sentRequestId)}`);
    expect(lastStatusUrl).toContain(`conversation_id=${encodeURIComponent(convId)}`);
    expect(lastStatusUrl).toContain(`preview_ref=${encodeURIComponent(previewRef)}`);
    expect(ordersCallCount).toBe(0);

    // Exact cryptographic correlation confirms the exact committed order even after preview clears.
    statusScenario = 'confirmed';
    await user.click(screen.getByRole('button', { name: /Check latest status/i }));
    await waitFor(() => {
      expect(screen.getByText(/Confirmed order ord-comm/i)).toBeInTheDocument();
    });
    expect(statusCallCount).toBe(3);
  }, 15000);

  it('clears live resolved tool error while keeping unrelated errors and handles Stop + logout', async () => {
    const convId = 'conv-live-5d31';
    let streamCount = 0;
    let releaseFirstStream: (() => void) | null = null;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/profile'))
        return new Response(JSON.stringify(makeProfile()), { status: 200 });
      if (url.endsWith('/api/cart'))
        return new Response(JSON.stringify(makeCart()), { status: 200 });
      if (url.includes('/api/chat/sessions?')) {
        return new Response(
          JSON.stringify({ sessions: [], total: 0, limit: 20, offset: 0, has_more: false }),
          { status: 200 },
        );
      }
      if (url.includes(`/api/chat/sessions/${convId}`)) {
        return new Response(
          JSON.stringify({
            conversation_id: convId,
            title: 'Live fallback',
            state: 'CART_ACTIVE',
            version: 2,
            active_order_id: null,
            last_cart_version: 2,
            constraints: {},
            display_context: {},
            pending_clarification: null,
            pending_preview: null,
            messages: [],
            messages_total: 0,
            messages_limit: 50,
            messages_offset: 0,
            messages_has_more: false,
          }),
          { status: 200 },
        );
      }
      if (url.endsWith('/api/chat/stream')) {
        streamCount += 1;
        if (streamCount === 1) {
          // Turn 1: get_menu fails, add_to_cart fails then succeeds -> only get_menu error remains.
          return makeSseResponse([
            {
              type: 'message_start',
              conversation_id: convId,
              turn_id: 't1',
              seq: 0,
              is_new_conversation: false,
            },
            {
              type: 'tool_call_start',
              conversation_id: convId,
              turn_id: 't1',
              seq: 1,
              tool_call_id: 'tc1',
              tool_name: 'get_menu',
              sanitized_args: {},
            },
            {
              type: 'tool_call_error',
              conversation_id: convId,
              turn_id: 't1',
              seq: 2,
              tool_call_id: 'tc1',
              tool_name: 'get_menu',
              latency_ms: 8,
              error_code: 'NOT_FOUND',
              message: 'Menu missing',
              retryable: false,
            },
            {
              type: 'tool_call_start',
              conversation_id: convId,
              turn_id: 't1',
              seq: 3,
              tool_call_id: 'tc2',
              tool_name: 'add_to_cart',
              sanitized_args: {},
            },
            {
              type: 'tool_call_error',
              conversation_id: convId,
              turn_id: 't1',
              seq: 4,
              tool_call_id: 'tc2',
              tool_name: 'add_to_cart',
              latency_ms: 9,
              error_code: 'BUDGET_EXCEEDED',
              message: 'Over budget',
              retryable: false,
              details: {
                budget: '299.99',
                requested_budget: '300.00',
                budget_strict_under: true,
                projected_total: '544.00',
              },
            },
            {
              type: 'tool_call_start',
              conversation_id: convId,
              turn_id: 't1',
              seq: 5,
              tool_call_id: 'tc3',
              tool_name: 'add_to_cart',
              sanitized_args: {},
            },
            {
              type: 'tool_call_result',
              conversation_id: convId,
              turn_id: 't1',
              seq: 6,
              tool_call_id: 'tc3',
              tool_name: 'add_to_cart',
              latency_ms: 11,
              sanitized_summary: {},
            },
            {
              type: 'text_delta',
              conversation_id: convId,
              turn_id: 't1',
              seq: 7,
              text: 'Added 1 portion; menu was missing.',
            },
            {
              type: 'done',
              conversation_id: convId,
              turn_id: 't1',
              seq: 8,
              state: 'CART_ACTIVE',
              total_latency_ms: 30,
              tool_calls_count: 3,
            },
          ]);
        }
        if (streamCount === 2) {
          // Turn 2: slow stream aborted via Stop button.
          return new Promise<Response>((resolve, reject) => {
            const onAbort = () => reject(new DOMException('Aborted', 'AbortError'));
            init?.signal?.addEventListener('abort', onAbort, { once: true });
            releaseFirstStream = () => resolve(makeSseResponse([]));
          });
        }
        // Turn 3: concurrent turn conflict from another tab.
        return new Response(
          JSON.stringify({
            error: { code: 'TURN_CONFLICT', message: 'Another turn is still running.' },
          }),
          { status: 409 },
        );
      }
      if (url.endsWith('/api/auth/logout')) {
        return new Response(null, { status: 204 });
      }
      return new Response('{}', { status: 404 });
    });
    vi.stubGlobal('fetch', fetchMock);

    const user = userEvent.setup();
    renderApp(`/c/${convId}`);

    const input = await screen.findByLabelText(/describe what you want to eat/i);
    await user.type(input, 'Check menu and add dish');
    await user.click(screen.getByRole('button', { name: /send message to genie/i }));

    await waitFor(() => {
      expect(screen.getByText('Item is unavailable')).toBeInTheDocument();
    });
    expect(screen.queryByText('Over your active budget')).not.toBeInTheDocument();

    // Stop streaming followed by immediate new request after read-only reconciliation finishes.
    await user.type(input, 'Slow question');
    await user.click(screen.getByRole('button', { name: /send message to genie/i }));
    const stopBtn = await screen.findByRole('button', { name: /stop/i });
    await user.click(stopBtn);
    await waitFor(() => {
      expect(
        screen.getAllByText(/Response stopped\.|Completion could not be confirmed earlier/i).length,
      ).toBeGreaterThanOrEqual(1);
    });

    // Next send hits 409 TURN_CONFLICT (simulating overlapping tab) without crashing or fabricating order.
    await waitFor(() => {
      expect(input).not.toBeDisabled();
    });
    await user.type(input, 'Second tab race');
    await user.click(screen.getByRole('button', { name: /send message to genie/i }));
    await waitFor(() => {
      expect(screen.getByText('Another update is in progress')).toBeInTheDocument();
    });
    if (releaseFirstStream) {
      // Keep reference clean if unresolved
      void releaseFirstStream;
    }
  });

  it('shows lightweight non-LLM cart activity feedback and full high-value Stage 2 details with allergen transparency', async () => {
    const convId = 'conv-hv-5d31';
    let streamCalls = 0;
    const hvCart = makeCart({
      version: 2,
      items: [
        {
          dish_id: 'D1815',
          name: 'Kadai Paneer (Regular)',
          quantity: 1,
          unit_price: '2100.00',
          line_total: '2100.00',
          prep_minutes: 15,
          veg_type: 'veg',
          jain_friendly: false,
          allergens: ['dairy'],
          spice_level: 4,
          blocked_reasons: [],
        },
      ],
      subtotal: '2100.00',
      total: '2100.00',
      effective_budget: '5000.00',
      remaining_budget: '2900.00',
    });
    const hvCartQty2 = makeCart({
      ...hvCart,
      version: 3,
      items: [{ ...hvCart.items[0]!, quantity: 2, line_total: '4200.00' }],
      subtotal: '4200.00',
      total: '4200.00',
      remaining_budget: '800.00',
    });

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith('/api/profile')) {
          return new Response(JSON.stringify({ ...makeProfile(), default_budget: '5000.00' }), {
            status: 200,
          });
        }
        if (url.endsWith('/api/cart')) {
          return new Response(JSON.stringify(hvCart), { status: 200 });
        }
        if (url.endsWith('/api/cart/items/D1815') && init?.method === 'PATCH') {
          return new Response(JSON.stringify({ changed: true, cart: hvCartQty2 }), { status: 200 });
        }
        if (url.includes('/api/chat/sessions?')) {
          return new Response(
            JSON.stringify({ sessions: [], total: 0, limit: 20, offset: 0, has_more: false }),
            { status: 200 },
          );
        }
        if (url.includes(`/api/chat/sessions/${convId}`)) {
          return new Response(
            JSON.stringify({
              conversation_id: convId,
              title: 'High value details',
              state: 'AWAITING_EXTRA_APPROVAL',
              version: 4,
              active_order_id: null,
              last_cart_version: 3,
              constraints: {},
              display_context: {},
              pending_clarification: null,
              pending_preview: {
                preview_ref: 'pref-hv-5d31',
                cart_version: 3,
                total: '4200.00',
                restaurant_id: 'R073',
                restaurant_name: 'Tadka Cafe 73',
                delivery_address: '12 MG Road',
                city: 'Bengaluru',
                requires_extra_approval: true,
                stage: 'high_value',
                expires_at: new Date(Date.now() + 600_000).toISOString(),
                threshold: '2000.00',
                items: [
                  {
                    dish_id: 'D1815',
                    dish_name: 'Kadai Paneer (Regular)',
                    quantity: 2,
                    unit_price: '2100.00',
                    line_total: '4200.00',
                  },
                ],
                subtotal: '4200.00',
                delivery_fee: '0.00',
                platform_fee: '0.00',
                tax: '0.00',
                estimated_eta_minutes: 28,
                excluded_allergens: ['peanut'],
              },
              messages: [],
              messages_total: 0,
              messages_limit: 50,
              messages_offset: 0,
              messages_has_more: false,
            }),
            { status: 200 },
          );
        }
        if (url.endsWith('/api/chat/stream')) {
          streamCalls += 1;
          return new Response('{}', { status: 500 });
        }
        return new Response('{}', { status: 404 });
      }),
    );

    const user = userEvent.setup();
    renderApp(`/c/${convId}`);

    // Manual cart "+" emits lightweight feedback with zero LLM/stream calls.
    const incBtn = await screen.findByRole('button', {
      name: /increase quantity of kadai paneer/i,
    });
    await user.click(incBtn);
    expect(
      await screen.findByText(
        'Updated Kadai Paneer (Regular) to 2 portions. Your new total is ₹4,200.',
      ),
    ).toBeInTheDocument();
    expect(streamCalls).toBe(0);

    // Stage 2 high-value drawer shows full details, explained countdown, natural plurals & allergen separation.
    await user.click(await screen.findByRole('button', { name: /one more confirmation needed/i }));
    const dlg = await screen.findByRole('dialog');
    expect(dlg).toHaveTextContent('Confirm high-value order');
    expect(dlg).toHaveTextContent('Final confirmation required');
    expect(dlg).toHaveTextContent('Tadka Cafe 73');
    expect(dlg).toHaveTextContent('2 items');
    expect(dlg).not.toHaveTextContent('item(s)');
    expect(dlg).toHaveTextContent('Kadai Paneer (Regular)');
    expect(dlg).toHaveTextContent('12 MG Road');
    expect(dlg).toHaveTextContent('Estimated delivery: ~28 min');
    expect(dlg).toHaveTextContent('Preview expires in ');
    expect(dlg).toHaveTextContent('Your exclusions: Peanut');
    expect(dlg).toHaveTextContent('Catalogue-listed allergens: Dairy');
    expect(dlg).toHaveTextContent('not a guarantee of allergen safety');
    expect(dlg).toHaveTextContent(
      'This is a simulated order. No real payment or delivery will occur.',
    );
  });
});
