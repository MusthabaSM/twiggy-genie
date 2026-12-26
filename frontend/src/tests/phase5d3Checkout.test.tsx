import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { domAnimation, LazyMotion, MotionConfig } from 'motion/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AppRoutes } from '../app/AppRouter';
import { ToastProvider } from '../components/feedback/ToastProvider';
import { AuthProvider } from '../features/auth/AuthContext';
import { CartPanelContent } from '../features/cart/CartPanel';
import { RecommendationList } from '../features/chat/FoodRecommendations';
import { ToolActivityDisclosure } from '../features/chat/ToolActivityDisclosure';
import { presentError } from '../lib/errors/errorPresentation';
import { compareMoneyExact, formatPaise, parseMoneyToPaise } from '../lib/formatting';
import type { CartSnapshot, ProfileResponse, SearchStructuredData } from '../types/api';

function makeProfile(overrides: Partial<ProfileResponse> = {}): ProfileResponse {
  return {
    user_id: 'u-5d3',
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
    effective_budget: '300.00',
    remaining_budget: '28.00',
    eta_minutes: 28,
    uses_city_fallback: true,
    compatible_with_profile: true,
    constraint_issues: [],
    order_constraints: {
      budget: null,
      diet: null,
      exclude_allergens: [],
      max_eta_minutes: null,
      preferences: null,
    },
    ...overrides,
  };
}

function sseResponse(frames: string[]) {
  const enc = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const f of frames) controller.enqueue(enc.encode(f));
      controller.close();
    },
  });
  return new Response(body, {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
  });
}

function frame(seq: number, type: string, extra: Record<string, unknown> = {}) {
  return `id: ${seq}\nevent: ${type}\ndata: ${JSON.stringify({
    conversation_id: 'conv-3',
    turn_id: `t-${seq}`,
    seq,
    timestamp: '2026-12-25T16:00:00Z',
    type,
    ...extra,
  })}\n\n`;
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

describe('Phase 5D.3 cart controls, badges, budget boundaries & approval UI', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.sessionStorage.clear();
  });

  it('compares exact integer paise boundaries without floating-point drift', () => {
    expect(compareMoneyExact('1999.99', '2000.00')).toBe(-1);
    expect(compareMoneyExact('2000.00', '2000.00')).toBe(0);
    expect(compareMoneyExact('2000.01', '2000.00')).toBe(1);
    expect(compareMoneyExact('2001.00', '2000.00')).toBe(1);
    expect(formatPaise(parseMoneyToPaise('2000.01')!)).toBe('₹2,000.01');
  });

  it('renders evidence-based recommendation badges honestly for bounded subsets and ties without reordering', () => {
    const data: SearchStructuredData = {
      kind: 'search_results',
      city: 'Bengaluru',
      used_city_fallback: true,
      effective_budget: '300.00',
      quantity: 1,
      total: 10,
      has_more: true,
      restaurants: [
        {
          id: 'R001',
          name: 'First Kitchen',
          city: 'Bengaluru',
          cuisine: 'South Indian',
          rating: '4.1',
          is_open: true,
          eta_minutes: 25,
          delivery_fee: '0.00',
          matching_dish_count: 1,
          matching_dishes: [
            {
              id: 'D0001',
              name: 'Dish A',
              price: '250.00',
              rating: '4.8',
              veg_type: 'veg',
              jain_friendly: false,
              spice_level: 3,
              allergens: [],
              prep_minutes: 10,
              eta_minutes: 25,
              estimated_total: '250.00',
            },
          ],
        },
        {
          id: 'R002',
          name: 'Second Kitchen',
          city: 'Bengaluru',
          cuisine: 'South Indian',
          rating: '4.2',
          is_open: true,
          eta_minutes: 18,
          delivery_fee: '0.00',
          matching_dish_count: 1,
          matching_dishes: [
            {
              id: 'D0002',
              name: 'Dish B',
              price: '180.00',
              rating: '4.2',
              veg_type: 'veg',
              jain_friendly: false,
              spice_level: 3,
              allergens: [],
              prep_minutes: 10,
              eta_minutes: 18,
              estimated_total: '180.00',
            },
          ],
        },
        {
          id: 'R003',
          name: 'Third Kitchen',
          city: 'Bengaluru',
          cuisine: 'South Indian',
          rating: '4.0',
          is_open: true,
          eta_minutes: 18,
          delivery_fee: '0.00',
          matching_dish_count: 1,
          matching_dishes: [
            {
              id: 'D0003',
              name: 'Dish C',
              price: '200.00',
              rating: '4.0',
              veg_type: 'veg',
              jain_friendly: false,
              spice_level: 3,
              allergens: [],
              prep_minutes: 10,
              eta_minutes: 18,
              estimated_total: '200.00',
            },
          ],
        },
      ],
    };

    const { container } = render(<RecommendationList dataList={[data]} onSendMessage={vi.fn()} />);
    const cardIds = Array.from(container.querySelectorAll('[data-restaurant-id]')).map((el) =>
      el.getAttribute('data-restaurant-id'),
    );
    expect(cardIds).toEqual(['R001', 'R002', 'R003']);
    expect(screen.getByText('Highest dish rating here')).toBeInTheDocument();
    expect(screen.getByText('Lowest price here')).toBeInTheDocument();
    expect(screen.getAllByText('Tied fastest here')).toHaveLength(2);
  });

  it('formats concise natural-language budget error copy and mobile tool summary', () => {
    const presented = presentError({
      code: 'BUDGET_EXCEEDED',
      toolName: 'add_to_cart',
      details: {
        attempted_quantity: 2,
        projected_total: '544.00',
        budget: '299.99',
        requested_budget: '300.00',
        budget_strict_under: true,
        over_by: '244.01',
        preserved_quantity: 1,
        preserved_total: '272.00',
      },
      hasActiveCart: true,
    });
    expect(presented.summary).toBe(
      "Two portions would cost ₹544, exceeding your request to stay under ₹300. I've kept one portion in your cart.",
    );
    expect(presented.technicalDetails.some(([k, v]) => k === 'budget' && v === '299.99')).toBe(
      true,
    );

    render(
      <ToolActivityDisclosure
        items={[
          {
            toolCallId: 't1',
            toolName: 'search_restaurants',
            status: 'success',
            latencyMs: 32,
            sanitizedSummary: { restaurants_count: 4, total: 4 },
          },
        ]}
      />,
    );
    expect(screen.getByText('4 matches found')).toBeInTheDocument();
  });

  it('handles interactive cart stepper, removal at qty=1, two-step clear, and budget bar states', async () => {
    const user = userEvent.setup();
    const onQty = vi.fn();
    const onRemove = vi.fn();
    const onClear = vi.fn();
    const onReview = vi.fn();

    const { rerender } = render(
      <CartPanelContent
        profile={makeProfile({ default_budget: '500.00' })}
        cart={makeCart({ total: '272.00', effective_budget: '300.00', remaining_budget: '28.00' })}
        itemCount={1}
        onUpdateQuantity={onQty}
        onRemoveItem={onRemove}
        onClearCart={onClear}
        onReviewOrder={onReview}
      />,
    );

    // Qty === 1 shows Remove button (never negative decrement!).
    expect(screen.getByRole('button', { name: /Remove Kadai Paneer/i })).toBeInTheDocument();
    expect(screen.getByText(/Profile cap ₹500 · Order cap ₹300/i)).toBeInTheDocument();
    expect(screen.getByRole('progressbar', { name: /budget utilization/i })).toHaveAttribute(
      'aria-valuenow',
      '90',
    );
    await user.click(screen.getByRole('button', { name: /Increase quantity/i }));
    expect(onQty).toHaveBeenCalledWith('D1815', 2);

    // Explicit two-step clear cart confirmation.
    await user.click(screen.getByRole('button', { name: 'Clear cart' }));
    expect(onClear).not.toHaveBeenCalled();
    expect(screen.getByText('Clear all items from your cart?')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Keep cart' }));
    expect(onClear).not.toHaveBeenCalled();

    // Exact boundary state.
    rerender(
      <CartPanelContent
        profile={makeProfile({ default_budget: '272.00' })}
        cart={makeCart({ total: '272.00', effective_budget: '272.00', remaining_budget: '0.00' })}
        itemCount={1}
        onUpdateQuantity={onQty}
        onRemoveItem={onRemove}
        onClearCart={onClear}
        onReviewOrder={onReview}
      />,
    );
    expect(screen.getByText('At budget limit')).toBeInTheDocument();
    expect(screen.getByText('₹0 left')).toBeInTheDocument();

    // Zero budget state (no divide-by-zero!).
    rerender(
      <CartPanelContent
        profile={makeProfile({ default_budget: '0.00' })}
        cart={makeCart({ total: '272.00', effective_budget: '0.00', remaining_budget: '-272.00' })}
        itemCount={1}
        onUpdateQuantity={onQty}
        onRemoveItem={onRemove}
        onClearCart={onClear}
        onReviewOrder={onReview}
      />,
    );
    expect(screen.getByText(/₹0 budget limit · over by ₹272/i)).toBeInTheDocument();
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();

    // Closed restaurant disables Review order.
    rerender(
      <CartPanelContent
        profile={makeProfile()}
        cart={makeCart({ is_open: false })}
        itemCount={1}
        onReviewOrder={onReview}
      />,
    );
    expect(screen.getByRole('button', { name: 'Kitchen is closed' })).toBeDisabled();
  });

  it('runs high-value two-stage approval with stage guard and order success verification', async () => {
    const user = userEvent.setup();
    window.sessionStorage.setItem('twiggy_genie_bearer_token', 'tok-hv');
    const highCart = makeCart({
      version: 2,
      subtotal: '2000.01',
      total: '2000.01',
      effective_budget: '5000.00',
      remaining_budget: '2999.99',
      items: [
        {
          dish_id: 'D1815',
          name: 'Feast Platter',
          quantity: 1,
          unit_price: '2000.01',
          line_total: '2000.01',
          prep_minutes: 20,
          veg_type: 'veg',
          jain_friendly: false,
          allergens: [],
          spice_level: 3,
          blocked_reasons: [],
        },
      ],
    });
    const emptyCart = makeCart({
      version: 3,
      is_empty: true,
      items: [],
      subtotal: '0.00',
      total: '0.00',
      remaining_budget: '5000.00',
    });

    const sentPayloads: Record<string, unknown>[] = [];
    let cartCleared = false;
    const expiresFuture = new Date(Date.now() + 5 * 60_000).toISOString();

    vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith('/api/profile')) {
        return Promise.resolve(
          new Response(JSON.stringify(makeProfile({ default_budget: '5000.00' })), { status: 200 }),
        );
      }
      if (url.endsWith('/api/cart')) {
        return Promise.resolve(
          new Response(JSON.stringify(cartCleared ? emptyCart : highCart), { status: 200 }),
        );
      }
      if (url.includes('/api/chat/checkout-status')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              status: 'uncertain',
              correlation_source: 'none',
              conversation_id: 'conv-3',
              order: null,
              pending_preview: null,
              error_code: null,
            }),
            { status: 200 },
          ),
        );
      }
      if (url.endsWith('/api/orders')) {
        return Promise.resolve(
          new Response(JSON.stringify({ orders: [], total: 0 }), { status: 200 }),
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
        const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
        sentPayloads.push(body);
        if (body.message === 'Preview my order') {
          return Promise.resolve(
            sseResponse([
              frame(0, 'message_start', { state: 'CART_ACTIVE', is_new_conversation: true }),
              frame(1, 'order_preview', {
                preview: {
                  preview_ref: 'pref-hv-1',
                  cart_version: 2,
                  restaurant_id: 'R073',
                  restaurant_name: 'Tadka Cafe 73',
                  total: '2000.01',
                  expires_at: expiresFuture,
                  requires_extra_approval: true,
                  stage: 'initial',
                  threshold: '2000.00',
                },
                restaurant_id: 'R073',
                restaurant_name: 'Tadka Cafe 73',
                items: [
                  {
                    dish_id: 'D1815',
                    dish_name: 'Feast Platter',
                    unit_price: '2000.01',
                    quantity: 1,
                    line_total: '2000.01',
                  },
                ],
                subtotal: '2000.01',
                delivery_fee: '0.00',
                platform_fee: '0.00',
                tax: '0.00',
                total: '2000.01',
                delivery_address: '12 MG Road',
                city: 'Bengaluru',
                uses_city_fallback: true,
                estimated_eta_minutes: 28,
                effective_budget: '5000.00',
                remaining_budget: '2999.99',
                effective_diet: 'veg',
                excluded_allergens: ['peanut'],
                approval_instructions: 'Two confirmations required.',
              }),
              frame(2, 'done', {
                state: 'AWAITING_CONFIRMATION',
                total_latency_ms: 40,
                tool_calls_count: 1,
              }),
            ]),
          );
        }
        const action = body.approval_action as { type: string; preview_ref: string };
        if (action?.type === 'confirm_order') {
          return Promise.resolve(
            sseResponse([
              frame(0, 'extra_approval_required', {
                preview_ref: 'pref-hv-1',
                total: '2000.01',
                threshold: '2000.00',
                expires_at: expiresFuture,
                prompt: 'Second confirmation required.',
              }),
              frame(1, 'done', {
                state: 'AWAITING_EXTRA_APPROVAL',
                total_latency_ms: 30,
                tool_calls_count: 1,
              }),
            ]),
          );
        }
        if (action?.type === 'confirm_high_value') {
          cartCleared = true;
          return Promise.resolve(
            sseResponse([
              frame(0, 'order_placed', {
                order_id: '12345678-1234-1234-1234-1234567890ab',
                status: 'PLACED',
                restaurant_name: 'Tadka Cafe 73',
                total: '2000.01',
                estimated_eta_minutes: 28,
                delivery_address: '12 MG Road',
                extra_approval_confirmed: true,
                placed_at: '2026-12-25T16:00:05Z',
              }),
              frame(1, 'cart_updated', { cart: emptyCart }),
              frame(2, 'done', {
                state: 'ORDER_PLACED',
                total_latency_ms: 45,
                tool_calls_count: 2,
              }),
            ]),
          );
        }
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    renderApp(['/']);
    await screen.findByText('Feast Platter');

    await user.click(screen.getByRole('button', { name: 'Review order' }));
    expect(
      await screen.findByRole('button', { name: /Continue to final confirmation · ₹2,000\.01/i }),
    ).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent('confirmation_id');
    expect(document.body).not.toHaveTextContent('extra_approval_token');

    await user.click(
      screen.getByRole('button', { name: /Continue to final confirmation · ₹2,000\.01/i }),
    );
    const stage2Btn = await screen.findByRole('button', { name: 'Confirm ₹2,000.01 order' });
    // Stage 2 starts temporarily guarded so a rapid double-click cannot pass both stages.
    expect(stage2Btn).toBeDisabled();
    expect(sentPayloads[1]?.message).toBeUndefined();
    expect(sentPayloads[1]?.approval_action).toEqual({
      type: 'confirm_order',
      preview_ref: 'pref-hv-1',
    });

    await waitFor(() => expect(stage2Btn).toBeEnabled(), { timeout: 1500 });
    await user.click(stage2Btn);
    expect(await screen.findByText('Simulated order placed')).toBeInTheDocument();
    expect(screen.getByText(/Confirmed with two-step high-value approval/i)).toBeInTheDocument();
    expect(screen.getByText(/Your cart has been cleared/i)).toBeInTheDocument();
    expect(sentPayloads[2]?.client_request_id).not.toBe(sentPayloads[1]?.client_request_id);
  });

  it('pauses placement on uncertain order outcome and blocks overlength messages without clearing', async () => {
    const user = userEvent.setup();
    window.sessionStorage.setItem('twiggy_genie_bearer_token', 'tok-unc');
    const cart = makeCart();
    const expiresFuture = new Date(Date.now() + 5 * 60_000).toISOString();
    let streamCount = 0;

    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input);
      if (url.endsWith('/api/profile')) {
        return Promise.resolve(new Response(JSON.stringify(makeProfile()), { status: 200 }));
      }
      if (url.endsWith('/api/cart')) {
        return Promise.resolve(new Response(JSON.stringify(cart), { status: 200 }));
      }
      if (url.includes('/api/chat/checkout-status')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              status: 'uncertain',
              correlation_source: 'none',
              conversation_id: 'conv-3',
              order: null,
              pending_preview: null,
              error_code: null,
            }),
            { status: 200 },
          ),
        );
      }
      if (url.endsWith('/api/orders')) {
        return Promise.resolve(
          new Response(JSON.stringify({ orders: [], total: 0 }), { status: 200 }),
        );
      }
      if (url.includes('/api/chat/sessions/conv-3')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              conversation_id: 'conv-3',
              title: 'Order',
              state: 'CART_ACTIVE',
              version: 2,
              active_order_id: null,
              last_cart_version: 1,
              constraints: {},
              display_context: {},
              pending_clarification: null,
              pending_preview: null,
              created_at: '2026-12-25T16:00:00Z',
              updated_at: '2026-12-25T16:00:00Z',
              expires_at: '2026-12-26T16:00:00Z',
              messages: [],
              messages_total: 0,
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
        streamCount += 1;
        if (streamCount === 1) {
          return Promise.resolve(
            sseResponse([
              frame(0, 'message_start', { state: 'CART_ACTIVE', is_new_conversation: true }),
              frame(1, 'order_preview', {
                preview: {
                  preview_ref: 'pref-u1',
                  cart_version: 1,
                  restaurant_id: 'R073',
                  restaurant_name: 'Tadka Cafe 73',
                  total: '272.00',
                  expires_at: expiresFuture,
                  requires_extra_approval: false,
                  stage: 'initial',
                  threshold: '2000.00',
                },
                restaurant_id: 'R073',
                restaurant_name: 'Tadka Cafe 73',
                items: [
                  {
                    dish_id: 'D1815',
                    dish_name: 'Kadai Paneer (Regular)',
                    unit_price: '272.00',
                    quantity: 1,
                    line_total: '272.00',
                  },
                ],
                subtotal: '272.00',
                delivery_fee: '0.00',
                platform_fee: '0.00',
                tax: '0.00',
                total: '272.00',
                delivery_address: '12 MG Road',
                city: 'Bengaluru',
                uses_city_fallback: true,
                estimated_eta_minutes: 28,
                approval_instructions: 'Confirm explicitly.',
              }),
              frame(2, 'done', {
                state: 'AWAITING_CONFIRMATION',
                total_latency_ms: 20,
                tool_calls_count: 1,
              }),
            ]),
          );
        }
        return Promise.reject(new TypeError('Failed to fetch'));
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    renderApp(['/']);
    await screen.findByText('Kadai Paneer (Regular)');

    // 2,001-character draft stays intact and cannot send.
    const composer = screen.getByLabelText(/describe what you want to eat/i);
    const overText = 'a'.repeat(2001);
    await act(async () => {
      fireEvent.change(composer, { target: { value: overText } });
    });
    expect(screen.getByText(/Keep your message within 2,000 characters/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Send message to Genie/i })).toBeDisabled();
    expect((composer as HTMLTextAreaElement).value).toHaveLength(2001);

    // Uncertain outcome during confirm_order pauses placement and offers read-only status check.
    await user.click(screen.getByRole('button', { name: 'Review order' }));
    const confirmBtn = await screen.findByRole('button', { name: 'Confirm order · ₹272' });
    await user.click(confirmBtn);
    expect(await screen.findByText("We couldn't verify your order status")).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Check latest status' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Confirm order/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Retry/i })).not.toBeInTheDocument();
    expect(streamCount).toBe(2);
  });
});
