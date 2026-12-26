import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { domAnimation, LazyMotion, MotionConfig } from 'motion/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AppRoutes } from '../app/AppRouter';
import { ToastProvider } from '../components/feedback/ToastProvider';
import { AuthProvider } from '../features/auth/AuthContext';
import type {
  CartSnapshot,
  OrderListResponse,
  ProfileResponse,
  TrackOrderResult,
} from '../types/api';

const ORDER_1 = '11111111-1111-4111-8111-111111111111';
const ORDER_2 = '22222222-2222-4222-8222-222222222222';
const ORDER_3 = '33333333-3333-4333-8333-333333333333';

function makeProfile(id = 'u-orders-1'): ProfileResponse {
  return {
    user_id: id,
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
    default_budget: '5000.00',
  };
}

function makeEmptyCart(): CartSnapshot {
  return {
    cart_id: 'cart-empty',
    version: 3,
    restaurant_id: null,
    restaurant_name: null,
    is_open: null,
    items: [],
    is_empty: true,
    subtotal: '0.00',
    delivery_fee: '0.00',
    platform_fee: '0.00',
    tax: '0.00',
    total: '0.00',
    effective_budget: '5000.00',
    remaining_budget: '5000.00',
    eta_minutes: null,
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
  };
}

function makeDetail(overrides: Partial<TrackOrderResult> = {}): TrackOrderResult {
  return {
    order_id: ORDER_1,
    restaurant: { id: 'R073', name: 'Tadka Cafe 73', city: 'Bengaluru', cuisine: 'North Indian' },
    status: 'ACCEPTED',
    is_terminal: false,
    can_cancel: true,
    delivery_address: '12 MG Road, Indiranagar',
    delivery_lat: '12.96800000',
    delivery_lng: '77.58710000',
    delivery_uses_fallback: true,
    special_instructions: 'Ring the bell once',
    preferences_snapshot: 'Veg · No peanuts',
    items: [
      {
        dish_id: 'D1815',
        restaurant_id: 'R073',
        dish_name: 'Kadai Paneer (Regular)',
        unit_price: '272.00',
        quantity: 2,
        line_total: '544.00',
      },
    ],
    subtotal: '544.00',
    delivery_fee: '0.00',
    platform_fee: '0.00',
    tax: '0.00',
    total: '544.00',
    extra_approval_confirmed: true,
    placed_at: '2026-12-26T08:00:00Z',
    cancelled_at: null,
    estimate: {
      estimated_eta_minutes: 28,
      eta_remaining_minutes: 19,
      estimated_delivery_at: '2026-12-26T08:28:00Z',
      uses_city_fallback: true,
      note: 'Snapshot estimate captured at checkout.',
    },
    timeline: [
      { status: 'PLACED', occurred_at: '2026-12-26T08:00:00Z', reason: null },
      { status: 'ACCEPTED', occurred_at: '2026-12-26T08:01:00Z', reason: null },
    ],
    ...overrides,
  };
}

function renderApp(initialPath = '/orders') {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return {
    queryClient,
    ...render(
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
    ),
  };
}

describe('Phase 5D.4 order history, live tracking & cancellation', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.sessionStorage.clear();
    window.sessionStorage.setItem('twiggy_genie_bearer_token', 'tok-5d4');
  });

  it('renders empty state cleanly on /orders', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/api/profile'))
          return new Response(JSON.stringify(makeProfile()), { status: 200 });
        if (url.endsWith('/api/cart'))
          return new Response(JSON.stringify(makeEmptyCart()), { status: 200 });
        if (url.includes('/api/chat/sessions')) {
          return new Response(
            JSON.stringify({ sessions: [], total: 0, limit: 15, offset: 0, has_more: false }),
            { status: 200 },
          );
        }
        if (url.endsWith('/api/orders')) {
          return new Response(
            JSON.stringify({ orders: [], total: 0 } satisfies OrderListResponse),
            {
              status: 200,
            },
          );
        }
        return new Response('{}', { status: 404 });
      }),
    );

    renderApp('/orders');
    expect(await screen.findByText('No orders yet', {}, { timeout: 5000 })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Ask Genie for meal ideas/i })).toBeInTheDocument();
  });

  it('groups active & previous orders and gates Cancel strictly on can_cancel', async () => {
    const listPayload: OrderListResponse = {
      total: 3,
      orders: [
        {
          order_id: ORDER_1,
          restaurant: {
            id: 'R073',
            name: 'Tadka Cafe 73',
            city: 'Bengaluru',
            cuisine: 'North Indian',
          },
          status: 'ACCEPTED',
          is_terminal: false,
          can_cancel: true,
          item_count: 2,
          total: '544.00',
          placed_at: '2026-12-26T08:10:00Z',
          cancelled_at: null,
        },
        {
          order_id: ORDER_2,
          restaurant: {
            id: 'R012',
            name: 'Spice Route',
            city: 'Bengaluru',
            cuisine: 'South Indian',
          },
          status: 'PREPARING',
          is_terminal: false,
          can_cancel: false,
          item_count: 1,
          total: '240.00',
          placed_at: '2026-12-26T08:05:00Z',
          cancelled_at: null,
        },
        {
          order_id: ORDER_3,
          restaurant: {
            id: 'R019',
            name: 'Dosa Corner',
            city: 'Bengaluru',
            cuisine: 'South Indian',
          },
          status: 'DELIVERED',
          is_terminal: true,
          can_cancel: false,
          item_count: 3,
          total: '610.00',
          placed_at: '2026-12-25T18:00:00Z',
          cancelled_at: null,
        },
      ],
    };

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/api/profile'))
          return new Response(JSON.stringify(makeProfile()), { status: 200 });
        if (url.endsWith('/api/cart'))
          return new Response(JSON.stringify(makeEmptyCart()), { status: 200 });
        if (url.includes('/api/chat/sessions')) {
          return new Response(
            JSON.stringify({ sessions: [], total: 0, limit: 15, offset: 0, has_more: false }),
            { status: 200 },
          );
        }
        if (url.endsWith('/api/orders'))
          return new Response(JSON.stringify(listPayload), { status: 200 });
        return new Response('{}', { status: 404 });
      }),
    );

    renderApp('/orders');
    expect(
      await screen.findByText(/Active orders \(2\)/i, {}, { timeout: 5000 }),
    ).toBeInTheDocument();
    expect(screen.getByText(/Previous orders \(1\)/i)).toBeInTheDocument();
    // Only ORDER_1 has can_cancel=true
    expect(screen.getAllByRole('button', { name: 'Cancel order' })).toHaveLength(1);
    expect(screen.getAllByRole('button', { name: 'Track order' })).toHaveLength(2);
    expect(screen.getByRole('button', { name: 'View details' })).toBeInTheDocument();
  });

  it('renders immutable snapshot, reached-only timestamps, and handles CANCELLATION_NOT_ELIGIBLE race', async () => {
    let detail = makeDetail();
    let cancelCalls = 0;

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith('/api/profile'))
          return new Response(JSON.stringify(makeProfile()), { status: 200 });
        if (url.endsWith('/api/cart'))
          return new Response(JSON.stringify(makeEmptyCart()), { status: 200 });
        if (url.includes('/api/chat/sessions')) {
          return new Response(
            JSON.stringify({ sessions: [], total: 0, limit: 15, offset: 0, has_more: false }),
            { status: 200 },
          );
        }
        if (url.endsWith(`/api/orders/${ORDER_1}/cancel`) && init?.method === 'POST') {
          cancelCalls += 1;
          detail = makeDetail({
            status: 'PREPARING',
            can_cancel: false,
            timeline: [
              { status: 'PLACED', occurred_at: '2026-12-26T08:00:00Z', reason: null },
              { status: 'ACCEPTED', occurred_at: '2026-12-26T08:01:00Z', reason: null },
              { status: 'PREPARING', occurred_at: '2026-12-26T08:02:00Z', reason: null },
            ],
          });
          return new Response(
            JSON.stringify({
              error: {
                code: 'CANCELLATION_NOT_ELIGIBLE',
                message: 'Order is now PREPARING.',
              },
            }),
            { status: 409 },
          );
        }
        if (url.endsWith(`/api/orders/${ORDER_1}`)) {
          return new Response(JSON.stringify(detail), { status: 200 });
        }
        if (url.endsWith('/api/orders')) {
          return new Response(JSON.stringify({ orders: [], total: 0 }), { status: 200 });
        }
        return new Response('{}', { status: 404 });
      }),
    );

    const user = userEvent.setup();
    renderApp(`/orders/${ORDER_1}`);

    expect(await screen.findByText('Tadka Cafe 73', {}, { timeout: 5000 })).toBeInTheDocument();
    expect(screen.getByText('Kadai Paneer (Regular)')).toBeInTheDocument();
    expect(screen.getByText('Ring the bell once')).toBeInTheDocument();
    expect(screen.getByText('Veg · No peanuts')).toBeInTheDocument();
    expect(screen.getByText(/two-step high-value approval/i)).toBeInTheDocument();
    // Unreached future steps show "Pending" (never fabricated timestamps).
    expect(screen.getAllByText('Pending')).toHaveLength(3);

    await user.click(screen.getByRole('button', { name: 'Cancel order' }));
    const reasonBox = await screen.findByLabelText(/Reason/i);
    await user.type(reasonBox, 'Ordered by mistake');
    await user.click(screen.getByRole('button', { name: 'Confirm cancellation' }));

    expect(
      await screen.findByText(/moved into preparation or beyond and can no longer be cancelled/i),
    ).toBeInTheDocument();
    expect(cancelCalls).toBe(1);
    await waitFor(() => {
      expect(screen.getAllByText('Preparing your food').length).toBeGreaterThanOrEqual(1);
    });
  });

  it('shows Invalid order link and Order not found cleanly without cross-user leak', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/api/profile'))
          return new Response(JSON.stringify(makeProfile()), { status: 200 });
        if (url.endsWith('/api/cart'))
          return new Response(JSON.stringify(makeEmptyCart()), { status: 200 });
        if (url.includes('/api/chat/sessions')) {
          return new Response(
            JSON.stringify({ sessions: [], total: 0, limit: 15, offset: 0, has_more: false }),
            { status: 200 },
          );
        }
        return new Response(
          JSON.stringify({ error: { code: 'ORDER_NOT_FOUND', message: 'Order not found.' } }),
          { status: 404 },
        );
      }),
    );

    const { unmount } = renderApp('/orders/not-a-valid-uuid');
    expect(
      await screen.findByText('Invalid order link', {}, { timeout: 5000 }),
    ).toBeInTheDocument();
    unmount();

    renderApp(`/orders/${ORDER_3}`);
    expect(await screen.findByText('Order not found', {}, { timeout: 5000 })).toBeInTheDocument();
  });

  it('renders Track order button on persisted placed_order message and pauses polling when hidden', async () => {
    const convId = 'conv-placed-5d4';
    let orderGetCount = 0;

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/api/profile'))
          return new Response(JSON.stringify(makeProfile()), { status: 200 });
        if (url.endsWith('/api/cart'))
          return new Response(JSON.stringify(makeEmptyCart()), { status: 200 });
        if (url.includes('/api/chat/sessions?')) {
          return new Response(
            JSON.stringify({ sessions: [], total: 0, limit: 15, offset: 0, has_more: false }),
            { status: 200 },
          );
        }
        if (url.includes(`/api/chat/sessions/${convId}`)) {
          return new Response(
            JSON.stringify({
              conversation_id: convId,
              title: 'Placed order',
              state: 'ORDER_PLACED',
              version: 4,
              active_order_id: ORDER_1,
              last_cart_version: 3,
              constraints: {},
              display_context: {},
              pending_clarification: null,
              pending_preview: null,
              created_at: '2026-12-26T08:00:00Z',
              updated_at: '2026-12-26T08:00:00Z',
              expires_at: '2026-12-27T08:00:00Z',
              messages: [
                {
                  seq: 0,
                  role: 'assistant',
                  content: 'Simulated order placed!',
                  structured_payload: {
                    placed_order: {
                      order_id: ORDER_1,
                      status: 'PLACED',
                      restaurant_name: 'Tadka Cafe 73',
                      total: '544.00',
                    },
                  },
                  created_at: '2026-12-26T08:00:01Z',
                },
              ],
              messages_total: 1,
              messages_has_more: false,
            }),
            { status: 200 },
          );
        }
        if (url.endsWith(`/api/orders/${ORDER_1}`)) {
          orderGetCount += 1;
          return new Response(
            JSON.stringify(
              makeDetail({ status: 'DELIVERED', is_terminal: true, can_cancel: false }),
            ),
            {
              status: 200,
            },
          );
        }
        if (url.endsWith('/api/orders')) {
          return new Response(JSON.stringify({ orders: [], total: 0 }), { status: 200 });
        }
        return new Response('{}', { status: 404 });
      }),
    );

    const user = userEvent.setup();
    renderApp(`/c/${convId}`);

    const trackBtn = await screen.findByRole('button', { name: 'Track order' }, { timeout: 5000 });
    await user.click(trackBtn);
    expect(
      await screen.findByTestId('order-status-badge', {}, { timeout: 5000 }),
    ).toHaveTextContent('Delivered');
    expect(orderGetCount).toBe(1);

    // Terminal order stops polling; toggling hidden/visible does not trigger extra polls.
    await act(async () => {
      Object.defineProperty(document, 'hidden', { configurable: true, value: true });
      document.dispatchEvent(new Event('visibilitychange'));
      Object.defineProperty(document, 'hidden', { configurable: true, value: false });
      document.dispatchEvent(new Event('visibilitychange'));
    });
    expect(orderGetCount).toBe(1);
  }, 15000);

  it('renders dish previews, dialog line items, simplified cancelled timeline, and second-level timestamps', async () => {
    const cancelledDetail = makeDetail({
      order_id: ORDER_2,
      status: 'CANCELLED',
      is_terminal: true,
      can_cancel: false,
      cancelled_at: '2026-12-26T08:00:18Z',
      items: [
        {
          dish_id: 'D1001',
          restaurant_id: 'R073',
          dish_name: 'Medu Vada (Large)',
          unit_price: '120.00',
          quantity: 2,
          line_total: '240.00',
        },
      ],
      timeline: [
        { status: 'PLACED', occurred_at: '2026-12-26T08:00:02Z', reason: null },
        { status: 'CANCELLED', occurred_at: '2026-12-26T08:00:18Z', reason: 'Changed plans' },
      ],
    });

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/api/profile'))
          return new Response(JSON.stringify(makeProfile()), { status: 200 });
        if (url.endsWith('/api/cart'))
          return new Response(JSON.stringify(makeEmptyCart()), { status: 200 });
        if (url.includes('/api/chat/sessions')) {
          return new Response(
            JSON.stringify({ sessions: [], total: 0, limit: 15, offset: 0, has_more: false }),
            { status: 200 },
          );
        }
        if (url.endsWith(`/api/orders/${ORDER_2}`)) {
          return new Response(JSON.stringify(cancelledDetail), { status: 200 });
        }
        if (url.endsWith('/api/orders')) {
          return new Response(
            JSON.stringify({
              total: 1,
              orders: [
                {
                  order_id: ORDER_1,
                  restaurant: {
                    id: 'R073',
                    name: 'Tadka Cafe 73',
                    city: 'Bengaluru',
                    cuisine: 'North Indian',
                  },
                  status: 'PLACED',
                  is_terminal: false,
                  can_cancel: true,
                  item_count: 3,
                  items_preview: [
                    { dish_name: 'Medu Vada (Large)', quantity: 2 },
                    { dish_name: 'Filter Coffee', quantity: 1 },
                  ],
                  estimated_eta_minutes: 32,
                  eta_remaining_minutes: 30,
                  total: '310.00',
                  placed_at: '2026-12-26T08:00:00Z',
                  cancelled_at: null,
                },
              ],
            } satisfies OrderListResponse),
            { status: 200 },
          );
        }
        return new Response('{}', { status: 404 });
      }),
    );

    const user = userEvent.setup();
    const { unmount } = renderApp('/orders');
    expect(
      await screen.findByText(/Medu Vada \(Large\) × 2, Filter Coffee × 1/i, {}, { timeout: 5000 }),
    ).toBeInTheDocument();
    expect(screen.getByText(/~30 min est\./i)).toBeInTheDocument();
    expect(screen.getByText(/past orders and receipts/i)).toBeInTheDocument();

    // Opening CancelOrderDialog from /orders shows historical dish names & quantities.
    await user.click(screen.getByRole('button', { name: 'Cancel order' }));
    expect(await screen.findByText('Filter Coffee')).toBeInTheDocument();
    expect(screen.getByText('× 2')).toBeInTheDocument();
    unmount();

    // Cancelled order detail renders reached stage + Cancelled only (zero unreached future steps).
    renderApp(`/orders/${ORDER_2}`);
    expect(await screen.findByText('Order summary', {}, { timeout: 5000 })).toBeInTheDocument();
    expect(screen.getByText('Order total')).toBeInTheDocument();
    expect(screen.getByText('Order placed')).toBeInTheDocument();
    expect(screen.queryByText('Preparing your food')).not.toBeInTheDocument();
    expect(screen.queryByText('Out for delivery')).not.toBeInTheDocument();
    expect(screen.queryByText('Delivered')).not.toBeInTheDocument();
    expect(screen.queryByText('Not reached')).not.toBeInTheDocument();
    // Seconds displayed because PLACED and CANCELLED fall inside the same minute.
    expect(screen.getByText(/:02/)).toBeInTheDocument();
    expect(screen.getByText(/:18/)).toBeInTheDocument();
  });
});
