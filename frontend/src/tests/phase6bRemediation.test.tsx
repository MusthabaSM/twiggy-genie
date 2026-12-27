import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { domAnimation, LazyMotion, MotionConfig } from 'motion/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AppRoutes } from '../app/AppRouter';
import { ToastProvider } from '../components/feedback/ToastProvider';
import { AuthProvider } from '../features/auth/AuthContext';
import type { CartSnapshot, ProfileResponse } from '../types/api';

function makeProfile(): ProfileResponse {
  return {
    user_id: 'u-6b',
    email: 'tester@example.com',
    is_eval: false,
    full_name: 'Tester',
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

function makeCart(): CartSnapshot {
  return {
    cart_id: 'cart-6b',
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
    effective_budget: '500.00',
    remaining_budget: '228.00',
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
  };
}

function sseFrame(seq: number, type: string, extra: Record<string, unknown> = {}) {
  return `id: ${seq}\nevent: ${type}\ndata: ${JSON.stringify({
    conversation_id: 'conv-6b',
    turn_id: `t-${seq}`,
    seq,
    timestamp: '2026-12-27T10:00:00Z',
    type,
    ...extra,
  })}\n\n`;
}

function renderApp() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <LazyMotion features={domAnimation}>
      <MotionConfig reducedMotion="user">
        <QueryClientProvider client={qc}>
          <ToastProvider>
            <AuthProvider>
              <MemoryRouter initialEntries={['/']}>
                <AppRoutes />
              </MemoryRouter>
            </AuthProvider>
          </ToastProvider>
        </QueryClientProvider>
      </MotionConfig>
    </LazyMotion>,
  );
}

describe('Phase 6B streaming UI overlap guard', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.sessionStorage.clear();
  });

  it('disables Review order while chat SSE response is streaming and re-enables on done', async () => {
    window.sessionStorage.setItem('twiggy_genie_bearer_token', 'tok-6b');
    const enc = new TextEncoder();
    let streamController: ReadableStreamDefaultController<Uint8Array> | null = null;

    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input);
      if (url.endsWith('/api/profile')) {
        return Promise.resolve(new Response(JSON.stringify(makeProfile()), { status: 200 }));
      }
      if (url.endsWith('/api/cart')) {
        return Promise.resolve(new Response(JSON.stringify(makeCart()), { status: 200 }));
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
        const body = new ReadableStream<Uint8Array>({
          start(controller) {
            streamController = controller;
            controller.enqueue(
              enc.encode(
                sseFrame(0, 'message_start', { state: 'CART_ACTIVE', is_new_conversation: true }),
              ),
            );
          },
        });
        return Promise.resolve(
          new Response(body, {
            status: 200,
            headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
          }),
        );
      }
      return Promise.reject(new Error(`Unexpected fetch: ${url}`));
    });

    const user = userEvent.setup();
    renderApp();

    const reviewBtn = await screen.findByRole('button', { name: 'Review order' });
    expect(reviewBtn).toBeEnabled();

    const input = await screen.findByLabelText('Describe what you want to eat');
    await user.type(input, 'Suggest spicy starters{Enter}');

    await waitFor(() => expect(reviewBtn).toBeDisabled());

    streamController!.enqueue(enc.encode(sseFrame(1, 'text_delta', { text: 'Sure!' })));
    streamController!.enqueue(
      enc.encode(
        sseFrame(2, 'done', { state: 'CART_ACTIVE', total_latency_ms: 50, tool_calls_count: 0 }),
      ),
    );
    streamController!.close();

    await waitFor(() => expect(reviewBtn).toBeEnabled());
  });
});
