import { lazy, Suspense, useEffect, useRef, useState } from 'react';
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { AppSplash } from '../components/brand/AppSplash';
import { ToastRouteWatcher } from '../components/feedback/ToastProvider';
import { AppShell } from '../components/layout/AppShell';
import { useAuth } from '../features/auth/AuthContext';
import { ProtectedRoute, PublicOnlyRoute } from '../features/auth/ProtectedRoute';
import { CartProvider } from '../features/cart/CartContext';

const GroupWorkspace = lazy(() =>
  import('../features/groups/GroupWorkspace').then((m) => ({ default: m.GroupWorkspace })),
);
const JoinGroupPage = lazy(() =>
  import('../features/groups/JoinGroupPage').then((m) => ({ default: m.JoinGroupPage })),
);

const ChatWorkspace = lazy(() =>
  import('../features/chat/ChatWorkspace').then((m) => ({ default: m.ChatWorkspace })),
);
const LoginPage = lazy(() =>
  import('../features/auth/LoginPage').then((m) => ({ default: m.LoginPage })),
);
const SignupPage = lazy(() =>
  import('../features/auth/SignupPage').then((m) => ({ default: m.SignupPage })),
);
const OnboardingPage = lazy(() =>
  import('../features/onboarding/OnboardingPage').then((m) => ({ default: m.OnboardingPage })),
);
const OrdersPage = lazy(() =>
  import('../features/orders/OrdersPage').then((m) => ({
    default: m.OrdersPage,
  })),
);
const OrderDetailPage = lazy(() =>
  import('../features/orders/OrderDetailPage').then((m) => ({
    default: m.OrderDetailPage,
  })),
);
const ProfilePage = lazy(() =>
  import('../features/profile/ProfilePage').then((m) => ({ default: m.ProfilePage })),
);

export function AppRoutes() {
  const { status, profile } = useAuth();
  const queryClient = useQueryClient();
  const [composerValue, setComposerValue] = useState('');
  const [resetSignal, setResetSignal] = useState(0);
  const currentIdentity = status === 'authenticated' ? (profile?.user_id ?? null) : null;
  const lastIdentityRef = useRef<string | null>(currentIdentity);

  // M-08: Clear composer drafts, workspace state, and protected caches on auth expiry or switch
  // (skip initial null -> user session hydration so restored conversations are never wiped).
  useEffect(() => {
    const prevIdentity = lastIdentityRef.current;
    if (prevIdentity !== currentIdentity) {
      lastIdentityRef.current = currentIdentity;
      if (prevIdentity !== null) {
        setComposerValue('');
        setResetSignal((n) => n + 1);
        void queryClient.cancelQueries();
        queryClient.clear();
      }
    }
  }, [currentIdentity, queryClient]);

  const handleNewConversation = () => {
    setComposerValue('');
    setResetSignal((n) => n + 1);
  };

  return (
    <Suspense fallback={<AppSplash label="Loading Twiggy Genie…" />}>
      <ToastRouteWatcher />
      <Routes>
        <Route path="/groups/join" element={<JoinGroupPage />} />
        <Route
          path="/login"
          element={
            <PublicOnlyRoute>
              <LoginPage />
            </PublicOnlyRoute>
          }
        />
        <Route
          path="/signup"
          element={
            <PublicOnlyRoute>
              <SignupPage />
            </PublicOnlyRoute>
          }
        />
        <Route
          path="/onboarding"
          element={
            <ProtectedRoute allowOnboarding>
              <OnboardingPage />
            </ProtectedRoute>
          }
        />
        <Route
          element={
            <ProtectedRoute>
              <CartProvider>
                <AppShell onNewConversation={handleNewConversation} />
              </CartProvider>
            </ProtectedRoute>
          }
        >
          <Route
            path="/"
            element={
              <ChatWorkspace
                composerValue={composerValue}
                onComposerChange={setComposerValue}
                resetSignal={resetSignal}
              />
            }
          />
          <Route
            path="/c/:conversationId"
            element={
              <ChatWorkspace
                composerValue={composerValue}
                onComposerChange={setComposerValue}
                resetSignal={resetSignal}
              />
            }
          />
          <Route path="/groups/:groupId?" element={<GroupWorkspace key={currentIdentity} />} />
          <Route path="/profile" element={<ProfilePage />} />
          <Route path="/orders" element={<OrdersPage />} />
          <Route path="/orders/:orderId" element={<OrderDetailPage />} />
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </Suspense>
  );
}

export function AppRouter() {
  return (
    <BrowserRouter>
      <AppRoutes />
    </BrowserRouter>
  );
}
