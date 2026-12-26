# Phase 5D.2.1 — Product Quality, Conversational UX & Technical Remediation Plan

**Branch:** `feature/genie-agent` (uncommitted on top of `36d05b1`)  
**Status:** In progress  
**Scope:** Strictly pre-checkout remediation based on review of all 14 Phase 5D.2 screenshots. No checkout/order-tracking UI (`5D.3`), no shared Neon migrations, no live LLM calls, no `data/` or `TWIGGY_BRIEF.md` edits, no commits/pushes/deploys.

## Root Causes & Targets

1. **Duplicate Recommendation Prose Dump** — `orchestrator.py` appends `\n\nVerified options:\n...` (raw `[Dxxxx]`, `[Rxxx]`, pipe-separated attributes) even when `ToolCallResultEvent.structured_data` delivers the structured cards.
   - Fix: Preserve verbatim `TextDeltaEvent` text for external/plain-text SSE callers and independent regressions (`test_agent_orchestrator.py:194`, `test_agent_guardrail_remediation.py:151`). Add authoritative server-computed `summary_text` (bounded-subset-safe, never claiming global fastest/cheapest when `has_more` or truncated) and `conversational_summary` in `structured_data` and persisted `chat_messages.structured_payload`. Render concise summary + redesigned cards in the React UI and tuck verbatim technical details inside an expandable disclosure.
2. **Customer-Facing Error Presentation** — `orchestrator.py:1365` emits `Couldn't set quantity to 2 (BUDGET_EXCEEDED): ...`.
   - Fix: Preserve `error_code` for backend/independent test compatibility (`test_independent_agent_cart.py:28`), add optional `ToolCallErrorEvent.details` (backward-compatible) and persist sanitized `error_meta` (including verified `projected_total`, `budget`, `over_by`, and verified `preserved_quantity`/`preserved_total` from `cart_full`) into `structured_payload`. Build `frontend/src/lib/errors/errorPresentation.ts` covering all 17 error classes with functional contextual actions and expandable sanitized technical details.
3. **Allergen, Budget & Dev Placeholder Copy** — `Illustrations.tsx` says `peanut-free`; `WelcomeWorkspace.tsx` says `Under ₹300` for inclusive `default_budget`; `CartPanel.tsx` and `ChatWorkspace.tsx` mention `Phase 5D.3`.
   - Fix: Audit all routes/components/examples. Replace allergen claims with `No peanuts listed` / `No listed allergens` / `Matches your selected exclusions` (preserving cross-contamination warning). Distinguish inclusive saved budget (`Up to ₹300`) from explicit strict user queries (`under ₹300`). Replace all phase labels/dev placeholders with calm customer copy.
4. **Food Recommendation Cards Redesign** — Nested borders (`section` > `article`), raw `Rxxx`/`Dxxxx` IDs in primary UI, cramped wrapping actions on mobile.
   - Fix: Larger refined original SVGs, clear hierarchy (dish, price, restaurant, ETA, diet, visible allergens, separate restaurant & dish ratings, spice), single primary `Add` button, grouped secondary actions (`View menu`, `Ask`, `Alternatives`), hide IDs from ordinary UI (retain internally + inside technical disclosure), collapse outer container for single-dish restaurants, group multi-dish restaurants, label representative illustrations once per group cleanly.
5. **Single Calm Loading Indicator** — Streaming renders three simultaneous spinners (`ToolActivityDisclosure` header + running row + `ChatWorkspace` `Finding the best match…`).
   - Fix: Consolidate into one live status indicator driven by real SSE events; expand for MCP tool names, sanitized inputs/results, latency, and errors.
6. **Conversation History Restoration** — `chat_messages.structured_payload` already exists on the backend and is scrubbed by `_scrub_public`, yet `orchestrator.py` only stores `{"options_count": n}` and `ChatWorkspace.tsx` ignores it.
   - Fix: Persist bounded, sanitized `recommendations`, `tool_activity`, `conversational_summary`, and `error_meta` inside `chat_messages.structured_payload` (zero migrations, zero secrets/confirmation IDs/approval tokens/reasoning). Restore in `ChatWorkspace.tsx` with a clear `Historical result` badge (re-checked before actions; never restoring expired/consumed approvals as actionable).
7. **Toast Overlap, Jump-to-Latest Overlap & Auto-Scroll** — `ToastProvider` lingered across views overlapping the cart header; `Jump to latest` overlapped cards/text on desktop & mobile; auto-scroll jumped past recommendation cards.
   - Fix: Shorter auto-dismiss (`3.2s` success / `4.2s` info / `5.5s` error), dedup, route-change clear, non-obstructive placement. Position `Jump to latest` cleanly inside a dedicated bottom action strip right above the composer without overlapping content. Scroll newly arrived recommendations to reveal the summary + first card (preserving user scroll & mobile keyboard).
8. **Logout `HTTP 401` Console Race** — `CartContext.refreshCart()` and `AppShell` `sessionsQuery` could remain in flight when `logout()` invalidated the token.
   - Fix: Wire `AbortSignal` into `CartContext` and `AppShell`'s React Query `queryFn`, abort/cancel in-flight queries and bump session/cart epochs **before** calling `logoutApi`, suppress only logout-aborted requests, keep genuine `401`s visible, and add a regression test.
9. **Dev Advisories (`npm audit`) & Entry Bundle (`545.80 kB`)** — Upgrade `vitest@5.1.2` (+ `vite@^6.4.1`) and `jsdom@31.3.0` on Node `v24.16.0` (no `--force`). Lazy-load `ChatWorkspace` and switch `motion/react` to `LazyMotion` + `domAnimation` + `m` without raising Vite's warning threshold.

## Verification Gates
- Backend: Restart isolated Alembic-0004 server, run full isolated regression suite (SQLite + disposable PG 18), Ruff lint & format, `validate_dataset.py`.
- Frontend: `format:check`, `typecheck`, `lint`, `test`, `build`, `npm audit --omit=dev`, `npm audit`.
- Browser: Playwright across 7 viewports (`360×800`, `390×844`, `768×1024`, `1024×768`, `1366×768`, `1440×900`, `1920×1080`), capture & visually inspect 10 sanitized screenshots (`01-refined-desktop-welcome` .. `10-refined-error-recovery`).
- Review: `coderabbit doctor` + `coderabbit review --uncommitted --include-untracked --agent`, fix confirmed issues, re-run affected/complete checks, secret/path/email scan, `git diff --check`.
- Docs: Update 10 docs/GSD + create `docs/PHASE_5D21_REMEDIATION.md`.
