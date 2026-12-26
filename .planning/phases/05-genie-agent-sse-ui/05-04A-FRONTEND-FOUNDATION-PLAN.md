# Phase 5D.1 — Frontend Foundation, Design System, Auth & Responsive Shell Plan

**Branch:** `feature/genie-agent` · **Base commit:** `36d05b159fe0fc72048c42de9d763fb280b82a58`  
**Scope:** Consumer-facing React + TypeScript + Vite + Tailwind CSS foundation inside `frontend/` with original Twiggy Genie brand SVGs, warm design tokens, real FastAPI auth/profile/onboarding integration, responsive 3-region shell, Playwright browser visual verification, Vitest + RTL tests, ESLint/Prettier/TypeScript strict, CodeRabbit review, and docs (`docs/FRONTEND_ARCHITECTURE.md`, `docs/DESIGN_SYSTEM.md`).

## Architecture & Component Hierarchy

- `src/app/` — `App.tsx`, `router.tsx`, `providers.tsx` (`QueryClientProvider`, `MotionConfig`, `AuthProvider`, `ToastProvider`).
- `src/styles/` — `tokens.css` (CSS custom properties + Tailwind v4 `@theme` + Indian-language/rupee fallback + `prefers-reduced-motion`).
- `src/lib/api/` — `client.ts` (typed `fetch`, `VITE_API_BASE_URL`, `ApiError`, timeout + `AbortController`, `client_request_id` helper, `401` expiry hook), `auth.ts` (`signup`, `login`, `logout`, `getProfile`, `updateProfile`).
- `src/lib/formatting/` — `currency.ts` (INR `₹`), `greeting.ts` (time-of-day greeting, initials).
- `src/types/` — `api.ts` (verbatim Pydantic-mirrored TypeScript types from `docs/FRONTEND_API_CONTRACT.md`).
- `src/components/brand/` — `TwiggyLogoMark.tsx`, `TwiggyWordmark.tsx`, `EmptyCartIllustration.tsx`, `AuthHeroArtwork.tsx`, `AppSplash.tsx`.
- `src/components/ui/` — `Button.tsx`, `IconButton.tsx`, `TextField.tsx`, `PasswordField.tsx`, `SelectField.tsx`, `DietaryBadge.tsx`, `PreferenceChip.tsx`, `Avatar.tsx`, `Skeleton.tsx`, `Modal.tsx`, `BottomSheet.tsx`, `EmptyState.tsx`, `ErrorBanner.tsx`, `BudgetSummary.tsx`, `Spinner.tsx`.
- `src/components/feedback/` — `ToastProvider.tsx`.
- `src/components/layout/` — `AppShell.tsx` (desktop 3-region, tablet adaptive drawers, mobile top bar + drawer + bottom-sheet cart + sticky safe-area composer).
- `src/features/auth/` — `AuthContext.tsx` (tab-scoped `sessionStorage` bearer token, live `GET /api/profile` hydration, expiry recovery), `ProtectedRoute.tsx`, `AuthSplitLayout.tsx`, `LoginPage.tsx`, `SignupPage.tsx`.
- `src/features/onboarding/` — `OnboardingPage.tsx` (address, city, 4 diets, 7 mandatory allergen exclusions w/ cross-contamination notice, default budget).
- `src/features/profile/` — `PreferencesForm.tsx`, `ProfilePage.tsx`.
- `src/features/chat/` — `WelcomeWorkspace.tsx`, `MessageComposer.tsx` (auto-expanding multiline, `Enter`/`Shift+Enter`, quick-start population, Phase 5D.2 honest submit notice).
- `src/features/cart/` — `CartPanel.tsx` (empty illustration + budget summary from real profile).
- `src/features/orders/` — `OrdersPlaceholderPage.tsx` (honest empty state; no fake orders).

## Verification Gates

1. `npm run typecheck`, `npm run lint`, `npm run format:check`, `npm run test`, `npm run build`
2. Real isolated FastAPI backend (temp SQLite seeded from `data/twiggy_genie_v1/`, **zero Neon access, zero live LLM calls**) + Vite dev server + Playwright visual capture of all 10 required screenshots across `360×800`..`1920×1080`, inspect rendered PNGs, apply >= 1 visual refinement pass.
3. `npm audit --omit=dev` / full audit check (no `--force`), secret scan, `git diff --check`, CodeRabbit review.
4. Keep backend untouched; stop after Phase 5D.1 (no commit/push/deploy/Phase 5D.2).
