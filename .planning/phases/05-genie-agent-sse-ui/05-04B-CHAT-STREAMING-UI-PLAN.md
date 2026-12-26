# Phase 5D.2 Plan — Conversational Ordering UI, Real SSE Streaming & Interactive Food Discovery

**Date:** 2026-12-25 · **Branch:** `feature/genie-agent` (base `36d05b1`, preserving uncommitted Phase 5D.1)  
**Scope:** Real authenticated `fetch`+`ReadableStream` SSE streaming chat, robust chunk/UTF-8 parser across all 14 canonical events, customer-facing copy & visual refinements, interactive structured restaurant/dish recommendation cards, original cuisine category SVG artwork (`docs/ASSET_SOURCES.md`), visible MCP tool activity traces, recent conversation history & restoration, authoritative cart synchronization, durable `client_request_id` idempotency & failure recovery, Vitest/RTL + backend regression tests, Playwright 14-screenshot verification & polish pass, and CodeRabbit review.

**Explicitly Deferred to Phase 5D.3:** Dedicated checkout approval modal/cards, high-value `> ₹2,000` second-step UI, full cart quantity editing controls, and full order tracking/cancellation workspace (no auto-approval ever).

---

## Key Architectural Decisions

1. **Minimal backward-compatible SSE extension (exact 14 event types preserved):**
   - `ToolCallResultEvent` currently emits flat `sanitized_summary` counts only. Add optional `structured_data: dict[str, Any] | None = None` in `backend/app/agent/events.py`.
   - Populate strictly allowlisted, redacted, bounded projections (`search_results` and `menu_results`, zero descriptions/secrets/PII) inside `backend/app/agent/orchestrator.py` from actual MCP tool output — never parse commerce facts from LLM prose.
2. **Separate streaming timeout policy:**
   - Generic REST client keeps `15s` timeout; `streamChat()` uses a dedicated `135s` total ceiling (above backend `120s` turn deadline + `15s` cleanup reserve) with an idle heartbeat timeout (`45s`, above backend `15s` `: keep-alive` comments) and explicit `AbortController` support.
3. **Robust SSE parser (`frontend/src/lib/sse/parser.ts`):**
   - Pure incremental `TextDecoder('utf-8', { stream: true })` line/frame parser handling chunk-split UTF-8 (`₹`, Tamil, Hindi), CRLF/LF, multi-line `data:`, `: keep-alive` comments, empty frames, malformed JSON, unexpected EOF (never treated as success), duplicate `(turn_id, seq)` replay suppression, and all 14 canonical event discriminators.
4. **Original food artwork (`docs/ASSET_SOURCES.md`):**
   - Zero unreliable external URLs and zero fabricated restaurant photography. Create cohesive original category SVG illustrations (dosa, paneer, biryani, chole bhature, south indian, north indian, pizza, desserts, default bowl) mapped generically by cuisine/dish keywords (never hardcoded dish/restaurant IDs) and clearly labelled as representative category artwork.
5. **Single source of truth for cart & conversation state:**
   - Cart hydrates from `GET /api/cart` on auth/restore/recovery and updates strictly from `cart_updated` events when `cart.version >= currentVersion` (never overwriting newer versions with stale events).
   - Recent sessions hydrate from `GET /api/chat/sessions`, restore via `GET /api/chat/sessions/{id}` and paginated `/messages`, clear all private cached queries on logout/account change, and never clear the cart on **New conversation**.
6. **Idempotent send & failure recovery:**
   - Every intentional user action receives a fresh `client_request_id`; safe pre-write retries preserve the exact ID & payload. `REQUEST_OUTCOME_UNCERTAIN`, post-write SSE errors, and unexpected EOF never auto-replay mutations — they reconcile `GET /api/cart` (and session detail when known) and show honest customer-friendly guidance.
7. **Dependency audit stance:**
   - `npm audit --omit=dev`: `0` vulnerabilities. Full audit's `5` advisories are strictly dev-only (`vitest`/`@vitest/mocker`/`tinypool` → patched only in breaking `vitest@5.1.2`; `jsdom` → `parse5` → patched only in breaking `jsdom@31.3.0`). No `npm audit fix --force`; documented transparently.

---

## Execution Checklist

1. Add optional `ToolCallResultEvent.structured_data` + strict `search_restaurants` / `get_menu` projections + backend regression test (`tests/test_agent_structured_events.py`).
2. Update `frontend/src/types/api.ts`, `frontend/src/lib/sse/parser.ts`, `frontend/src/lib/api/{chat,cart,catalog}.ts`, and `frontend/src/components/brand/FoodCategoryArtwork.tsx` (`docs/ASSET_SOURCES.md`).
3. Apply Phase 5D.1 customer-facing copy refinements and visual upgrades across `AuthSplitLayout`, `Illustrations`, `OnboardingPage`, `PreferencesForm`, `WelcomeWorkspace`, `CartPanel`, `AppShell`.
4. Build conversational workspace (`ChatWorkspace`, `ChatMessageList`, `ToolActivityDisclosure`, `RecommendationCards`, `MessageComposer` stop/retry/scroll-to-latest), wire real `GET /api/chat/sessions*` sidebar & history restoration, and wire authoritative `GET /api/cart` + `cart_updated` live cart sync.
5. Add comprehensive Vitest/RTL tests (SSE parser, UTF-8, duplicate replay, missing `done`, stale cart version, idempotency, tool activity, dish ID preservation, budget rejection, user isolation) and run full backend regression suite (since `events.py` + `orchestrator.py` changed).
6. Run isolated local FastAPI server (Alembic `0004` temp SQLite + deterministic multi-turn mock provider + real local `/mcp` + Fernet key) with Playwright 14-screenshot verification, inspect rendered PNGs, apply >=1 visual polish pass, run `coderabbit review`, update docs/GSD, and deliver 23-point final report.
