# Phase 5D.2.1 — Product Quality, Conversational UX & Technical Remediation

**Status:** Complete (uncommitted on `feature/genie-agent`, awaiting owner review)  
**Scope:** Pre-checkout remediation from owner and external reviewer feedback on all 14 Phase 5D.2 screenshots. No checkout/order-tracking UI (`Phase 5D.3`), no shared Neon migrations, no live LLM calls, no `data/` or `TWIGGY_BRIEF.md` changes.

## Root Causes & Remediations

1. **Duplicate Recommendation Prose Dump** — `backend/app/agent/orchestrator.py` appended `\n\nVerified options:\n...` with raw `[Dxxxx]`/`[Rxxx]` IDs and pipe-separated attributes even when `ToolCallResultEvent.structured_data` delivered interactive cards.
   - Added bounded-subset-safe server summaries (`_build_search_summary_text`, `_build_menu_summary_text`) and `conversational_summary` inside `structured_data` and `chat_messages.structured_payload`.
   - Preserved verbatim `TextDeltaEvent` text for external/plain-text SSE callers and independent regressions (`test_agent_orchestrator.py:194`, `test_agent_guardrail_remediation.py:151`).
   - React UI displays only the concise summary + redesigned cards; verbatim verification records sit inside the collapsed tool disclosure.
2. **Customer-Facing Error Presentation** — `orchestrator.py` emitted `(BUDGET_EXCEEDED)` directly into user text without structured metadata.
   - Added optional `ToolCallErrorEvent.details` (default `None`, redacted by `to_sse()`) and persisted scrubbed `error_meta` (including verified `projected_total`, `budget`, `over_by`, `preserved_quantity`, and `preserved_total` from already-read cart state).
   - Built `frontend/src/lib/errors/errorPresentation.ts` (17 typed error classes) and `ErrorPresentationCard.tsx` with functional contextual actions (`Keep 1`, `Find lower-priced options`, `View cart`, `Review budget`, `Refresh cart`, `Try again` for safe pre-write errors only) and expandable sanitized `Technical details`.
3. **Allergen, Budget & Dev Placeholder Copy** — Replaced `peanut-free` in `Illustrations.tsx` with `No peanuts listed`, changed inclusive saved budget chips (`WelcomeWorkspace.tsx`, `Display.tsx`) from `Under ₹300` to `Up to ₹300` (reserving `under ₹300` for strict `< ₹300` requests), and removed all `Phase 5D.3` labels (`CartPanel.tsx`, `ChatWorkspace.tsx`, `OrdersPlaceholderPage.tsx`).
4. **Food Recommendation Cards Redesign** — Flattened single-dish restaurants to eliminate nested borders, grouped multi-dish restaurants with hairlines, enlarged original representative SVGs, hid raw IDs from ordinary UI (retained internally + in collapsed verification record), separated dish vs kitchen ratings, consolidated a single primary `+ Add` action with a compact full-width mobile secondary row (`Menu`, `Ask`, `Alternatives`), and labeled representative illustrations clearly.
5. **Single Calm Loading Indicator** — `ToolActivityDisclosure.tsx` stays collapsed while running and `ChatWorkspace.tsx` hides its fallback spinner while any tool step is running, yielding one calm spinner at any moment. Latency renders in a separate `whitespace-nowrap` span so it never truncates on mobile.
6. **Conversation History Restoration** — Reused the existing `chat_messages.structured_payload` column (zero database migrations). Persists bounded, scrubbed `recommendations` (latest 4), `tool_activity` (max 10), `conversational_summary`, and `error_meta`. Added defense-in-depth secret blocking in `agent_store._scrub_public`. Restored cards render with a `Saved result` badge noting prices are re-checked on action.
7. **Toast, Jump-to-Latest & Auto-Scroll** — `ToastProvider.tsx` auto-dismisses (`3.2s` success / `4.0s` info / `5.5s` error), deduplicates identical active toasts, clears on route navigation via `ToastRouteWatcher`, keeps timers strictly outside React state updaters, and positions top-center below the header. Moved `Jump to latest` into a dedicated sticky row above the composer with `scroll-mb-40` on `bottomRef`. New recommendation turns scroll to reveal summary + first card.
8. **Logout `HTTP 401` Race** — Wired `AbortSignal` into `CartContext` and `AppShell`'s React Query `queryFn`, aborts in-flight cart/session/stream requests before calling `logoutApi`, and passes `expectedUserId` into `applyCartSnapshot` so stale cross-account SSE callbacks can never overwrite another user's cart.
9. **Dev Advisories & Entry Bundle** — Upgraded `vitest` (`5.1.2`), `vite` (`6.4.6`), and `jsdom` (`31.3.0`) without `--force` or unsafe overrides (`npm audit`: `5` dev-only → `0`; `npm audit --omit=dev`: `0`). Lazy-loaded `ChatWorkspace` and switched `motion/react` to `LazyMotion` + `domAnimation` + `m`, shrinking entry JS from `545.80 kB` (`169.39 kB` gzip) to `451.10 kB` (`142.78 kB` gzip) with zero Vite chunk warning.

## CodeRabbit Review (`0.9.9`)
- Reviewed `75` uncommitted/untracked files (`CR_REV_EXIT=0`, `6` findings, **`6/6` fixed**):
  1. `orchestrator.py`: retain latest 4 `ui_recommendations` (evict oldest) so `last_options` and saved cards stay aligned.
  2. `CartContext.tsx`: check `abortRef.current === controller` before clearing `loading` / `abortRef`.
  3. `CartContext.tsx` + `ChatWorkspace.tsx`: guard `applyCartSnapshot` with `expectedUserId` against cross-account queued SSE callbacks.
  4. `sse/parser.ts`: immediate CR-delimited (`\r\r`) frame dispatch using `skipLeadingLf` while preserving split CRLF handling.
  5. `ToolActivityDisclosure.tsx` + `errorPresentation.ts`: recursive key redaction before `JSON.stringify` in diagnostic views.
  6. `chatAndCart.test.tsx`: assert both `Try again` and `Retry same message` absent and `streamCalls` length strictly `2` on `REQUEST_OUTCOME_UNCERTAIN`.

## Final Technical Verification Pass (2026-12-25)

- **User-bubble IDs separated cleanly (zero regex, zero migration):** Added optional `display_text` (`max_length=500`) to `ChatStreamRequest`, included it in `compute_chat_request_hash` when provided (byte-identical when `None`), forwarded it through `api/chat.py` → `orchestrator.run_turn(..., user_display_text=...)`, and stored it solely inside the user row's `chat_messages.structured_payload["display_text"]`. Action buttons (`Add`, `Menu`, `Ask`, `Alternatives`) keep exact `(Dxxxx)`/`(Rxxx)` IDs in `message` while displaying clean names in live and restored bubbles. User-authored messages never set `display_text`.
- **Mid-stream flash guard:** Updated `ChatWorkspace.tsx` (`hideProseForError` + `stripDeterministicVerificationTail`) so `(BUDGET_EXCEEDED)` and partial `\n\nVerified options:` chunks never flash before `done` or structured cards arrive.
- **Verification evidence:**
  - Isolated local backend (`task-2841`, `:8010`) restarted on latest code; Vite (`task-1975`, `:5173`) kept running.
  - Full combined backend suite (`task-2842`, `SQLite` + disposable `PG 18`, 448 collected): `439 passed, 1 failed (test-only import app.models.enums), 8 skipped (opt-in Neon), 1 StarletteDeprecationWarning (273.04s)`. After fixing `allergen_code="dairy"` (test-only, zero app edits), `tests/test_agent_remediation_5d21.py` (`task-2865`): **`7 passed in 11.46s`**, `RUFF_EXIT=0`, `RUF_FMT_EXIT=0`, `DATASET_EXIT=0`.
  - Confirmed `test_five_searches_retain_latest_four_and_align_summary` (evicts oldest, aligns `conversational_summary` with latest search, zero secrets) and `test_user_display_text_hash_isolation_and_historical_revalidation` (closed kitchen → `CLOSED_RESTAURANT`, price jump ₹272 → ₹450 → `BUDGET_EXCEEDED`, added `dairy` allergen → `ALLERGEN_VIOLATION`, cart stayed empty).
  - Frontend (`task-2837`): `FMT_EXIT=0`, `TSC_EXIT=0`, `LINT_EXIT=0` (`0` warnings), **`35/35` Vitest (`24.34s`, `TEST_EXIT=0`)**, `BUILD_EXIT=0` (`6.22s`, entry `451.19 kB` / `142.87 kB` gzip, lazy `ChatWorkspace` `69.55 kB` / `19.63 kB` gzip).
  - Playwright (`task-2849`): `10/10` screenshots, `0` page/overflow errors (`7` viewports), `0` logout `401`s, `badCopyHits: []` (zero `(Dxxxx)`/`(Rxxx)` in live and reloaded user bubbles), `userBIsolatedCartEmpty: true`. Visually confirmed `04` and `10`.
  - `git diff --check`: `DIFF_CHECK=0` (CRLF warnings only).
