import { useRef, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Users } from 'lucide-react';
import { Button } from '../../components/ui/Button';
import { formatInr } from '../../lib/formatting';
import { useAuth } from '../auth/AuthContext';
import { useCart } from '../cart/CartContext';
import { GroupDetails } from './GroupDetails';
import {
  groupRequest,
  invitationUrl,
  type GroupSummary,
  type GroupView,
  type Invitation,
  type MenuLine,
} from './groupApi';

export function GroupWorkspace() {
  const { token, profile } = useAuth();
  const { cart, refreshCart } = useCart();
  const { groupId } = useParams();
  const navigate = useNavigate();
  const cache = useQueryClient();
  const [invited, setInvited] = useState<{ id: string; link: string } | null>(null);
  const [working, setWorking] = useState(false);
  const busy = useRef(false);
  const [issue, setIssue] = useState<{ groupId?: string; text: string } | null>(null);
  const userKey = profile?.user_id ?? null;
  const groupKey = ['group-order', userKey, groupId] as const;
  const listKey = ['group-list', userKey] as const;
  const group = useQuery({
    queryKey: groupKey,
    queryFn: ({ signal }) => groupRequest<GroupView>(token!, '/' + groupId, { signal }),
    enabled: Boolean(token && groupId),
    retry: false,
    refetchInterval: (query) => (query.state.data?.status === 'open' ? 3000 : false),
  });
  const list = useQuery({
    queryKey: listKey,
    queryFn: ({ signal }) => groupRequest<GroupSummary[]>(token!, '', { signal }),
    enabled: Boolean(token && !groupId),
    retry: false,
  });
  const room = group.data;
  const menu = useQuery({
    queryKey: ['group-menu', userKey, groupId],
    queryFn: ({ signal }) => groupRequest<MenuLine[]>(token!, '/' + groupId + '/menu', { signal }),
    enabled: Boolean(token && room?.status === 'open' && !room.is_host),
    retry: false,
    refetchInterval: 6000,
  });

  async function action(operation: () => Promise<void>) {
    if (busy.current) return;
    busy.current = true;
    setWorking(true);
    setIssue(null);
    try {
      await operation();
    } catch (error) {
      setIssue({
        groupId,
        text: error instanceof Error ? error.message : 'Unable to update the group.',
      });
      if (groupId) void group.refetch();
    } finally {
      busy.current = false;
      setWorking(false);
    }
  }

  async function accept(updated: GroupView) {
    const updatedKey = ['group-order', userKey, updated.id];
    await cache.cancelQueries({ queryKey: updatedKey, exact: true });
    cache.setQueryData<GroupView>(updatedKey, (previous) =>
      previous && previous.version > updated.version ? previous : updated,
    );
    void cache.invalidateQueries({ queryKey: listKey });
  }

  async function create() {
    const response = await groupRequest<Invitation>(token!, '', { method: 'POST' });
    await accept(response.group);
    setInvited({ id: response.group.id, link: invitationUrl(response.invitation) });
    navigate('/groups/' + response.group.id);
  }

  async function manage(kind: 'revoke' | 'invite' | 'finalize', version: number) {
    if (!room) return;
    const options = { method: 'POST' as const, body: { version } };
    const path = '/' + room.id + '/' + kind;
    if (kind === 'invite') {
      const response = await groupRequest<Invitation>(token!, path, options);
      await accept(response.group);
      setInvited({ id: room.id, link: invitationUrl(response.invitation) });
    } else {
      const response = await groupRequest<GroupView>(token!, path, options);
      setInvited(null);
      await accept(response);
      if (kind === 'finalize') await refreshCart();
    }
  }

  async function adjust(dishId: string, quantity: number) {
    if (!room) return;
    await accept(
      await groupRequest<GroupView>(token!, '/' + room.id + '/items/' + dishId, {
        method: 'PATCH',
        body: { version: room.version, quantity },
      }),
    );
  }

  const error =
    (issue && issue.groupId === groupId ? issue.text : '') ||
    (groupId ? group.error?.message : list.error?.message);
  return (
    <section className="mx-auto w-full max-w-4xl space-y-4 px-4 py-6 sm:px-6">
      <header className="flex flex-wrap items-center gap-3">
        <Users size={24} className="text-brand-700" aria-hidden="true" />
        <h1 className="text-2xl font-bold text-ink">{room?.restaurant_name ?? 'Group orders'}</h1>
        {groupId && (
          <Link to="/groups" className="text-sm text-brand-700 underline">
            All groups
          </Link>
        )}
      </header>
      {error && (
        <p role="alert" className="rounded-xl bg-danger-soft p-3 text-sm text-danger">
          {error}
        </p>
      )}
      {!groupId && (
        <>
          <div className="space-y-2 rounded-2xl border border-border bg-surface p-4">
            <p className="text-sm text-ink-secondary">
              Start with items from one restaurant in your cart. Invite friends to add their own
              selections.
            </p>
            <Button
              loading={working}
              disabled={!cart || cart.is_empty}
              onClick={() => void action(create)}
            >
              Start group from cart
            </Button>
            {(!cart || cart.is_empty) && (
              <p>
                <Link to="/" className="text-sm text-brand-700 underline">
                  Find something for your cart
                </Link>
              </p>
            )}
          </div>
          {list.isPending && <p role="status">Loading groups…</p>}
          {list.data?.length === 0 && (
            <p className="text-sm text-ink-muted">
              Your groups will appear here after you start or join one.
            </p>
          )}
          {list.data && list.data.length > 0 && (
            <ul className="divide-y divide-border rounded-2xl border border-border bg-surface">
              {list.data.map((entry) => (
                <li key={entry.id}>
                  <Link
                    to={'/groups/' + entry.id}
                    className="flex min-h-12 flex-wrap items-center justify-between gap-2 p-3 text-sm hover:bg-surface-subtle"
                  >
                    <span className="font-semibold text-ink">{entry.restaurant_name}</span>
                    <span className="capitalize text-ink-muted">
                      {entry.is_host ? 'Host' : 'Guest'} · {entry.status}
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      {groupId && group.isPending && <p role="status">Loading group selections…</p>}
      {room && (
        <GroupDetails
          key={room.id}
          room={room}
          working={working}
          invitation={invited?.id === room.id ? invited.link : null}
          onManage={(kind, version) => void action(() => manage(kind, version))}
          onAdjust={(dishId, quantity) => void action(() => adjust(dishId, quantity))}
          menu={menu.data}
          menuError={menu.error?.message}
          menuLoading={menu.isPending}
        />
      )}
      {room?.status === 'imported' && room.is_host && (
        <p className="rounded-xl bg-success-soft p-3 text-sm text-ink">
          Open your cart and choose Review order when you’re ready to check out. Basket total{' '}
          {formatInr(room.total)}.
        </p>
      )}
    </section>
  );
}
