import { useState } from 'react';
import { Button } from '../../components/ui/Button';
import { formatInr } from '../../lib/formatting';
import type { GroupView, MenuLine } from './groupApi';

const reasons: Record<string, string> = {
  DIET_VIOLATION: 'Diet restriction',
  ALLERGEN_VIOLATION: 'Allergen restriction',
  CLOSED_RESTAURANT: 'Kitchen closed',
  BUDGET_EXCEEDED: 'Above budget',
};
const expiry = new Intl.DateTimeFormat('en-IN', {
  day: 'numeric',
  month: 'short',
  hour: 'numeric',
  minute: '2-digit',
  timeZone: 'Asia/Kolkata',
});

function InvitationLink({ link }: { link: string }) {
  const [notice, setNotice] = useState('');
  async function copy() {
    try {
      await navigator.clipboard.writeText(link);
      setNotice('Link copied.');
    } catch {
      setNotice('Select the link and copy it manually.');
    }
  }
  async function share() {
    try {
      await navigator.share({ title: 'Twiggy Genie group order', url: link });
    } catch (error) {
      if (!(error instanceof DOMException && error.name === 'AbortError')) {
        setNotice('Use Copy link to share this invitation.');
      }
    }
  }
  return (
    <div className="space-y-2 rounded-xl bg-brand-50 p-3">
      <label className="grid gap-1 text-xs font-medium text-ink-secondary">
        Invitation link
        <input
          className="min-w-0 rounded-lg border border-border bg-surface p-2"
          readOnly
          value={link}
          onFocus={(event) => event.target.select()}
        />
      </label>
      <div className="flex flex-wrap gap-2">
        <Button variant="secondary" size="sm" onClick={() => void copy()}>
          Copy link
        </Button>
        {typeof navigator.share === 'function' && (
          <Button variant="secondary" size="sm" onClick={() => void share()}>
            Share link
          </Button>
        )}
      </div>
      {notice && (
        <p role="status" className="text-sm text-ink-secondary">
          {notice}
        </p>
      )}
    </div>
  );
}

interface Props {
  room: GroupView;
  working: boolean;
  invitation: string | null;
  onManage: (kind: 'invite' | 'revoke' | 'finalize', version: number) => void;
  onAdjust: (dishId: string, quantity: number) => void;
  menu?: MenuLine[];
  menuError?: string;
  menuLoading: boolean;
}

export function GroupDetails({
  room,
  working,
  invitation,
  onManage,
  onAdjust,
  menu,
  menuError,
  menuLoading,
}: Props) {
  const [review, setReview] = useState<number | null>(null);
  const mine = room.contributions.find((entry) => entry.slot === room.my_slot);
  const hasGuestSelections = room.contributions.some(
    (entry) => entry.slot !== 0 && entry.items.length,
  );
  const isOpen = room.status === 'open';
  return (
    <>
      <p className="text-sm text-ink-secondary">
        {isOpen
          ? 'Open until ' + expiry.format(new Date(room.expires_at)) + ' IST.'
          : room.status === 'expired'
            ? 'This group has expired.'
            : 'Selections were imported into the host’s cart.'}
      </p>
      {room.is_host && isOpen && (
        <div className="space-y-3 rounded-2xl border border-border bg-surface p-4">
          <p className="text-sm text-ink-secondary">
            {room.invitation_revoked
              ? 'Invitation revoked. Current guests can still contribute.'
              : 'Share the invitation with the friends you want to join.'}
          </p>
          {!room.invitation_revoked && invitation && (
            <InvitationLink key={invitation} link={invitation} />
          )}
          <div className="flex flex-wrap gap-2">
            <Button
              variant="secondary"
              size="sm"
              disabled={working}
              onClick={() => onManage('invite', room.version)}
            >
              {invitation ? 'Replace invitation' : 'Generate invitation'}
            </Button>
            {!room.invitation_revoked && (
              <Button
                variant="secondary"
                size="sm"
                disabled={working}
                onClick={() => onManage('revoke', room.version)}
              >
                Revoke invitation
              </Button>
            )}
          </div>
        </div>
      )}
      <div className="space-y-3 rounded-2xl border border-border bg-surface p-4">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="font-semibold text-ink">Shared selections</h2>
          <p aria-live="polite" className="font-bold tabular-nums text-ink">
            Group total {formatInr(room.total)}
          </p>
        </div>
        {room.contributions.map((entry) => (
          <section key={entry.slot} className="border-t border-border pt-2">
            <div className="flex justify-between gap-2 text-sm font-semibold text-ink">
              <h3>
                {entry.slot === 0 ? 'Host' : 'Guest ' + entry.slot}
                {entry.slot === room.my_slot && ' · You'}
              </h3>
              <span>{formatInr(entry.subtotal)}</span>
            </div>
            {entry.items.length === 0 ? (
              <p className="text-sm text-ink-muted">No selections yet.</p>
            ) : (
              <ul className="mt-1 space-y-1">
                {entry.items.map((item) => (
                  <li
                    key={item.dish_id}
                    className="flex flex-wrap items-center justify-between gap-2 text-sm text-ink-secondary"
                  >
                    <span className="min-w-0 flex-1 break-words">
                      {item.quantity} × {item.name}
                    </span>
                    <span className="shrink-0 tabular-nums">{formatInr(item.subtotal)}</span>
                    {isOpen && !room.is_host && entry.slot === room.my_slot && (
                      <Button
                        variant="ghost"
                        size="sm"
                        aria-label={'Remove selection ' + item.name}
                        disabled={working}
                        onClick={() => onAdjust(item.dish_id, 0)}
                      >
                        Remove
                      </Button>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </section>
        ))}
      </div>
      {room.is_host && isOpen && (
        <div className="space-y-2 rounded-2xl border border-border bg-surface p-4">
          <p className="text-sm text-ink-secondary">
            {hasGuestSelections
              ? 'Review these selections before importing them into your cart.'
              : 'Wait for a guest to add a selection.'}
          </p>
          {review === room.version ? (
            <>
              <p role="status" className="text-sm font-medium text-ink">
                Import this {formatInr(room.total)} basket and close the group?
              </p>
              <div className="flex flex-wrap gap-2">
                <Button loading={working} onClick={() => onManage('finalize', review)}>
                  Import reviewed selections
                </Button>
                <Button variant="secondary" disabled={working} onClick={() => setReview(null)}>
                  Keep editing
                </Button>
              </div>
            </>
          ) : (
            <>
              {review !== null && (
                <p role="status" className="text-sm text-ink-secondary">
                  Selections changed. Review the updated basket.
                </p>
              )}
              <Button
                disabled={!hasGuestSelections || working}
                onClick={() => setReview(room.version)}
              >
                Review group import
              </Button>
            </>
          )}
        </div>
      )}
      {!room.is_host && isOpen && (
        <section className="space-y-2">
          <h2 className="font-semibold text-ink">Restaurant menu</h2>
          {menuLoading && <p role="status">Loading the menu…</p>}
          {menuError && (
            <p role="alert" className="text-sm text-danger">
              {menuError}
            </p>
          )}
          {menu?.length === 0 && (
            <p className="text-sm text-ink-muted">The restaurant has no menu items.</p>
          )}
          <ul className="grid gap-2 sm:grid-cols-2">
            {menu?.map((dish) => {
              const variants = menu.filter((item) => item.name === dish.name);
              const needsCode = variants.filter((item) => item.price === dish.price).length > 1;
              const variant = variants.length > 1 ? ' at ' + formatInr(dish.price) : '';
              const label = dish.name + variant + (needsCode ? ' (' + dish.dish_id + ')' : '');
              const quantity =
                mine?.items.find((entry) => entry.dish_id === dish.dish_id)?.quantity ?? 0;
              const blocked = dish.blocked_reasons.length > 0;
              return (
                <li
                  key={dish.dish_id}
                  className="flex min-w-0 flex-wrap items-center justify-between gap-2 rounded-xl border border-border bg-surface p-3"
                >
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <p className="break-words text-sm font-semibold text-ink">{dish.name}</p>
                    <p className="text-xs text-ink-secondary">
                      {formatInr(dish.price)} ·{' '}
                      {dish.jain_friendly ? 'Jain-friendly' : dish.veg_type}
                      {needsCode && ' · ' + dish.dish_id}
                    </p>
                    {dish.allergens.length > 0 && (
                      <p className="text-xs text-ink-muted">
                        Allergens: {dish.allergens.join(', ')}
                      </p>
                    )}
                    {blocked && (
                      <p className="text-xs text-danger">
                        {dish.blocked_reasons
                          .map((reason) => reasons[reason] ?? 'Unavailable')
                          .join(' · ')}
                      </p>
                    )}
                  </div>
                  <div className="flex items-center gap-1">
                    <Button
                      variant="secondary"
                      size="sm"
                      aria-label={'Remove one ' + label}
                      disabled={!quantity || working}
                      onClick={() => onAdjust(dish.dish_id, quantity - 1)}
                    >
                      −
                    </Button>
                    <span
                      aria-label="Your quantity"
                      className="min-w-5 text-center text-sm tabular-nums"
                    >
                      {quantity}
                    </span>
                    <Button
                      variant="secondary"
                      size="sm"
                      aria-label={'Add one ' + label}
                      disabled={blocked || quantity >= 50 || working || Boolean(menuError)}
                      onClick={() => onAdjust(dish.dish_id, quantity + 1)}
                    >
                      +
                    </Button>
                  </div>
                </li>
              );
            })}
          </ul>
        </section>
      )}
    </>
  );
}
