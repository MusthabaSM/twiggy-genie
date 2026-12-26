import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { domAnimation, LazyMotion, MotionConfig } from 'motion/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AppRoutes } from '../app/AppRouter';
import { ErrorPresentationCard } from '../components/feedback/ErrorPresentationCard';
import { ToastProvider, ToastRouteWatcher, useToast } from '../components/feedback/ToastProvider';
import { AuthProvider } from '../features/auth/AuthContext';
import { presentError } from '../lib/errors/errorPresentation';
import type { CartSnapshot, ProfileResponse } from '../types/api';

function makeProfile(overrides: Partial<ProfileResponse> = {}): ProfileResponse {
  return {
    user_id: 'u-5d21',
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

function makeEmptyCart(): CartSnapshot {
  return {
    cart_id: null,
    version: 0,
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
    effective_budget: '300.00',
    remaining_budget: '300.00',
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

describe('Phase 5D.2.1 quality, UX & technical remediation', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.sessionStorage.clear();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('maps all 17 error classes to human titles without raw uppercase codes in primary copy', () => {
    const codes = [
      'BUDGET_EXCEEDED',
      'DIET_VIOLATION',
      'ALLERGEN_VIOLATION',
      'CLOSED_RESTAURANT',
      'CROSS_RESTAURANT_CART',
      'ETA_EXCEEDED',
      'UNAVAILABLE',
      'EMPTY_CART',
      'INVALID_QUANTITY',
      'CART_MODIFIED',
      'CONFIRMATION_EXPIRED',
      'UNAUTHENTICATED',
      'TURN_CONFLICT',
      'PROVIDER_RATE_LIMITED',
      'STREAM_INTERRUPTED',
      'REQUEST_OUTCOME_UNCERTAIN',
      'SERVICE_UNAVAILABLE',
    ];
    for (const code of codes) {
      const p = presentError({ code, hasActiveCart: true });
      expect(p.title).not.toMatch(/[A-Z]{2,}_[A-Z]{2,}/);
      expect(p.summary).not.toMatch(/[A-Z]{2,}_[A-Z]{2,}/);
      expect(p.technicalCode).toBe(code);
    }
  });

  it('renders verified budget-exceeded details, actions, and expandable technical disclosure', async () => {
    const user = userEvent.setup();
    const onAction = vi.fn();
    const presented = presentError({
      code: 'BUDGET_EXCEEDED',
      toolName: 'add_to_cart',
      details: {
        dish_name: 'Kadai Paneer (Regular)',
        attempted_quantity: 2,
        projected_total: '544.00',
        budget: '299.99',
        over_by: '244.01',
        preserved_quantity: 1,
        preserved_total: '272.00',
        token: 'never-show',
      },
      hasActiveCart: true,
    });

    render(<ErrorPresentationCard presented={presented} onAction={onAction} />);
    expect(screen.getByText('Over your active budget')).toBeInTheDocument();
    expect(
      screen.getByText(
        "Two portions of Kadai Paneer (Regular) would cost ₹544, exceeding your active budget of ₹299.99. I've kept one portion in your cart.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText(/Current cart: 1 item · ₹272/i)).toBeInTheDocument();
    expect(screen.queryByText(/BUDGET_EXCEEDED/)).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Keep 1' }));
    expect(onAction).toHaveBeenCalledWith('keep_current');

    await user.click(screen.getByRole('button', { name: /technical details/i }));
    expect(screen.getByText(/code: BUDGET_EXCEEDED/i)).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent('never-show');
  });

  it('restores structured recommendation cards and tool activity from history without raw ID dump', async () => {
    const user = userEvent.setup();
    window.sessionStorage.setItem('twiggy_genie_bearer_token', 'tok-hist');

    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input);
      if (url.endsWith('/api/profile')) {
        return Promise.resolve(new Response(JSON.stringify(makeProfile()), { status: 200 }));
      }
      if (url.endsWith('/api/cart')) {
        return Promise.resolve(new Response(JSON.stringify(makeEmptyCart()), { status: 200 }));
      }
      if (url.includes('/api/chat/sessions/conv-h1')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              conversation_id: 'conv-h1',
              title: 'Spicy veg under ₹300',
              state: 'AWAITING_SELECTION',
              version: 2,
              active_order_id: null,
              last_cart_version: 0,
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
                  content: 'Spicy veg under ₹300',
                  structured_payload: null,
                  created_at: '2026-12-25T10:00:00Z',
                },
                {
                  seq: 1,
                  role: 'assistant',
                  content:
                    'Here are matching options.\n\nVerified options:\nFound 1 matching option(s):\n1. Mysore Masala Dosa [D2114] — Sweet Corner 85 [R085] (Restaurant rating: 4.6/5, Dish rating: 4.7/5) | ₹272.00 | Spice: 4/5 | ETA: 19 min | Allergens: none',
                  structured_payload: {
                    conversational_summary: 'I found 1 option matching your selected preferences.',
                    tool_activity: [
                      {
                        tool_call_id: 'tc-1',
                        tool_name: 'search_restaurants',
                        status: 'success',
                        latency_ms: 44,
                        sanitized_args: { city: 'Bengaluru' },
                        sanitized_summary: { restaurants_count: 1, total: 1 },
                      },
                    ],
                    recommendations: [
                      {
                        kind: 'search_results',
                        city: 'Bengaluru',
                        used_city_fallback: true,
                        effective_budget: '299.99',
                        quantity: 1,
                        total: 1,
                        has_more: false,
                        summary_text: 'I found 1 option matching your selected preferences.',
                        restaurants: [
                          {
                            id: 'R085',
                            name: 'Sweet Corner 85',
                            city: 'Bengaluru',
                            cuisine: 'South Indian',
                            rating: '4.6',
                            is_open: true,
                            eta_minutes: 19,
                            delivery_fee: '0.00',
                            matching_dish_count: 1,
                            matching_dishes: [
                              {
                                id: 'D2114',
                                name: 'Mysore Masala Dosa',
                                price: '272.00',
                                rating: '4.7',
                                veg_type: 'veg',
                                jain_friendly: false,
                                spice_level: 4,
                                allergens: [],
                                prep_minutes: 10,
                                eta_minutes: 19,
                                estimated_total: '272.00',
                              },
                            ],
                          },
                        ],
                      },
                    ],
                  },
                  created_at: '2026-12-25T10:00:04Z',
                },
              ],
              messages_total: 2,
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
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    renderApp(['/c/conv-h1']);
    expect(
      await screen.findByText(
        'I found 1 option matching your selected preferences.',
        {},
        { timeout: 4000 },
      ),
    ).toBeInTheDocument();
    expect(screen.getByText('Mysore Masala Dosa')).toBeInTheDocument();
    expect(screen.getByText('Saved result')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: /Found 1 matching kitchen.*44 ms/i }),
    ).toBeInTheDocument();

    // Primary UI hides raw IDs and duplicated prose dump!
    expect(screen.queryByText(/Verified options:/)).not.toBeInTheDocument();
    expect(screen.queryByText(/\[D2114\]/)).not.toBeInTheDocument();

    // Collapsed verification record inside tool details retains authoritative IDs.
    await user.click(screen.getByRole('button', { name: /Found 1 matching kitchen/i }));
    await user.click(screen.getByText(/Verification record \(includes IDs\)/i));
    expect(screen.getByText(/\[D2114\]/)).toBeInTheDocument();
  });

  it('aborts in-flight cart and session requests before calling logout API', async () => {
    const user = userEvent.setup();
    window.sessionStorage.setItem('twiggy_genie_bearer_token', 'tok-logout');

    const callOrder: string[] = [];
    let cartAbortedBeforeLogout = false;
    let sessionsAbortedBeforeLogout = false;
    let logoutCalled = false;

    vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith('/api/profile')) {
        return Promise.resolve(new Response(JSON.stringify(makeProfile()), { status: 200 }));
      }
      if (url.endsWith('/api/cart')) {
        callOrder.push('cart-start');
        return new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => {
            if (!logoutCalled) cartAbortedBeforeLogout = true;
            reject(new DOMException('Aborted', 'AbortError'));
          });
        });
      }
      if (url.includes('/api/chat/sessions')) {
        callOrder.push('sessions-start');
        return new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => {
            if (!logoutCalled) sessionsAbortedBeforeLogout = true;
            reject(new DOMException('Aborted', 'AbortError'));
          });
        });
      }
      if (url.endsWith('/api/auth/logout')) {
        logoutCalled = true;
        callOrder.push('logout');
        return Promise.resolve(
          new Response(JSON.stringify({ status: 'logged_out' }), { status: 200 }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    renderApp(['/']);
    await screen.findByText(/what are you craving today/i);
    await waitFor(() => expect(callOrder).toContain('cart-start'));
    await waitFor(() => expect(callOrder).toContain('sessions-start'));

    await user.click(screen.getByRole('button', { name: /log out/i }));
    await waitFor(() => expect(logoutCalled).toBe(true));

    expect(cartAbortedBeforeLogout).toBe(true);
    expect(sessionsAbortedBeforeLogout).toBe(true);
    expect(window.sessionStorage.getItem('twiggy_genie_bearer_token')).toBeNull();
  });

  it('auto-dismisses and deduplicates success toasts', async () => {
    function Emitter() {
      const { notify } = useToast();
      return (
        <button type="button" onClick={() => notify('Saved ok.', 'success')}>
          Emit
        </button>
      );
    }

    render(
      <LazyMotion features={domAnimation}>
        <MotionConfig reducedMotion="user">
          <MemoryRouter>
            <ToastProvider>
              <ToastRouteWatcher />
              <Emitter />
            </ToastProvider>
          </MemoryRouter>
        </MotionConfig>
      </LazyMotion>,
    );

    const btn = screen.getByRole('button', { name: 'Emit' });
    act(() => {
      btn.click();
      btn.click();
    });
    expect(screen.getAllByText('Saved ok.')).toHaveLength(1);

    await waitFor(
      () => {
        expect(screen.queryByText('Saved ok.')).not.toBeInTheDocument();
      },
      { timeout: 4500 },
    );
  });

  it('hides internal IDs in user bubbles via display_text while sending authoritative IDs and prevents mid-stream raw code/dump flashes', async () => {
    const user = userEvent.setup();
    window.sessionStorage.setItem('twiggy_genie_bearer_token', 'tok-stream-guard');
    const enc = new TextEncoder();
    const sentBodies: Array<{ message?: string; display_text?: string }> = [];

    let releaseErrorStream: (() => void) | null = null;

    vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith('/api/profile')) {
        return Promise.resolve(new Response(JSON.stringify(makeProfile()), { status: 200 }));
      }
      if (url.endsWith('/api/cart')) {
        return Promise.resolve(new Response(JSON.stringify(makeEmptyCart()), { status: 200 }));
      }
      if (url.includes('/api/chat/sessions/conv-g1')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              conversation_id: 'conv-g1',
              title: 'Saved recs',
              state: 'AWAITING_SELECTION',
              version: 2,
              active_order_id: null,
              last_cart_version: 0,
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
                  content: 'Add Kadai Paneer (Regular) (D1815) from Tadka Cafe 73 (R073)',
                  structured_payload: {
                    display_text: 'Add Kadai Paneer (Regular) from Tadka Cafe 73',
                  },
                  created_at: '2026-12-25T10:00:00Z',
                },
                {
                  seq: 1,
                  role: 'assistant',
                  content: 'Here are matching options.',
                  structured_payload: {
                    recommendations: [
                      {
                        kind: 'search_results',
                        city: 'Bengaluru',
                        used_city_fallback: true,
                        effective_budget: '299.99',
                        quantity: 1,
                        total: 1,
                        has_more: false,
                        summary_text: 'I found 1 option.',
                        restaurants: [
                          {
                            id: 'R073',
                            name: 'Tadka Cafe 73',
                            city: 'Bengaluru',
                            cuisine: 'North Indian',
                            rating: '4.6',
                            is_open: true,
                            eta_minutes: 28,
                            delivery_fee: '0.00',
                            matching_dish_count: 1,
                            matching_dishes: [
                              {
                                id: 'D1815',
                                name: 'Kadai Paneer (Regular)',
                                price: '272.00',
                                rating: '4.5',
                                veg_type: 'veg',
                                jain_friendly: false,
                                spice_level: 4,
                                allergens: ['dairy'],
                                prep_minutes: 15,
                                eta_minutes: 28,
                                estimated_total: '272.00',
                              },
                            ],
                          },
                        ],
                      },
                    ],
                  },
                  created_at: '2026-12-25T10:00:02Z',
                },
              ],
              messages_total: 2,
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
        const body = JSON.parse(String(init?.body)) as {
          message?: string;
          display_text?: string;
        };
        sentBodies.push(body);

        // Stream stays open mid-flight (NO `done` yet) so we verify raw error code & suffix never flash.
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            const emit = (seq: number, type: string, extra: Record<string, unknown>) => {
              controller.enqueue(
                enc.encode(
                  `id: ${seq}\nevent: ${type}\ndata: ${JSON.stringify({
                    conversation_id: 'conv-g1',
                    turn_id: 'turn-g1',
                    seq,
                    timestamp: '2026-12-25T10:00:00Z',
                    type,
                    ...extra,
                  })}\n\n`,
                ),
              );
            };
            if (sentBodies.length === 1) {
              emit(0, 'tool_call_error', {
                tool_call_id: 'tc-err',
                tool_name: 'add_to_cart',
                latency_ms: 14,
                error_code: 'BUDGET_EXCEEDED',
                message: "Couldn't set quantity to 2 (BUDGET_EXCEEDED): Over budget.",
                retryable: false,
                details: { projected_total: '544.00', budget: '299.99' },
              });
              emit(1, 'text_delta', {
                text: "Couldn't set quantity to 2 (BUDGET_EXCEEDED): Over budget.",
              });
              releaseErrorStream = () => {
                emit(2, 'done', {
                  state: 'CART_ACTIVE',
                  total_latency_ms: 20,
                  tool_calls_count: 1,
                });
                controller.close();
              };
            } else {
              emit(0, 'text_delta', {
                text: 'Here are matches.\n\nVerified options:\nFound 1 matching option(s):\n1. Dish [D1815] | ₹272.00',
              });
              releaseErrorStream = () => {
                emit(1, 'done', {
                  state: 'AWAITING_SELECTION',
                  total_latency_ms: 15,
                  tool_calls_count: 0,
                });
                controller.close();
              };
            }
          },
        });
        return Promise.resolve(
          new Response(stream, {
            status: 200,
            headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
          }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    renderApp(['/c/conv-g1']);
    expect(
      await screen.findByText(
        'Add Kadai Paneer (Regular) from Tadka Cafe 73',
        {},
        { timeout: 4000 },
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/\(D1815\)/)).not.toBeInTheDocument();

    // Restored actions carry only typed public targets and a separate label.
    await user.click(screen.getByRole('button', { name: /^add$/i }));
    await waitFor(() => expect(screen.getByText('Over your active budget')).toBeInTheDocument());
    expect(sentBodies[0]).not.toHaveProperty('message');
    expect(sentBodies[0]).toHaveProperty('recommendation_action', {
      operation: 'add_one',
      dish_id: 'D1815',
      restaurant_id: 'R073',
    });
    expect(sentBodies[0]?.display_text).toBe('Add Kadai Paneer (Regular) from Tadka Cafe 73');
    // Mid-stream: raw (BUDGET_EXCEEDED) prose MUST NOT flash before `done`!
    expect(screen.queryByText(/\(BUDGET_EXCEEDED\)/)).not.toBeInTheDocument();
    await act(async () => {
      releaseErrorStream?.();
    });
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: /stop response/i })).not.toBeInTheDocument(),
    );

    // Second turn: user-authored message stays untouched & mid-stream "Verified options:" never flashes!
    const composer = screen.getByLabelText(/describe what you want to eat/i);
    await user.type(composer, 'Show dishes like D1815{Enter}');
    expect(await screen.findByText('Here are matches.')).toBeInTheDocument();
    expect(screen.getByText('Show dishes like D1815')).toBeInTheDocument();
    expect(sentBodies[1]?.display_text).toBeUndefined();
    expect(screen.queryByText(/Verified options:/)).not.toBeInTheDocument();
    await act(async () => {
      releaseErrorStream?.();
    });
  }, 15_000);
});
