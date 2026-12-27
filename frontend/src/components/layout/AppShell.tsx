import { lazy, Suspense, useEffect, useState } from 'react';
import { NavLink, Outlet, useNavigate } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  LogOut,
  MapPin,
  Menu,
  MessageSquare,
  MessageSquarePlus,
  PanelLeftClose,
  PanelLeftOpen,
  ReceiptText,
  RefreshCw,
  ShoppingBag,
  SlidersHorizontal,
  Users,
} from 'lucide-react';
import { listChatSessionsApi } from '../../lib/api/chat';
import { TwiggyWordmark } from '../brand/TwiggyBrand';
import { useToast } from '../feedback/ToastProvider';
import { Button, IconButton } from '../ui/Button';
import { Avatar, DietaryBadge, Skeleton } from '../ui/Display';
import { Drawer } from '../ui/Drawer';
import { cn } from '../ui/cn';
import { useAuth } from '../../features/auth/AuthContext';
import { useCart } from '../../features/cart/CartContext';
import { CartPanelContent, DesktopCartAside } from '../../features/cart/CartPanel';
import { CheckoutProvider, useCheckout } from '../../features/checkout/CheckoutContext';

const CheckoutSheet = lazy(() =>
  import('../../features/checkout/CheckoutSheet').then((m) => ({ default: m.CheckoutSheet })),
);

interface AppShellProps {
  onNewConversation?: () => void;
}

export function AppShell(props: AppShellProps) {
  return (
    <CheckoutProvider>
      <AppShellInner {...props} />
    </CheckoutProvider>
  );
}

function AppShellInner({ onNewConversation }: AppShellProps) {
  const { profile, token, logout } = useAuth();
  const {
    cart,
    itemCount,
    loading: cartLoading,
    error: cartError,
    isMutating: cartMutating,
    pendingDishIds,
    clearing: cartClearing,
    actionError: cartActionError,
    clearActionError: clearCartActionError,
    refreshCart,
    setItemQuantity,
    removeItem,
    clearCart,
    cancelCartRequests,
  } = useCart();
  const {
    pendingPreview,
    placedOrder,
    isSheetOpen: checkoutSheetOpen,
    isPreviewFreshForCart,
    uncertainOutcome,
    isSubmitting: checkoutSubmitting,
    openSheet: openCheckoutSheet,
    clearCheckoutState,
    requestPreview,
  } = useCheckout();
  const { notify } = useToast();
  const queryClient = useQueryClient();
  const navigate = useNavigate();

  const [collapsed, setCollapsed] = useState(false);
  const [navDrawerOpen, setNavDrawerOpen] = useState(false);
  const [cartDrawerOpen, setCartDrawerOpen] = useState(false);
  const [loggingOut, setLoggingOut] = useState(false);
  const [chatBlockedForRecovery, setChatBlockedForRecovery] = useState(false);
  const [chatStreaming, setChatStreaming] = useState(false);
  const [isMobile, setIsMobile] = useState(() =>
    typeof window !== 'undefined' ? window.matchMedia('(max-width: 639px)').matches : false,
  );

  useEffect(() => {
    const mq = window.matchMedia('(max-width: 639px)');
    const onChange = (event: MediaQueryListEvent) => setIsMobile(event.matches);
    setIsMobile(mq.matches);
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);

  const sessionsQuery = useQuery({
    queryKey: ['chat-sessions', profile?.user_id],
    queryFn: ({ signal }) => listChatSessionsApi(token!, { limit: 15, offset: 0 }, signal),
    enabled: Boolean(token && profile?.user_id && !loggingOut),
    staleTime: 15_000,
  });

  const handleLogout = async () => {
    if (loggingOut) return;
    setLoggingOut(true);
    try {
      // Abort all in-flight data requests before revoking the token server-side
      // so background polls never race logout into spurious HTTP 401 errors.
      clearCheckoutState();
      cancelCartRequests();
      await queryClient.cancelQueries();
      queryClient.clear();
      onNewConversation?.();
      await logout();
      notify('Signed out safely.', 'info');
      navigate('/login', { replace: true });
    } finally {
      setLoggingOut(false);
    }
  };

  const handleReviewOrder = (closeCartDrawer: boolean) => {
    if (closeCartDrawer) {
      setCartDrawerOpen(false);
    }
    requestPreview();
  };

  const handleResumePreview = (closeCartDrawer: boolean) => {
    if (closeCartDrawer) {
      setCartDrawerOpen(false);
    }
    openCheckoutSheet();
  };

  const sharedCartProps = {
    profile,
    cart,
    itemCount,
    loading: cartLoading,
    error: cartError,
    actionError: cartActionError,
    pendingDishIds,
    clearing: cartClearing,
    isMutating: cartMutating || checkoutSubmitting,
    reviewDisabled: chatBlockedForRecovery || chatStreaming || Boolean(uncertainOutcome),
    pendingPreview,
    previewFresh: isPreviewFreshForCart,
    onRetry: () => void refreshCart(),
    onDismissActionError: clearCartActionError,
    onUpdateQuantity: (dishId: string, qty: number) => void setItemQuantity(dishId, qty),
    onRemoveItem: (dishId: string) => void removeItem(dishId),
    onClearCart: () => void clearCart(),
    onReviewPreferences: () => {
      setCartDrawerOpen(false);
      navigate('/profile');
    },
  };

  const handleNewChat = () => {
    onNewConversation?.();
    setNavDrawerOpen(false);
    navigate('/');
  };

  const navLinkClass = ({ isActive }: { isActive: boolean }) =>
    cn(
      'flex min-h-10 items-center gap-2.5 rounded-[11px] px-3 py-2 text-[14px] font-medium transition-colors duration-150',
      isActive
        ? 'bg-brand-50 font-semibold text-brand-800'
        : 'text-ink-secondary hover:bg-surface-subtle hover:text-ink',
    );

  const renderSidebarBody = (isCompact: boolean, closeOnNav: boolean) => (
    <div className="flex h-full flex-col justify-between gap-4 p-3">
      <div className="flex min-h-0 flex-1 flex-col space-y-4">
        {!isCompact ? (
          <Button
            fullWidth
            leftIcon={<MessageSquarePlus className="h-4 w-4" aria-hidden="true" />}
            onClick={handleNewChat}
          >
            New conversation
          </Button>
        ) : (
          <IconButton
            label="New conversation"
            onClick={handleNewChat}
            className="mx-auto flex h-10 w-10 bg-brand-700 text-white hover:bg-brand-800 hover:text-white"
          >
            <MessageSquarePlus className="h-4 w-4" aria-hidden="true" />
          </IconButton>
        )}

        {!isCompact && (
          <div className="min-h-0 flex-1 overflow-y-auto px-1">
            <p className="px-1 text-[11px] font-semibold uppercase tracking-[0.07em] text-ink-muted">
              Recent conversations
            </p>
            <div className="mt-2 space-y-1">
              {sessionsQuery.isLoading && (
                <div className="space-y-1.5 px-1">
                  <Skeleton className="h-9 w-full" />
                  <Skeleton className="h-9 w-full" />
                </div>
              )}

              {sessionsQuery.isError && (
                <div className="rounded-[10px] border border-red-200 bg-danger-soft px-3 py-2 text-[12px] text-danger">
                  <p>Couldn&apos;t load history.</p>
                  <button
                    type="button"
                    onClick={() => void sessionsQuery.refetch()}
                    className="mt-1 inline-flex cursor-pointer items-center gap-1 font-semibold underline"
                  >
                    <RefreshCw className="h-3 w-3" aria-hidden="true" />
                    Retry
                  </button>
                </div>
              )}

              {!sessionsQuery.isLoading &&
                !sessionsQuery.isError &&
                (sessionsQuery.data?.sessions.length ?? 0) === 0 && (
                  <p className="rounded-[10px] border border-dashed border-border px-3 py-2.5 text-[12.5px] leading-snug text-ink-muted">
                    Your conversations will appear here.
                  </p>
                )}

              {sessionsQuery.data?.sessions.map((session) => (
                <NavLink
                  key={session.conversation_id}
                  to={`/c/${session.conversation_id}`}
                  onClick={() => closeOnNav && setNavDrawerOpen(false)}
                  className={({ isActive }) =>
                    cn(
                      'flex items-center gap-2 rounded-[10px] px-2.5 py-2 text-[13px] transition-colors',
                      isActive
                        ? 'bg-brand-50 font-semibold text-brand-800'
                        : 'text-ink-secondary hover:bg-surface-subtle hover:text-ink',
                    )
                  }
                >
                  <MessageSquare className="h-3.5 w-3.5 shrink-0 opacity-70" aria-hidden="true" />
                  <span className="truncate">{session.title || 'New conversation'}</span>
                </NavLink>
              ))}
            </div>
          </div>
        )}

        <nav aria-label="Primary navigation" className="space-y-1">
          <NavLink
            to="/orders"
            onClick={() => closeOnNav && setNavDrawerOpen(false)}
            className={navLinkClass}
            title={isCompact ? 'My orders' : undefined}
          >
            <ReceiptText className="h-4.5 w-4.5 shrink-0" aria-hidden="true" />
            {!isCompact && <span>My orders</span>}
          </NavLink>
          <NavLink
            to="/groups"
            onClick={() => closeOnNav && setNavDrawerOpen(false)}
            className={navLinkClass}
            title={isCompact ? 'Group orders' : undefined}
          >
            <Users className="h-4.5 w-4.5 shrink-0" aria-hidden="true" />
            {!isCompact && <span>Group orders</span>}
          </NavLink>
          <NavLink
            to="/profile"
            onClick={() => closeOnNav && setNavDrawerOpen(false)}
            className={navLinkClass}
            title={isCompact ? 'Preferences' : undefined}
          >
            <SlidersHorizontal className="h-4.5 w-4.5 shrink-0" aria-hidden="true" />
            {!isCompact && <span>Preferences</span>}
          </NavLink>
        </nav>
      </div>

      {/* Authenticated user footer */}
      <div className="space-y-2 border-t border-border pt-3">
        {profile && !isCompact && (
          <NavLink
            to="/profile"
            onClick={() => closeOnNav && setNavDrawerOpen(false)}
            className="flex items-center gap-2.5 rounded-[12px] px-2.5 py-2 transition-colors hover:bg-surface-subtle"
          >
            <Avatar name={profile.full_name} email={profile.email} size="sm" />
            <div className="min-w-0 flex-1">
              <p className="truncate text-[13.5px] font-semibold text-ink">
                {profile.full_name || 'Your profile'}
              </p>
              <p className="truncate text-xs text-ink-muted">{profile.email ?? profile.city}</p>
            </div>
          </NavLink>
        )}

        {!isCompact ? (
          <button
            type="button"
            disabled={loggingOut}
            onClick={() => void handleLogout()}
            className="flex min-h-10 w-full cursor-pointer items-center gap-2.5 rounded-[11px] px-3 py-2 text-[14px] font-medium text-ink-secondary transition-colors hover:bg-danger-soft hover:text-danger disabled:opacity-50"
          >
            <LogOut className="h-4.5 w-4.5 shrink-0" aria-hidden="true" />
            <span>{loggingOut ? 'Signing out…' : 'Log out'}</span>
          </button>
        ) : (
          <IconButton
            label="Log out"
            onClick={() => void handleLogout()}
            disabled={loggingOut}
            className="mx-auto flex hover:bg-danger-soft hover:text-danger"
          >
            <LogOut className="h-4.5 w-4.5" aria-hidden="true" />
          </IconButton>
        )}
      </div>
    </div>
  );

  const locationSummary = profile?.address?.trim()
    ? `${profile.city} · ${profile.address.trim()}`
    : (profile?.city ?? 'Bengaluru');

  return (
    <div className="flex min-h-dvh w-full bg-canvas text-ink">
      {/* Desktop collapsible left navigation */}
      <aside
        aria-label="Workspace sidebar"
        className={cn(
          'hidden h-dvh shrink-0 flex-col border-r border-border bg-surface transition-[width] duration-200 lg:sticky lg:top-0 lg:flex',
          collapsed ? 'w-[72px]' : 'w-[var(--sidebar-width)]',
        )}
      >
        <div
          className={cn(
            'flex h-16 shrink-0 items-center border-b border-border px-3',
            collapsed ? 'justify-center' : 'justify-between',
          )}
        >
          {!collapsed && <TwiggyWordmark size="sm" className="pl-1" />}
          <IconButton
            label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
            size="sm"
            onClick={() => setCollapsed((prev) => !prev)}
          >
            {collapsed ? (
              <PanelLeftOpen className="h-4 w-4" aria-hidden="true" />
            ) : (
              <PanelLeftClose className="h-4 w-4" aria-hidden="true" />
            )}
          </IconButton>
        </div>
        <div className="flex-1 overflow-y-auto">{renderSidebarBody(collapsed, false)}</div>
      </aside>

      {/* Central primary workspace */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-20 flex h-16 shrink-0 items-center justify-between gap-3 border-b border-border bg-canvas/90 px-3 backdrop-blur-md safe-area-top sm:px-5">
          <div className="flex min-w-0 items-center gap-2">
            <IconButton
              label="Open navigation menu"
              className="lg:hidden"
              onClick={() => setNavDrawerOpen(true)}
            >
              <Menu className="h-5 w-5" aria-hidden="true" />
            </IconButton>

            <div className="lg:hidden">
              <TwiggyWordmark size="sm" compact />
            </div>

            <div className="flex min-w-0 items-center gap-2 rounded-full border border-border bg-surface px-3 py-1.5 text-[13px]">
              <MapPin className="h-3.5 w-3.5 shrink-0 text-brand-500" aria-hidden="true" />
              <span className="truncate font-medium text-ink" title={locationSummary}>
                {locationSummary}
              </span>
              {profile?.uses_fallback_coordinates && (
                <span className="hidden shrink-0 rounded-full bg-surface-subtle px-2 py-0.5 text-[11px] font-medium text-ink-muted sm:inline">
                  Central
                </span>
              )}
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-2">
            {profile && (
              <NavLink
                to="/profile"
                className="hidden sm:inline-flex"
                title="Edit food preferences"
              >
                <DietaryBadge diet={profile.diet} compact />
              </NavLink>
            )}
            <button
              type="button"
              onClick={() => setCartDrawerOpen(true)}
              aria-label={`Open cart (${itemCount} item${itemCount === 1 ? '' : 's'})`}
              className="inline-flex h-10 cursor-pointer items-center gap-2 rounded-[11px] border border-border-strong bg-surface px-3 text-sm font-semibold text-ink transition-colors hover:bg-surface-subtle xl:hidden"
            >
              <ShoppingBag className="h-4 w-4 text-brand-600" aria-hidden="true" />
              <span className="tabular-nums">{itemCount}</span>
            </button>
          </div>
        </header>

        <main className="flex-1 min-w-0">
          <Outlet
            context={{
              openCartDrawer: () => setCartDrawerOpen(true),
              onRecoveryBlockChange: setChatBlockedForRecovery,
              onStreamingChange: setChatStreaming,
            }}
          />
        </main>
      </div>

      <DesktopCartAside
        {...sharedCartProps}
        onReviewOrder={() => handleReviewOrder(false)}
        onResumePreview={() => handleResumePreview(false)}
      />

      {/* Mobile / tablet navigation drawer */}
      <Drawer
        open={navDrawerOpen}
        onClose={() => setNavDrawerOpen(false)}
        title="Menu"
        headerContent={<TwiggyWordmark size="sm" />}
        side="left"
      >
        {renderSidebarBody(false, true)}
      </Drawer>

      {/* Single adaptive cart overlay (right slide-over on tablet, bottom sheet on mobile) */}
      <Drawer
        open={cartDrawerOpen}
        onClose={() => setCartDrawerOpen(false)}
        title={`Your cart (${itemCount})`}
        side={isMobile ? 'bottom' : 'right'}
      >
        <CartPanelContent
          {...sharedCartProps}
          onReviewOrder={() => handleReviewOrder(true)}
          onResumePreview={() => handleResumePreview(true)}
        />
      </Drawer>

      {/* Single focused checkout preview & approval overlay (desktop side panel / mobile bottom sheet) */}
      {(checkoutSheetOpen || pendingPreview || placedOrder || uncertainOutcome) && (
        <Suspense fallback={null}>
          <CheckoutSheet profile={profile} isMobile={isMobile} />
        </Suspense>
      )}
    </div>
  );
}
