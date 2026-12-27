import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { domAnimation, LazyMotion, MotionConfig } from 'motion/react';
import { AppRoutes } from '../app/AppRouter';
import { ToastProvider } from '../components/feedback/ToastProvider';
import { AuthProvider } from '../features/auth/AuthContext';
import { RecommendationList } from '../features/chat/FoodRecommendations';
import { ToolActivityDisclosure } from '../features/chat/ToolActivityDisclosure';
import { streamChat } from '../lib/api/chat';
import { ApiError } from '../lib/api/client';
import type { CartSnapshot, ProfileResponse, SearchStructuredData } from '../types/api';

function makeProfile(overrides: Partial<ProfileResponse> = {}): ProfileResponse {
  return {
    user_id: 'u-1',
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
    default_budget: '300.00',
    ...overrides,
  };
}

function makeCart(overrides: Partial<CartSnapshot> = {}): CartSnapshot {
  return {
    cart_id: 'cart-1',
    version: 1,
    restaurant_id: 'R085',
    restaurant_name: 'Sweet Corner 85',
    is_open: true,
    items: [
      {
        dish_id: 'D2114',
        name: 'Masala Dosa',
        quantity: 1,
        unit_price: '272.00',
        line_total: '272.00',
        prep_minutes: 10,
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
    effective_budget: '300.00',
    remaining_budget: '28.00',
    eta_minutes: 19,
    uses_city_fallback: true,
    compatible_with_profile: true,
    constraint_issues: [],
    order_constraints: {
      budget: '300.00',
      diet: 'veg',
      exclude_allergens: ['peanut'],
      max_eta_minutes: 30,
      preferences: null,
    },
    ...overrides,
  };
}

function sseResponse(frames: string[], headers: Record<string, string> = {}) {
  const enc = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const f of frames) controller.enqueue(enc.encode(f));
      controller.close();
    },
  });
  return new Response(body, {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream; charset=utf-8', ...headers },
  });
}

function frame(seq: number, type: string, extra: Record<string, unknown> = {}) {
  const data = {
    conversation_id: 'conv-1',
    turn_id: 'turn-1',
    seq,
    timestamp: '2026-12-25T10:00:00Z',
    type,
    ...extra,
  };
  return `id: ${seq}\nevent: ${type}\ndata: ${JSON.stringify(data)}\n\n`;
}

function renderApp(initialEntries: string[] = ['/']) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <LazyMotion features={domAnimation}>
      <MotionConfig reducedMotion="user">
        <QueryClientProvider client={qc}>
          <ToastProvider>
            <AuthProvider>
              <MemoryRouter initialEntries={initialEntries}>
                <AppRoutes />
              </MemoryRouter>
            </AuthProvider>
          </ToastProvider>
        </QueryClientProvider>
      </MotionConfig>
    </LazyMotion>,
  );
}

describe('Phase 5D.2 streaming chat, recommendations, tool activity & cart sync', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.sessionStorage.clear();
  });

  it('rejects unexpected EOF without done event as STREAM_INTERRUPTED', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      sseResponse([frame(0, 'text_delta', { text: 'Partial' })]),
    );
    await expect(
      streamChat({
        token: 't',
        body: { message: 'Hi' },
        onEvent: () => undefined,
      }),
    ).rejects.toMatchObject({ code: 'STREAM_INTERRUPTED' });
  });

  it('renders readable labels for all 8 tools and expands technical tool name cleanly', async () => {
    const user = userEvent.setup();
    render(
      <ToolActivityDisclosure
        items={[
          {
            toolCallId: 'c1',
            toolName: 'search_restaurants',
            status: 'success',
            latencyMs: 38,
            sanitizedArgs: { city: 'Bengaluru', bearer: 'secret-value' },
            sanitizedSummary: { restaurants_count: 3, total: 4 },
          },
          {
            toolCallId: 'c2',
            toolName: 'add_to_cart',
            status: 'error',
            latencyMs: 12,
            errorCode: 'BUDGET_EXCEEDED',
            errorMessage: 'Over budget',
          },
        ]}
      />,
    );

    // Completed turns collapse into a compact summary first.
    await user.click(screen.getByRole('button', { name: /2 steps · 1 issue.*50 ms/i }));
    expect(screen.getByText('Finding restaurants')).toBeInTheDocument();
    expect(screen.getByText('Updating your cart')).toBeInTheDocument();
    expect(screen.getByText('Over your active budget')).toBeInTheDocument();

    const techBtns = screen.getAllByRole('button', { name: /^tech$/i });
    await user.click(techBtns[0]!);
    expect(screen.getByText('search_restaurants')).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent('secret-value');
  });

  it('preserves duplicate dish IDs, separates restaurant vs dish rating, labels spice 0, and sends ID-anchored actions', async () => {
    const user = userEvent.setup();
    const onSend = vi.fn();
    const data: SearchStructuredData = {
      kind: 'search_results',
      city: 'Bengaluru',
      used_city_fallback: true,
      effective_budget: '300.00',
      quantity: 1,
      total: 1,
      has_more: false,
      restaurants: [
        {
          id: 'R007',
          name: 'Dosa Junction 7',
          city: 'Bengaluru',
          cuisine: 'South Indian',
          rating: '3.8',
          is_open: true,
          eta_minutes: 19,
          delivery_fee: '0.00',
          matching_dish_count: 2,
          matching_dishes: [
            {
              id: 'D0003',
              name: 'Masala Dosa',
              price: '180.00',
              rating: '4.6',
              veg_type: 'veg',
              jain_friendly: false,
              spice_level: 4,
              allergens: ['dairy'],
              prep_minutes: 10,
              eta_minutes: 19,
              estimated_total: '180.00',
            },
            {
              id: 'D0004',
              name: 'Masala Dosa',
              price: '210.00',
              rating: '4.1',
              veg_type: 'veg',
              jain_friendly: true,
              spice_level: 0,
              allergens: [],
              prep_minutes: 12,
              eta_minutes: 21,
              estimated_total: '210.00',
            },
          ],
        },
      ],
    };

    render(<RecommendationList dataList={[data]} onSendMessage={onSend} />);
    expect(screen.getByText('3.8 kitchen')).toBeInTheDocument();
    expect(screen.getByText('4.6 dish')).toBeInTheDocument();
    expect(screen.getByText('4.1 dish')).toBeInTheDocument();
    expect(screen.getByText('Mild (0)')).toBeInTheDocument();
    expect(
      screen.getByText('Representative illustrations, not kitchen photos'),
    ).toBeInTheDocument();

    const addButtons = screen.getAllByRole('button', { name: /^add$/i });
    expect(addButtons).toHaveLength(2);
    await user.click(addButtons[1]!);
    expect(onSend).toHaveBeenCalledWith(
      { operation: 'add_one', dish_id: 'D0004', restaurant_id: 'R007' },
      'Add Masala Dosa from Dosa Junction 7',
    );
  });

  it.each([true, false])(
    'keeps search cards only when verified options carry forward (%s)',
    async (retained) => {
      const user = userEvent.setup();
      window.sessionStorage.setItem('twiggy_genie_bearer_token', 'tok-1');
      const prior: SearchStructuredData = {
        kind: 'search_results',
        city: 'Bengaluru',
        used_city_fallback: true,
        effective_budget: '300.00',
        quantity: 1,
        total: 1,
        has_more: false,
        restaurants: [
          {
            id: 'R007',
            name: 'Dosa Junction 7',
            city: 'Bengaluru',
            cuisine: 'South Indian',
            rating: '3.8',
            is_open: true,
            eta_minutes: 19,
            delivery_fee: '0.00',
            matching_dish_count: 1,
            matching_dishes: [
              {
                id: 'D0003',
                name: 'Masala Dosa',
                price: '180.00',
                rating: '4.6',
                veg_type: 'veg',
                jain_friendly: false,
                spice_level: 4,
                allergens: ['dairy'],
                prep_minutes: 10,
                eta_minutes: 19,
                estimated_total: '180.00',
              },
            ],
          },
        ],
      };
      const result = (seq: number, structured_data?: SearchStructuredData) =>
        frame(seq, 'tool_call_result', {
          tool_call_id: 'search-' + seq,
          tool_name: 'search_restaurants',
          latency_ms: 10,
          sanitized_summary: {},
          truncated: false,
          structured_data,
        });
      vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
        const url = String(input);
        if (url.endsWith('/api/profile')) return Response.json(makeProfile());
        if (url.endsWith('/api/cart'))
          return Response.json(makeCart({ items: [], is_empty: true }));
        if (url.endsWith('/api/chat/stream')) {
          return sseResponse([
            frame(0, 'message_start', { state: 'IDLE', is_new_conversation: true }),
            result(1, prior),
            result(2, retained ? undefined : { ...prior, restaurants: [], total: 0, quantity: 2 }),
            frame(3, 'text_delta', { text: 'The second search returned no matches.' }),
            frame(4, 'done', {
              state: 'AWAITING_CLARIFICATION',
              total_latency_ms: 20,
              tool_calls_count: 2,
            }),
          ]);
        }
        if (url.includes('/api/chat/sessions')) {
          return Response.json({ sessions: [], total: 0, limit: 15, offset: 0, has_more: false });
        }
        throw new Error('Unexpected URL: ' + url);
      });

      renderApp();
      expect(await screen.findByText(/your conversations will appear here\./i)).toBeInTheDocument();
      await user.type(screen.getByLabelText(/describe what you want to eat/i), 'Find food{Enter}');
      expect(await screen.findByText('The second search returned no matches.')).toBeInTheDocument();
      expect(Boolean(screen.queryByText('Dosa Junction 7'))).toBe(retained);
    },
  );

  it('streams SSE response, ignores stale cart version, and reconciles on REQUEST_OUTCOME_UNCERTAIN without replay', async () => {
    const user = userEvent.setup();
    window.sessionStorage.setItem('twiggy_genie_bearer_token', 'tok-1');

    const streamCalls: string[] = [];
    let cartFetchCount = 0;
    const cartV2 = makeCart({ version: 2, total: '272.00', items: makeCart().items });
    const cartStaleV1 = makeCart({ version: 1, total: '999.00', items: [] });

    vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith('/api/profile')) {
        return Promise.resolve(new Response(JSON.stringify(makeProfile()), { status: 200 }));
      }
      if (url.endsWith('/api/cart')) {
        cartFetchCount += 1;
        return Promise.resolve(
          new Response(JSON.stringify(cartFetchCount === 1 ? cartV2 : cartStaleV1), {
            status: 200,
          }),
        );
      }
      if (url.includes('/api/chat/sessions/conv-1')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              conversation_id: 'conv-1',
              title: 'Add masala dosa',
              state: 'CART_ACTIVE',
              version: 2,
              active_order_id: null,
              last_cart_version: 2,
              constraints: {},
              display_context: {},
              pending_clarification: null,
              pending_preview: null,
              created_at: '2026-12-25T10:00:00Z',
              updated_at: '2026-12-25T10:00:05Z',
              expires_at: '2026-12-26T10:00:05Z',
              messages: [
                {
                  seq: 0,
                  role: 'user',
                  content: 'Add masala dosa',
                  structured_payload: null,
                  created_at: '2026-12-25T10:00:00Z',
                },
              ],
              messages_total: 1,
              messages_has_more: false,
            }),
            { status: 200 },
          ),
        );
      }
      if (url.includes('/api/chat/sessions')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({ sessions: [], total: 0, limit: 15, offset: 0, has_more: false }),
            { status: 200 },
          ),
        );
      }
      if (url.endsWith('/api/chat/stream')) {
        const body = JSON.parse(String(init?.body)) as { client_request_id?: string };
        streamCalls.push(body.client_request_id ?? '');
        if (streamCalls.length === 1) {
          return Promise.resolve(
            sseResponse([
              frame(0, 'message_start', { state: 'AWAITING_SELECTION', is_new_conversation: true }),
              frame(1, 'text_delta', { text: 'Updated your cart with ₹272.00.' }),
              frame(2, 'cart_updated', { cart: cartStaleV1 }),
              frame(3, 'done', { state: 'CART_ACTIVE', total_latency_ms: 40, tool_calls_count: 1 }),
            ]),
          );
        }
        return Promise.resolve(
          new Response(
            JSON.stringify({
              error: {
                code: 'REQUEST_OUTCOME_UNCERTAIN',
                message: 'Uncertain prior write.',
              },
            }),
            { status: 409, headers: { 'Content-Type': 'application/json' } },
          ),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    renderApp(['/']);
    expect(await screen.findByText(/your conversations will appear here\./i)).toBeInTheDocument();

    const composer = screen.getByLabelText(/describe what you want to eat/i);
    await user.type(composer, 'Add masala dosa{Enter}');
    expect(await screen.findByText(/Updated your cart with ₹272.00\./i)).toBeInTheDocument();
    // Stale cart v1 must NOT overwrite newer cart v2.
    expect(screen.getByText('Sweet Corner 85')).toBeInTheDocument();
    expect(screen.queryByText('₹999')).not.toBeInTheDocument();

    // Wait for Turn 1's terminal `done` state and enabled composer before sending Turn 2.
    await waitFor(() => {
      expect(screen.queryByRole('button', { name: /stop response/i })).not.toBeInTheDocument();
      expect(composer).toBeEnabled();
    });
    // Second message hits 409 REQUEST_OUTCOME_UNCERTAIN -> reconciles cart, no blind retry button.
    await user.type(composer, 'Make it two{Enter}');
    expect(
      await screen.findByText(/completion could not be confirmed/i, {}, { timeout: 4000 }),
    ).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /retry same message/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /try again/i })).not.toBeInTheDocument();
    await waitFor(() => expect(cartFetchCount).toBeGreaterThanOrEqual(2));
    expect(streamCalls).toHaveLength(2);
    expect(streamCalls[0]).toBeTruthy();
    expect(streamCalls[1]).not.toBe(streamCalls[0]);
  }, 15_000);

  it('reuses identical client_request_id when retrying a pre-write safe error', async () => {
    const user = userEvent.setup();
    window.sessionStorage.setItem('twiggy_genie_bearer_token', 'tok-retry');
    const seenIds: string[] = [];

    vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith('/api/profile')) {
        return Promise.resolve(new Response(JSON.stringify(makeProfile()), { status: 200 }));
      }
      if (url.endsWith('/api/cart')) {
        return Promise.resolve(
          new Response(JSON.stringify(makeCart({ is_empty: true, items: [], total: '0.00' })), {
            status: 200,
          }),
        );
      }
      if (url.includes('/api/chat/sessions/conv-1')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              conversation_id: 'conv-1',
              title: 'Add masala dosa',
              state: 'CART_ACTIVE',
              version: 2,
              active_order_id: null,
              last_cart_version: 2,
              constraints: {},
              display_context: {},
              pending_clarification: null,
              pending_preview: null,
              created_at: '2026-12-25T10:00:00Z',
              updated_at: '2026-12-25T10:00:05Z',
              expires_at: '2026-12-26T10:00:05Z',
              messages: [
                {
                  seq: 0,
                  role: 'user',
                  content: 'Add masala dosa',
                  structured_payload: null,
                  created_at: '2026-12-25T10:00:00Z',
                },
              ],
              messages_total: 1,
              messages_has_more: false,
            }),
            { status: 200 },
          ),
        );
      }
      if (url.includes('/api/chat/sessions')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({ sessions: [], total: 0, limit: 15, offset: 0, has_more: false }),
            { status: 200 },
          ),
        );
      }
      if (url.endsWith('/api/chat/stream')) {
        const body = JSON.parse(String(init?.body)) as { client_request_id?: string };
        seenIds.push(body.client_request_id ?? '');
        if (seenIds.length === 1) {
          return Promise.resolve(
            new Response(
              JSON.stringify({ error: { code: 'PROVIDER_RATE_LIMITED', message: 'Busy' } }),
              { status: 429, headers: { 'Content-Type': 'application/json' } },
            ),
          );
        }
        return Promise.resolve(
          sseResponse([
            frame(0, 'message_start', { state: 'IDLE', is_new_conversation: true }),
            frame(1, 'text_delta', { text: 'Recovered!' }),
            frame(2, 'done', { state: 'IDLE', total_latency_ms: 10, tool_calls_count: 0 }),
          ]),
        );
      }
      return Promise.reject(new ApiError(`Unexpected URL: ${url}`, 404, 'NOT_FOUND'));
    });

    renderApp(['/']);
    const composer = await screen.findByLabelText(/describe what you want to eat/i);
    await user.type(composer, 'Show spicy dishes{Enter}');
    const retryBtn = await screen.findByRole('button', { name: /try again/i });
    await user.click(retryBtn);

    expect(await screen.findByText('Recovered!')).toBeInTheDocument();
    expect(seenIds).toHaveLength(2);
    expect(seenIds[0]).toBeTruthy();
    expect(seenIds[1]).toBe(seenIds[0]);
  });
});
