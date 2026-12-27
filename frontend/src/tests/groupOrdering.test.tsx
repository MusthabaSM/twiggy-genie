import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { GroupWorkspace } from '../features/groups/GroupWorkspace';
import { JoinGroupPage } from '../features/groups/JoinGroupPage';
import type { GroupView } from '../features/groups/groupApi';
import { pendingInvitation } from '../features/groups/invitation';

const auth = vi.hoisted(() => ({
  status: 'authenticated',
  token: 'fake-access',
  profile: { user_id: 'test-user', full_name: 'Asha' },
  needsOnboarding: false,
}));
const refreshCart = vi.hoisted(() => vi.fn());
vi.mock('../features/auth/AuthContext', () => ({ useAuth: () => auth }));
vi.mock('../features/cart/CartContext', () => ({
  useCart: () => ({ cart: { is_empty: false }, refreshCart }),
}));

const secret = 'q'.repeat(43);
const dish = { dish_id: 'D2114', name: 'Dosa', quantity: 1, subtotal: '272.00' };
const base: GroupView = {
  id: 'fixture-group',
  is_host: false,
  my_slot: 1,
  status: 'open',
  version: 3,
  restaurant_id: 'R085',
  restaurant_name: 'Dosa restaurant',
  expires_at: '2030-01-01T17:00:00Z',
  invitation_revoked: false,
  total: '272.00',
  contributions: [
    { slot: 0, items: [dish], subtotal: '272.00' },
    { slot: 1, items: [], subtotal: '0.00' },
  ],
};

function open(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/groups/join" element={<JoinGroupPage />} />
          <Route path="/groups/:groupId?" element={<GroupWorkspace />} />
          <Route path="/login" element={<p>Login destination</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...view, client };
}

afterEach(() => {
  vi.unstubAllGlobals();
  auth.status = 'authenticated';
  sessionStorage.clear();
  refreshCart.mockReset();
});

it('keeps invite secrets out of the sign-in URL and shows a revoked link error', async () => {
  auth.status = 'unauthenticated';
  const loggedOut = open('/groups/join#' + secret);
  const link = screen.getByRole('link', { name: 'Sign in' });
  expect(link).toHaveAttribute('href', '/login');
  fireEvent.click(link);
  expect(screen.getByText('Login destination')).toBeInTheDocument();
  expect(pendingInvitation()).toBe(secret);
  loggedOut.unmount();
  auth.status = 'authenticated';
  const fetchMock = vi
    .fn()
    .mockResolvedValue(
      Response.json(
        { error: { code: 'INVITATION_REVOKED', message: 'The host revoked this invitation.' } },
        { status: 410 },
      ),
    );
  vi.stubGlobal('fetch', fetchMock);
  open('/groups/join');
  expect(fetchMock).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Join group' }));
  expect(await screen.findByRole('alert')).toHaveTextContent(/revoked/);
  expect(fetchMock).toHaveBeenCalledWith(
    '/api/groups/join',
    expect.objectContaining({
      body: JSON.stringify({ invitation: secret }),
    }),
  );
});

it('uses the latest revision for a guest quantity change and offers whole-line removal', async () => {
  const guestItems = [
    { slot: 0, items: [dish], subtotal: '272.00' },
    { slot: 1, items: [dish], subtotal: '272.00' },
  ];
  const fetchMock = vi.fn(async (url: string, options?: RequestInit) => {
    if (url.endsWith('/menu'))
      return Response.json([
        {
          dish_id: 'D2114',
          name: 'Dosa',
          price: '272.00',
          veg_type: 'veg',
          allergens: [],
          blocked_reasons: [],
        },
        {
          dish_id: 'D2115',
          name: 'Dosa',
          price: '409.00',
          veg_type: 'veg',
          allergens: [],
          blocked_reasons: [],
        },
        {
          dish_id: 'D2121',
          name: 'Chicken',
          price: '409.00',
          veg_type: 'nonveg',
          allergens: [],
          blocked_reasons: ['DIET_VIOLATION'],
        },
      ]);
    if (options?.method === 'PATCH') {
      const body = JSON.parse(String(options.body));
      return Response.json(
        body.quantity
          ? { ...base, version: 4, total: '544.00', contributions: guestItems }
          : { ...base, version: 5 },
      );
    }
    return Response.json(base);
  });
  vi.stubGlobal('fetch', fetchMock);
  open('/groups/' + base.id);
  fireEvent.click(await screen.findByRole('button', { name: 'Add one Dosa at ₹272' }));
  expect(screen.getByRole('button', { name: 'Add one Chicken' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Add one Dosa at ₹409' })).toBeInTheDocument();
  fireEvent.click(await screen.findByRole('button', { name: 'Remove selection Dosa' }));
  await waitFor(() =>
    expect(screen.queryByRole('button', { name: 'Remove selection Dosa' })).toBeNull(),
  );
  const edits = fetchMock.mock.calls.filter(([, args]) => args?.method === 'PATCH');
  expect(edits.map(([, args]) => JSON.parse(String(args?.body)))).toEqual([
    { version: 3, quantity: 1 },
    { version: 4, quantity: 0 },
  ]);
  expect(screen.queryByRole('button', { name: 'Review group import' })).toBeNull();
});

it('invalidates the host review on a new revision and performs cart import only', async () => {
  const host: GroupView = {
    ...base,
    is_host: true,
    my_slot: 0,
    total: '544.00',
    contributions: [
      { slot: 0, items: [dish], subtotal: '272.00' },
      { slot: 1, items: [dish], subtotal: '272.00' },
    ],
  };
  const fetchMock = vi.fn(async (url: string) =>
    url.endsWith('/finalize')
      ? Response.json({ ...host, status: 'imported', version: 5 })
      : Response.json(host),
  );
  vi.stubGlobal('fetch', fetchMock);
  const { client } = open('/groups/' + base.id);
  fireEvent.click(await screen.findByRole('button', { name: 'Review group import' }));
  expect(screen.getByText(/basket and close the group/)).toBeInTheDocument();
  act(() => client.setQueryData(['group-order', 'test-user', base.id], { ...host, version: 4 }));
  expect(await screen.findByText(/Selections changed/)).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Import reviewed selections' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Review group import' }));
  fireEvent.click(screen.getByRole('button', { name: 'Import reviewed selections' }));
  expect(await screen.findByText(/selections were imported/i)).toBeInTheDocument();
  expect(refreshCart).toHaveBeenCalledTimes(1);
  expect(fetchMock).toHaveBeenCalledWith(
    '/api/groups/' + base.id + '/finalize',
    expect.objectContaining({ method: 'POST', body: '{"version":4}' }),
  );
  expect(fetchMock.mock.calls.every(([url]) => url.startsWith('/api/groups/'))).toBe(true);
});

it('shows a new host invitation for copying and identifies expired groups', async () => {
  const copy = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal(
    'navigator',
    Object.create(navigator, {
      clipboard: { value: { writeText: copy } },
    }),
  );
  let expired = false;
  const host = { ...base, is_host: true, my_slot: 0 };
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, options?: RequestInit) => {
      if (url === '/api/groups' && options?.method === 'POST')
        return Response.json({
          group: host,
          invitation: secret,
        });
      if (url === '/api/groups') return Response.json([]);
      return Response.json({ ...host, status: expired ? 'expired' : 'open' });
    }),
  );
  try {
    const page = open('/groups');
    fireEvent.click(screen.getByRole('button', { name: 'Start group from cart' }));
    expect(await screen.findByLabelText('Invitation link')).toHaveValue(
      window.location.origin + '/groups/join#' + secret,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Copy link' }));
    expect(await screen.findByText('Link copied.')).toBeInTheDocument();
    expect(copy).toHaveBeenCalledTimes(1);
    expired = true;
    await act(async () => {
      await page.client.invalidateQueries({ queryKey: ['group-order', 'test-user', base.id] });
    });
    expect(await screen.findByText('This group has expired.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Copy link' })).toBeNull();
  } finally {
    vi.unstubAllGlobals();
  }
});
