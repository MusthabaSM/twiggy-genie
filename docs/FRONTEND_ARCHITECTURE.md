# Twiggy Genie — Frontend Architecture (Phase 5D.2)

**Date:** 2026-12-25 · **Branch:** `feature/genie-agent` (base `36d05b1`, preserving uncommitted Phase 5D.1)  
**Status:** Phase 5D.1 + Phase 5D.2 implemented & verified locally against an isolated Alembic-`0004` temp-SQLite FastAPI backend with genuine local `/mcp` execution and a deterministic mock LLM provider (zero live Gemini calls, zero Neon access). Phase 5D.3 (dedicated checkout approval modals, `> ₹2,000` second-step controls, cart quantity editing, and order tracking/cancellation workspace) is pending.

---

## 1. Directory Structure

```text
frontend/
  public/
    favicon.svg                       # Original flame-leaf-sparkle brand mark
  src/
    app/
      AppRouter.tsx                   # Lazy-split routes (/login, /signup, /onboarding, /, /c/:id, /profile, /orders)
    components/
      brand/
        TwiggyBrand.tsx               # TwiggyLogoMark & TwiggyWordmark
        Illustrations.tsx             # EmptyCartIllustration & AuthHeroArtwork (example chat preview)
        FoodCategoryArtwork.tsx       # 9 original cuisine/dish SVG illustrations (docs/ASSET_SOURCES.md)
        AppSplash.tsx                 # Session restoration & route suspense splash
      feedback/
        ToastProvider.tsx             # Accessible top-right / mobile-top toast queue
      layout/
        AppShell.tsx                  # 3-region shell + live GET /api/chat/sessions sidebar + live cart badge
      ui/
        cn.ts, Button.tsx, Fields.tsx, Display.tsx, Drawer.tsx (portal + focus trap + inert)
    features/
      auth/                           # AuthContext (sessionEpochRef + transient-error retention), ProtectedRoute, Login/Signup
      onboarding/                     # OnboardingPage (city/diet summary + Edit toggle, prioritizes address/allergens/budget)
      profile/                        # PreferencesForm (shared), ProfilePage (live PATCH /api/profile)
      chat/
        WelcomeWorkspace.tsx          # Greeting, concise intro, live preference chips, 4 quick-starts
        MessageComposer.tsx           # Auto-growing multiline composer, Enter/Shift+Enter, IME guard, Stop button
        ToolActivityDisclosure.tsx    # Collapsible live MCP tool trace across all 8 readable labels + Tech JSON
        FoodRecommendations.tsx       # RestaurantCard, DishCard, SpiceIndicator, PriceDisplay, AllergenInformation, Actions
        ChatWorkspace.tsx             # Real SSE chat, RAF text batching, epoch-guarded history/stream, recovery & jump-to-latest
      cart/
        CartContext.tsx               # Single source of truth (GET /api/cart + monotonic cart_updated version guard)
        CartPanel.tsx                 # Live authoritative backend totals, items, ETA, remaining budget & preferences
      orders/
        OrdersPage.tsx                # Active & previous orders list with batch dish previews & ETA
        OrderDetailPage.tsx           # Immutable order snapshot, live polling timeline & cancel trigger
        CancelOrderDialog.tsx         # Responsive cancel confirmation dialog with dish summary
        useOrderPolling.ts            # Visibility-aware, terminal-stopping single-resource poller
    lib/
      sse/parser.ts                   # Incremental UTF-8 SSE parser (bounds, strict EOF, 14 canonical events, dedup)
      api/
        client.ts                     # Generic 15s fetch wrapper, ApiError, createClientRequestId, notifyAuthExpired
        auth.ts, cart.ts
        chat.ts                       # Dedicated 140s/45s streaming fetch+ReadableStream client + sessions/messages APIs
      formatting/index.ts             # formatInr, getTimeGreeting, getFirstName, getUserInitials
    styles/tokens.css
    types/api.ts                      # Verbatim mirrors of docs/FRONTEND_API_CONTRACT.md
    tests/
      setup.ts, apiClient.test.ts, sseParser.test.ts, authAndShell.test.tsx, chatAndCart.test.tsx
```

---

## 2. Streaming, State Ownership & Recovery Guarantees

- **Dedicated SSE transport (`chat.ts` + `sse/parser.ts`):** Uses authenticated `fetch()` + `ReadableStream` (never native `EventSource`), `140s` total / `45s` idle timeouts (separate from generic `15s` REST timeout), incremental UTF-8 decoding (`₹`, Tamil, Hindi), CRLF/LF chunk handling, strict EOF detection (never synthesizes a blank-line separator), bounded `256k`-char line / `512k`-char frame limits, `(turn_id, seq, type)` deduplication, and immediate stop on terminal `done`.
- **Stream & route epoch guards (`ChatWorkspace.tsx`):** `conversationEpochRef` and `streamEpochRef` prevent late history loads, `loadEarlier` pages, or aborted streams from mutating a newly opened conversation. `activeRouteCreatedRef` skips exactly the initial self-navigation from `message_start` and clears immediately. Composer and recommendation actions stay disabled until `activeConversationId === (routeConversationId ?? null)` with zero loading/error state.
- **Request idempotency & recovery (ADR-020):** Every new user turn receives a fresh `client_request_id`. Pre-write safe errors expose **Retry same message** reusing the exact `client_request_id` and payload. `REQUEST_OUTCOME_UNCERTAIN`, `STREAM_INTERRUPTED`, `STREAM_TOO_LARGE`, timeouts, and post-write errors never auto-replay — they await `GET /api/cart` + silent `GET /api/chat/sessions/{id}` reconciliation before unlocking sends.
- **Authoritative cart sync (`CartContext.tsx`):** Single source of truth hydrated from `GET /api/cart` and updated on `cart_updated` **only when** `snapshot.version >= current.version`. Starting a new conversation never clears the cart; logout/account switch cancels queries, clears TanStack Query cache, and resets cart state immediately.
- **Zero-secret & untrusted-data rendering:** All catalogue/model text renders through safe React text nodes (no `dangerouslySetInnerHTML`). `ToolActivityDisclosure` filters secret keys and collapses completed steps into compact summaries. Approval preview cards remain read-only in Phase 5D.2 (never auto-approve).
- **Bundle optimization:** Route-level `React.lazy` splits login, signup, onboarding, profile, and orders into 8 small async chunks (`0.81 kB`–`6.76 kB` each).
- **Local asset provenance:** See [docs/ASSET_SOURCES.md](ASSET_SOURCES.md) — 100% original inline SVGs and bundled `@fontsource/*` fonts.

---

## 3. Dependency Audit Summary

- `npm audit --omit=dev`: **`0` vulnerabilities**.
- Full `npm audit`: **`0` vulnerabilities** (upgraded `vitest@5.1.2`, `vite@6.4.6`, and `jsdom@31.3.0` on Node `v24.16.0` with zero `--force` or overrides).
- Entry bundle: `ChatWorkspace` is lazy-loaded and `motion/react` uses `LazyMotion` + `domAnimation` + `m`, reducing entry JS from `545.80 kB` (`169.39 kB` gzip) to `451.10 kB` (`142.78 kB` gzip) with zero Vite chunk warnings. See [PHASE_5D21_REMEDIATION.md](PHASE_5D21_REMEDIATION.md).

---

## 4. Remaining Work (Phase 5D.3+)

Dedicated checkout approval modals (`confirm_order`, distinct `> ₹2,000` `confirm_high_value`, `reject_preview`), full cart quantity editing controls, order list/tracker timeline/cancellation workspace, live Gemini re-check, Neon `0003`+`0004` migration, Vercel `AGENT_APPROVAL_KEY` deploy, and Phase 6 live 25–40 intent evaluations.

---

## Phase 5D.3 Update — Interactive Cart, Checkout Preview & Approval UI

- Added `frontend/src/features/checkout/{CheckoutContext,CheckoutSheet}.tsx` (lazy-loaded `15.39 kB` chunk), `frontend/src/lib/api/orders.ts` (read-only uncertain-outcome reconciliation), cart mutation helpers in `frontend/src/lib/api/cart.ts`, and exact integer-paise helpers (`parseMoneyToPaise`, `formatPaise`, `compareMoneyExact`, `sumMoneyPaise`, `formatQuantityWord`) in `frontend/src/lib/formatting/index.ts`.
- Upgraded `CartContext.tsx` (`setItemQuantity`, `removeItem`, `clearCart`, pending line locks, error preservation), `CartPanel.tsx` (stepper, trash-at-1, two-step clear, 5-state accessible budget utilization bar, `Review order`, non-redundant inline error actions, removed inner scroll trap), `FoodRecommendations.tsx` (evidence-based honest badges with ties and `"here"` bounded labels without reordering), `ToolActivityDisclosure.tsx` (concise mobile headlines e.g. `"4 matches found"`), `errorPresentation.ts` (natural-language budget copy + redacted depth-limit handling), and `ChatWorkspace.tsx` (reconciliation lock banner visible even on empty history, usable-prose precedence, typed-confirmation sync, synthetic `[action:*]` labels, resolved-error clearing, `2,000`-char composer guard).
- **Phase 5D.4 remaining:** dedicated `/orders` history, live timestamp tracking timeline, and cancellation workspace; plus Phase 5E E2E, live Gemini re-check, Neon `0003`+`0004`, Vercel `AGENT_APPROVAL_KEY`, and Phase 6 live evals.
