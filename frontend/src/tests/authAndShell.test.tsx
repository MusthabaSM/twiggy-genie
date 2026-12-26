import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { domAnimation, LazyMotion, MotionConfig } from 'motion/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AppRoutes } from '../app/AppRouter';
import { ToastProvider } from '../components/feedback/ToastProvider';
import { AuthProvider, useAuth } from '../features/auth/AuthContext';
import { MessageComposer } from '../features/chat/MessageComposer';
import type { AuthResponse, CartSnapshot, ProfileResponse } from '../types/api';

function makeProfile(overrides: Partial<ProfileResponse> = {}): ProfileResponse {
  return {
    user_id: '11111111-1111-1111-1111-111111111111',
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
    effective_budget: '500.00',
    remaining_budget: '500.00',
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

function mockDefaultAuxEndpoints(url: string): Response | null {
  if (url.endsWith('/api/cart')) {
    return new Response(JSON.stringify(makeEmptyCart()), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  }
  if (url.includes('/api/chat/sessions')) {
    return new Response(
      JSON.stringify({ sessions: [], total: 0, limit: 15, offset: 0, has_more: false }),
      { status: 200, headers: { 'Content-Type': 'application/json' } },
    );
  }
  return null;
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

describe('Twiggy Genie auth, onboarding, profile & shell', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.sessionStorage.clear();
  });

  it('redirects unauthenticated users to /login and validates inline errors', async () => {
    const user = userEvent.setup();
    renderApp(['/']);

    expect(await screen.findByRole('heading', { name: /welcome back/i })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /sign in/i }));
    expect(await screen.findByText(/enter your email address/i)).toBeInTheDocument();
    expect(screen.getByText(/enter your password/i)).toBeInTheDocument();

    const pwd = screen.getByLabelText(/^password$/i);
    expect(pwd).toHaveAttribute('type', 'password');
    await user.click(screen.getByRole('button', { name: /show password/i }));
    expect(pwd).toHaveAttribute('type', 'text');
  });

  it('handles login failure and success using real AuthResponse shape', async () => {
    const user = userEvent.setup();
    const profile = makeProfile();
    const authRes: AuthResponse = {
      token: 'opaque-test-token',
      token_type: 'bearer',
      expires_at: '2026-12-28T00:00:00Z',
      profile,
    };
    let loginAttempts = 0;

    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input);
      const aux = mockDefaultAuxEndpoints(url);
      if (aux) return Promise.resolve(aux);
      if (url.endsWith('/api/auth/login')) {
        loginAttempts += 1;
        if (loginAttempts === 1) {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                error: { code: 'UNAUTHENTICATED', message: 'Invalid email or password.' },
              }),
              { status: 401, headers: { 'Content-Type': 'application/json' } },
            ),
          );
        }
        return Promise.resolve(
          new Response(JSON.stringify(authRes), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    renderApp(['/login']);
    await user.type(screen.getByLabelText(/email address/i), 'ananya@example.com');
    await user.type(screen.getByLabelText(/^password$/i), 'WrongPass123');
    await user.click(screen.getByRole('button', { name: /sign in/i }));
    expect(await screen.findByText(/invalid email or password/i)).toBeInTheDocument();

    await user.clear(screen.getByLabelText(/^password$/i));
    await user.type(screen.getByLabelText(/^password$/i), 'CorrectPass123');
    await user.click(screen.getByRole('button', { name: /sign in/i }));

    expect(
      await screen.findByRole('heading', { name: /what are you craving today/i }),
    ).toBeInTheDocument();
    expect(screen.getByText(/good (?:morning|afternoon|evening), ananya/i)).toBeInTheDocument();
    expect(screen.getByText(/excluding peanut/i)).toBeInTheDocument();
    expect(window.sessionStorage.getItem('twiggy_genie_bearer_token')).toBe('opaque-test-token');
  });

  it('validates signup, preserves city & diet summary in onboarding, and saves preferences', async () => {
    const user = userEvent.setup();
    const initialProfile = makeProfile({
      full_name: 'Karthik M',
      address: null,
      city: 'Bengaluru',
      diet: 'jain',
      allergens: [],
      default_budget: null,
    });
    const updatedProfile = makeProfile({
      full_name: 'Karthik M',
      address: '44 Indiranagar',
      city: 'Chennai',
      diet: 'jain',
      allergens: ['dairy', 'peanut'],
      default_budget: '450.00',
    });

    vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input);
      const aux = mockDefaultAuxEndpoints(url);
      if (aux) return Promise.resolve(aux);
      if (url.endsWith('/api/auth/signup')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              token: 'signup-tok',
              token_type: 'bearer',
              expires_at: '2026-12-28T00:00:00Z',
              profile: initialProfile,
            }),
            { status: 201, headers: { 'Content-Type': 'application/json' } },
          ),
        );
      }
      if (url.endsWith('/api/profile') && init?.method === 'PATCH') {
        return Promise.resolve(
          new Response(JSON.stringify(updatedProfile), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    renderApp(['/signup']);
    await user.type(await screen.findByLabelText(/email address/i), 'karthik@example.com');
    await user.type(screen.getByLabelText(/^password$/i), 'short');
    await user.click(screen.getByRole('button', { name: /continue to preferences/i }));
    expect(await screen.findByText(/at least 8 characters/i)).toBeInTheDocument();

    await user.clear(screen.getByLabelText(/^password$/i));
    await user.type(screen.getByLabelText(/^password$/i), 'StrongPass123');
    await user.click(screen.getByRole('button', { name: /jain/i }));
    await user.click(screen.getByRole('button', { name: /continue to preferences/i }));

    expect(
      await screen.findByRole(
        'heading',
        { name: /let's personalize your meals/i },
        { timeout: 4000 },
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/cannot guarantee absence of cross-contamination/i),
    ).toBeInTheDocument();

    // City & diet show compact summary first; clicking Edit reveals selectors.
    await user.click(screen.getByRole('button', { name: /^edit$/i }));
    await user.selectOptions(screen.getByLabelText(/city/i), 'Chennai');
    await user.type(screen.getByLabelText(/delivery address/i), '44 Indiranagar');
    await user.click(screen.getByRole('button', { name: /^dairy$/i }));
    await user.click(screen.getByRole('button', { name: /^peanut$/i }));
    await user.type(screen.getByLabelText(/maximum per order/i), '450');
    await user.click(screen.getByRole('button', { name: /save and open twiggy genie/i }));

    expect(
      await screen.findByRole('heading', { name: /what are you craving today/i }),
    ).toBeInTheDocument();
    expect(screen.getAllByText(/₹450/i).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/avoiding: dairy, peanut/i)).toBeInTheDocument();
  }, 15_000);

  it('restores session, handles quick-starts, drawer Escape & logout cleanly', async () => {
    const user = userEvent.setup();
    window.sessionStorage.setItem('twiggy_genie_bearer_token', 'live-tok');
    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input);
      const aux = mockDefaultAuxEndpoints(url);
      if (aux) return Promise.resolve(aux);
      if (url.endsWith('/api/profile')) {
        return Promise.resolve(new Response(JSON.stringify(makeProfile()), { status: 200 }));
      }
      if (url.endsWith('/api/auth/logout')) {
        return Promise.resolve(
          new Response(JSON.stringify({ status: 'logged_out' }), { status: 200 }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    renderApp(['/']);
    expect(
      await screen.findByRole('heading', { name: /what are you craving today/i }),
    ).toBeInTheDocument();

    const composer = screen.getByLabelText(/describe what you want to eat/i);
    await user.click(screen.getByRole('button', { name: /something spicy under ₹300/i }));
    expect(composer).toHaveValue('Something spicy under ₹300');
    await user.keyboard('{Shift>}{Enter}{/Shift}no peanuts');
    expect(composer).toHaveValue('Something spicy under ₹300\nno peanuts');

    await user.click(screen.getByRole('button', { name: /open navigation menu/i }));
    expect(await screen.findByRole('dialog', { name: /menu/i })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: /menu/i })).not.toBeInTheDocument(),
    );

    await user.click(screen.getByRole('button', { name: /log out/i }));
    expect(await screen.findByRole('heading', { name: /welcome back/i })).toBeInTheDocument();
    expect(window.sessionStorage.getItem('twiggy_genie_bearer_token')).toBeNull();
  });

  it('recovers gracefully when stored session expires with 401', async () => {
    window.sessionStorage.setItem('twiggy_genie_bearer_token', 'stale-tok');
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(JSON.stringify({ error: { code: 'UNAUTHENTICATED', message: 'Expired' } }), {
        status: 401,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    renderApp(['/']);
    expect(await screen.findByRole('heading', { name: /welcome back/i })).toBeInTheDocument();
    expect(screen.getByText(/session expired\. please sign in again/i)).toBeInTheDocument();
    expect(window.sessionStorage.getItem('twiggy_genie_bearer_token')).toBeNull();
  });

  it('validates decimal budget on profile editing and saves updates', async () => {
    const user = userEvent.setup();
    window.sessionStorage.setItem('twiggy_genie_bearer_token', 'prof-tok');
    vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input);
      const aux = mockDefaultAuxEndpoints(url);
      if (aux) return Promise.resolve(aux);
      if (url.endsWith('/api/profile') && init?.method === 'PATCH') {
        return Promise.resolve(
          new Response(
            JSON.stringify(makeProfile({ default_budget: '750.50', diet: 'eggetarian' })),
            { status: 200 },
          ),
        );
      }
      if (url.endsWith('/api/profile')) {
        return Promise.resolve(new Response(JSON.stringify(makeProfile()), { status: 200 }));
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    renderApp(['/profile']);
    const budgetInput = await screen.findByLabelText(/maximum per order/i);
    await user.clear(budgetInput);
    await user.type(budgetInput, '-25');
    await user.click(screen.getByRole('button', { name: /save preferences/i }));
    expect(await screen.findByText(/non-negative amount/i)).toBeInTheDocument();

    await user.clear(budgetInput);
    await user.type(budgetInput, '750.50');
    await user.click(screen.getByRole('button', { name: /eggetarian/i }));
    await user.click(screen.getByRole('button', { name: /save preferences/i }));
    expect(await screen.findByText(/updated on the server/i)).toBeInTheDocument();
  });

  it('exposes required on auth fields and preserves redirect target across Login <-> Signup', async () => {
    const user = userEvent.setup();
    const profile = makeProfile();
    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input);
      const aux = mockDefaultAuxEndpoints(url);
      if (aux) return Promise.resolve(aux);
      if (url.endsWith('/api/auth/login')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              token: 'redir-tok',
              token_type: 'bearer',
              expires_at: '2026-12-28T00:00:00Z',
              profile,
            }),
            { status: 200 },
          ),
        );
      }
      if (url.endsWith('/api/profile')) {
        return Promise.resolve(new Response(JSON.stringify(profile), { status: 200 }));
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    renderApp(['/profile']);
    expect(await screen.findByRole('heading', { name: /welcome back/i })).toBeInTheDocument();
    expect(screen.getByLabelText(/email address/i)).toBeRequired();
    expect(screen.getByLabelText(/^password$/i)).toBeRequired();

    await user.click(screen.getByRole('link', { name: /create an account/i }));
    expect(
      await screen.findByRole('heading', { name: /create your account/i }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText(/email address/i)).toBeRequired();
    expect(screen.getByLabelText(/^password$/i)).toBeRequired();

    await user.click(screen.getByRole('link', { name: /sign in/i }));
    expect(await screen.findByRole('heading', { name: /welcome back/i })).toBeInTheDocument();
    await user.type(screen.getByLabelText(/email address/i), 'ananya@example.com');
    await user.type(screen.getByLabelText(/^password$/i), 'CorrectPass123');
    await user.click(screen.getByRole('button', { name: /sign in/i }));

    expect(await screen.findByRole('heading', { name: /ananya rao/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /save preferences/i })).toBeInTheDocument();
  });

  it('preserves stored token on transient 503 during session restore and recovers on retry', async () => {
    const user = userEvent.setup();
    window.sessionStorage.setItem('twiggy_genie_bearer_token', 'keep-tok');
    let profileCalls = 0;
    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input);
      const aux = mockDefaultAuxEndpoints(url);
      if (aux) return Promise.resolve(aux);
      if (url.endsWith('/api/profile')) {
        profileCalls += 1;
        if (profileCalls === 1) {
          return Promise.resolve(
            new Response(JSON.stringify({ error: { code: 'SERVER_ERROR', message: 'Busy' } }), {
              status: 503,
            }),
          );
        }
        return Promise.resolve(new Response(JSON.stringify(makeProfile()), { status: 200 }));
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    renderApp(['/']);
    expect(await screen.findByText(/could not verify your session/i)).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: /what are you craving today/i })).toBeNull();
    expect(window.sessionStorage.getItem('twiggy_genie_bearer_token')).toBe('keep-tok');

    await user.click(screen.getByRole('button', { name: /retry verification/i }));
    expect(
      await screen.findByRole('heading', { name: /what are you craving today/i }),
    ).toBeInTheDocument();
  });

  it('ignores stale profile save responses after switching sessions', async () => {
    const deferred: { resolve?: (res: Response) => void } = {};
    const userA = makeProfile({ user_id: 'a-id', full_name: 'Alice One' });
    const userB = makeProfile({ user_id: 'b-id', full_name: 'Bharat Two' });

    window.sessionStorage.setItem('twiggy_genie_bearer_token', 'tok-a');
    vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith('/api/profile') && (!init?.method || init.method === 'GET')) {
        return Promise.resolve(new Response(JSON.stringify(userA), { status: 200 }));
      }
      if (url.endsWith('/api/profile') && init?.method === 'PATCH') {
        return new Promise<Response>((resolve) => {
          deferred.resolve = resolve;
        });
      }
      if (url.endsWith('/api/auth/logout')) {
        return Promise.resolve(
          new Response(JSON.stringify({ status: 'logged_out' }), { status: 200 }),
        );
      }
      if (url.endsWith('/api/auth/login')) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              token: 'tok-b',
              token_type: 'bearer',
              expires_at: '2026-12-28T00:00:00Z',
              profile: userB,
            }),
            { status: 200 },
          ),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    const saveRef: { promise: Promise<unknown> | null } = { promise: null };
    function Harness() {
      const { profile, saveProfile, logout, login } = useAuth();
      return (
        <div>
          <span data-testid="active-name">{profile?.full_name ?? 'none'}</span>
          <button
            type="button"
            onClick={() => {
              saveRef.promise = saveProfile({ full_name: 'Stale Alice' }).catch(() => undefined);
            }}
          >
            start-save
          </button>
          <button type="button" onClick={() => void logout()}>
            do-logout
          </button>
          <button
            type="button"
            onClick={() => void login({ email: 'b@example.com', password: 'Password123' })}
          >
            login-b
          </button>
        </div>
      );
    }

    const user = userEvent.setup();
    render(
      <AuthProvider>
        <Harness />
      </AuthProvider>,
    );

    expect(await screen.findByText('Alice One')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'start-save' }));
    await user.click(screen.getByRole('button', { name: 'do-logout' }));
    await waitFor(() => expect(screen.getByTestId('active-name')).toHaveTextContent('none'));
    await user.click(screen.getByRole('button', { name: 'login-b' }));
    expect(await screen.findByText('Bharat Two')).toBeInTheDocument();

    deferred.resolve?.(
      new Response(JSON.stringify({ ...userA, full_name: 'Stale Alice' }), { status: 200 }),
    );
    await saveRef.promise;
    await new Promise((r) => setTimeout(r, 0));
    expect(screen.getByTestId('active-name')).toHaveTextContent('Bharat Two');
  });

  it('contains Tab focus inside Drawer and marks #root inert while open', async () => {
    const user = userEvent.setup();
    const root = document.createElement('div');
    root.id = 'root';
    document.body.appendChild(root);

    window.sessionStorage.setItem('twiggy_genie_bearer_token', 'drawer-tok');
    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input);
      const aux = mockDefaultAuxEndpoints(url);
      if (aux) return Promise.resolve(aux);
      if (url.endsWith('/api/profile')) {
        return Promise.resolve(new Response(JSON.stringify(makeProfile()), { status: 200 }));
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    try {
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      render(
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
        { container: root },
      );

      expect(
        await screen.findByRole('heading', { name: /what are you craving today/i }),
      ).toBeInTheDocument();
      await user.click(screen.getByRole('button', { name: /open navigation menu/i }));

      const dialog = await screen.findByRole('dialog', { name: /menu/i });
      expect(root.inert).toBe(true);
      expect(root.getAttribute('aria-hidden')).toBe('true');

      for (let i = 0; i < 8; i += 1) {
        await user.tab();
        expect(dialog.contains(document.activeElement)).toBe(true);
      }

      await user.keyboard('{Escape}');
      await waitFor(() =>
        expect(screen.queryByRole('dialog', { name: /menu/i })).not.toBeInTheDocument(),
      );
      expect(root.inert).toBe(false);
    } finally {
      root.remove();
    }
  });

  it('ignores Enter submission in MessageComposer during IME composition', () => {
    const onSubmit = vi.fn();
    render(<MessageComposer value="Idli" onChange={() => undefined} onSubmit={onSubmit} />);
    const input = screen.getByLabelText(/describe what you want to eat/i);

    fireEvent.keyDown(input, { key: 'Enter', isComposing: true });
    expect(onSubmit).not.toHaveBeenCalled();

    fireEvent.keyDown(input, { key: 'Enter', isComposing: false });
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });
});
