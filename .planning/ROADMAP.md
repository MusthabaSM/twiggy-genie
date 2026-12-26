# Roadmap: Twiggy Genie

**Detailed Plan:** See [docs/ROADMAP.md](../docs/ROADMAP.md) for deadline pacing, exit gates, risk mitigations, and early smoke test architecture.

## Overview

Build Twiggy Genie from a contract-first foundation into a deployed, MCP-verified, guardrailed AI food-ordering application before the target deadline of **26 Dec 2026 11:59 PM IST** (public rules; dashboard shows 27 Dec 2026 11:59 PM IST — target the earlier date until clarified). Core mandatory work completes in Phases 1–6; bonus features remain deferred in Phase 7 until all core scorecard rows reach `Live verified`.

## Phases

- [x] **Phase 0: Initialization & Planning** - GSD setup, contract lock, architecture, docs, and risk register
- [x] **Phase 0.5: Repository Preparation (INSERTED)** - Local Git (`main`), `.gitignore`, `.env.example`, `README.md`, `ARCHITECTURE.md`, Codex audit integration, and CodeRabbit workflow check
- [x] **Phase 1: Foundation, Schema & Seed Pipeline** - Backend scaffold, DB schema (`0001_commerce`, 14 tables), idempotent dataset seed (120/3,000/7/3,133), and shared DB contract
- [x] **Phase 1.5: Integration Review Fixes & Branch Push (INSERTED)** - `/ready` schema/seed checks, `500` correlation ID, 6 city centroids, Ruff clean, CodeRabbit review, and pushed `feature/backend-foundation`
- [x] **Phase 2: Auth, Remote `/mcp` Vertical Slice & Early Smoke Test** - Local gate complete & merged (`7712254`); public Vercel HTTPS smoke deploy ready for owner
- [x] **Phase 3: Safe Commerce, Cart, Confirmation & Guardrails** - All 8 MCP tools (`3A`–`3D`), `0002_checkout_context` on dev Neon, Phase 3B.3 `clock_timestamp()` CTE fix, atomic `Cart.version`, persistent cart constraints, ₹2,000/₹2,001 token gate, lifecycle & cancellation, PG 18 concurrency, CodeRabbit triage
- [x] **Phase 4: Order Lifecycle & All 8 MCP Tools** - Delivered in Phase 3C/3D (`track_order`, `cancel_order`, exact 8 typed MCP schemas, terminal `CANCELLED`)
- [ ] **Phase 5: Genie Agent, SSE Streaming & React UI** - **5A–5C.5 locally checkpointed** (`36d05b1`, `437/437` tests, `70/70` independent regressions, `0004` durable idempotency, CodeRabbit `76` files `CR_EXIT=0`, `FRONTEND_API_CONTRACT.md`, `23` live Gemini calls) + **5D.1 frontend foundation verified locally** (uncommitted, `16/16` Vitest + RTL, CodeRabbit `6/6` fixed); `05-04B`..`05-05` pending
- [ ] **Phase 6: Live Evals, Real MCP Verification, Docs & Submission** - 25–40 intent eval run, external MCP client transcript, incognito & live checks, README/ARCHITECTURE/submission prep
- [ ] **Phase 7: Bonus Features (Deferred)** - Hinglish first, then preference memory / pushed tracking / voice / suggestions only after core is live-verified

## Phase Details

### Phase 0: Initialization & Planning
**Goal**: Lock organizer contract, architecture, decisions, scorecard baseline, and GSD Core tracking without touching `data/`, `scripts/`, or `tests/`.
**Depends on**: Nothing (completed 2026-12-24)
**Requirements**: Planning baseline for all v1 requirements
**Success Criteria**:
  1. `docs/REQUIREMENTS.md`, `docs/ROADMAP.md`, `docs/SCORECARD.md`, `docs/AI_USAGE_LOG.md`, and `docs/DECISIONS.md` exist and align with `TWIGGY_BRIEF.md`.
  2. `.planning/` initialized for GSD Core 1.24.0 without altering Git history or `TWIGGY_BRIEF.md`.
  3. Missing prerequisites, CodeRabbit status, and open design decisions are documented clearly.

### Phase 1: Foundation, Schema & Seed Pipeline
**Goal**: Establish modular FastAPI + SQLAlchemy + Alembic + PostgreSQL scaffold, exact Pydantic schemas for the 8 MCP tools, Docker configuration, and idempotent seed loader (consuming validated dataset once Codex confirms it).
**Depends on**: Phase 0 + dataset availability / Codex validation
**Requirements**: [COMM-01, ENG-01]
**Success Criteria**:
  1. Clean SQLAlchemy schema models users, profiles, restaurants, dishes, carts, cart_items, confirmations, orders, order_items, order_events, and tool/eval audit logs.
  2. Seed importer preserves `R001–R120` and `D0001–D3000` with zero duplicates on repeated runs.
  3. Shared Pydantic contracts match reserved MCP tool names and API endpoints verbatim.

### Phase 2: Auth, Remote `/mcp` Vertical Slice & Early Smoke Test
**Goal**: Ship real signup/login/profile, `POST /api/eval/token` creating fresh isolated users, bearer-authenticated Streamable HTTP `/mcp` with one working tool (`search_restaurants`), Vercel deployment readiness (primary target; Docker optional), and deploy an early smoke test to a public HTTPS URL.
**Depends on**: Phase 1 & 1.5
**Requirements**: [AUTH-01, AUTH-02, AUTH-03, AUTH-04, MCP-01, ENG-02]
**Success Criteria**:
  1. `POST /api/eval/token` creates distinct users per call and tokens authenticate both `/api/*` and `/mcp`.
  2. Two-user isolation tests prove user A cannot read/modify user B's cart, confirmations, or orders.
  3. Public HTTPS smoke URL responds to `/health`, `/ready`, `/api/eval/token`, and remote Streamable HTTP `/mcp` initialize + tool call.
**Plans**: 2 plans

Plans:
- [x] `02-01`: Signup/login/logout/profile, `POST /api/eval/token`, hashed bearer auth, and two-user isolation tests (+ Phase 2A.1 Neon PG verification)
- [ ] `02-02`: Streamable HTTP `/mcp` vertical slice (`search_restaurants`) + C+T2 pricing/ETA + Vercel readiness + CodeRabbit `5/5` *(local gate done, `168/168`)*; **pending:** public Vercel HTTPS smoke test

### Phase 3: Safe Commerce, Cart, Confirmation & Guardrails
**Goal**: Complete the remaining 7 MCP tools across tracks `3A` (menu & cart), `3B` (preview, atomic single-use confirmation & ₹2,000/₹2,001 gate), `3C` (timestamp-based order lifecycle & terminal cancellation), and `3D` (full 8-tool MCP E2E, two-session PG concurrency & CodeRabbit gate).
**Depends on**: Phase 2 (`7712254` merged on `main`)
**Requirements**: [COMM-02, COMM-03, COMM-04, COMM-05, COMM-06, MCP-02, MCP-03, MCP-04, GRD-01, GRD-02, GRD-03, GRD-04, GRD-05]
**Success Criteria**:
  1. Closed restaurants and diet/allergen/budget violations are blocked on both `add_to_cart` and checkout recheck.
  2. Every cart-item mutation (add, update quantity, remove, replace) atomically increments `Cart.version` inside the same transaction, invalidating prior confirmations; `place_order` atomically rejects missing, invalid, expired, reused, wrong-user, or stale-cart confirmation IDs (verified with concurrent independent PostgreSQL sessions).
  3. Orders at ₹2,000.00 succeed with normal confirmation; orders at ₹2,000.01 / ₹2,001.00 require explicit extra approval.
  4. Order lifecycle progresses monotonically `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` via DB timestamps, and `CANCELLED` is strictly terminal.
  5. All 8 required MCP tools are discoverable at exact `/mcp` with typed input & output schemas.
**Plans**: 4 plans (`03-01`..`03-04`)

Plans:
- [x] `03-01` (3A): Menu & cart management (`get_menu`, `add_to_cart`, `view_cart`) + multi-item ETA
- [x] `03-02` (3B + 3B.3): Order preview & atomic confirmation checkout (`preview_order`, `place_order`) + `0002_checkout_context` + PG 18 race test
- [x] `03-03` (3C): Serverless timestamp-based lifecycle & cancellation (`track_order`, `cancel_order`)
- [x] `03-04` (3D): Integrated 8-tool MCP E2E, guardrail verification, dev Neon migration & CodeRabbit gate

### Phase 4: Order Lifecycle & All 8 MCP Tools
**Goal**: Complete order status progression simulator (`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`), cancellation policy with terminal `CANCELLED` state, and expose all 8 MCP tools with complete typed input & output schemas.
**Depends on**: Phase 3
**Requirements**: [COMM-06, MCP-02]
**Success Criteria**:
  1. All 8 required tool names are registered at `/mcp` with typed JSON input and output schemas.
  2. Status transitions follow the exact linear lifecycle and `CANCELLED` orders can never advance again.
  3. Direct MCP calls cover `track_order` and `cancel_order` with proper auth scoping.

### Phase 5: Genie Agent, SSE Streaming & React UI
**Goal**: Implement provider-independent tool-calling Genie client talking exclusively to `/mcp`, plus React + TS + Vite + Tailwind web app with SSE streaming chat, visible tool-activity panel, live cart panel, and explicit approval UI.
**Depends on**: Phase 4
**Requirements**: [AGNT-01, AGNT-02, AGNT-03, AGNT-04, AGNT-05]
**Success Criteria**:
  1. Genie executes zero direct DB commerce writes; every action appears as a traced `/mcp` tool call.
  2. Multi-turn scenarios pass: "make it two" (with/without prior item), replacing paneer with a less spicy option, focused clarification, preview-then-approve, and extra prompt above ₹2,000.
  3. UI streams responses, tool-call traces, and live cart updates via SSE without full-page reloads.

Plans (`05-01`..`05-05`, see [docs/AGENT_ARCHITECTURE.md](../docs/AGENT_ARCHITECTURE.md), [docs/CHAT_PROTOCOL.md](../docs/CHAT_PROTOCOL.md), [docs/AGENT_EVALUATION_PLAN.md](../docs/AGENT_EVALUATION_PLAN.md)):

- [x] `05-01` (5A + 5A.5): Provider-independent `LLMProvider` (`mock`/`gemini`), authenticated `/mcp` client (loopback + `ASGITransport`), 8-tool schema converter, 14 `AgentEvent` models, prompt framing & **3 live Gemini free-tier calls succeeded** ([GEMINI_LIVE_VERIFICATION.md](../docs/GEMINI_LIVE_VERIFICATION.md))
- [x] `05-02` (5B): `0003_agent_conversations`, 9-state machine, encrypted vault, shared DB quota, NL constraints, `ApprovalGate`, `GenieOrchestrator` (`312/312` tests, `12/20` live Gemini calls, CodeRabbit `18` fixed / `1` refuted)
- [x] `05-03` (5C): `POST /api/chat/stream` & `GET /api/chat/sessions*` (14 canonical UTF-8 SSE events, single-task MCP cleanup, loopback Uvicorn verified, `8/12` live Gemini calls, `FRONTEND_API_CONTRACT.md`)
- [x] `05-06` (5B.6 + 5C.5): Guardrail remediation (`45/25 → 70/70` independent), durable `0004_chat_request_idempotency`, pre-tool stream safety, CodeRabbit `76` files (`13` fixed / `3` refuted, `CR_EXIT=0`), path hygiene, **`437/437` full repo suite**, local commit checkpoint ([AGENT_GUARDRAIL_REMEDIATION.md](../docs/AGENT_GUARDRAIL_REMEDIATION.md))
- [x] `05-04A` (5D.1): Frontend foundation, design system, original brand SVGs, auth/onboarding/profile & responsive 3-region shell (uncommitted; `16/16` Vitest + RTL, `12/12` Playwright screenshots, CodeRabbit `6/6` fixed; [FRONTEND_ARCHITECTURE.md](../docs/FRONTEND_ARCHITECTURE.md), [DESIGN_SYSTEM.md](../docs/DESIGN_SYSTEM.md))
- [x] `05-04B` (5D.2): Real SSE streaming chat, `SseStreamParser`, `ToolCallResultEvent.structured_data`, `ToolActivityDisclosure`, `FoodRecommendations`, 9 original category SVGs (`ASSET_SOURCES.md`), conversation history & live cart sync, recovery & copy/visual polish (uncommitted; `433/433` isolated backend, `14/14` Playwright screenshots, CodeRabbit `67` files `13` fixed / `1` refuted)
- [x] `05-04C` (5D.2.1): Product quality, UX & technical remediation — concise summaries, `ToolCallErrorEvent.details`, `structured_payload` history restoration (zero migrations), `ErrorPresentationCard` (17 classes), flattened cards, single spinner, toast/jump-to-latest/scroll/logout fixes, `0` npm audit vulns, `451.10 kB` entry JS, `10/10` refined Playwright screenshots (`7` viewports), CodeRabbit `75` files (`6/6` fixed) ([PHASE_5D21_REMEDIATION.md](../docs/PHASE_5D21_REMEDIATION.md))
- [x] `05-04D` (5D.3): Interactive cart editing, 5-state budget meter, authoritative checkout preview, standard & `> ₹2,000` two-stage deterministic approval UI, expiry/stale/uncertain-outcome recovery (`448/448` isolated backend, `14/14` Playwright screenshots, CodeRabbit `84` files `11` fixed / `1` mitigated / `1` noted; [05-04D-CART-CHECKOUT-APPROVAL-PLAN.md](../.planning/phases/05-genie-agent-sse-ui/05-04D-CART-CHECKOUT-APPROVAL-PLAN.md))
- [x] `05-04E` (5D.4): Dedicated order history, live timestamp tracking timeline & cancellation workspace (`OrdersPage`, `OrderDetailPage`, `CancelOrderDialog`, `useOrderPolling`, checkout/chat **Track order** links, `21/21` Playwright screenshots across `7` viewports, `5/5` Vitest, `2/2` backend integration)
- [x] `05-05` (5E.1 + 5E.1-R + 5E.1-R3): Final local quality gate, Codex handover completion (`B-02`, `B-03`, `B-04`, `H-02`, `H-06`, `H-07`, `M-02`, `M-03`, `M-07`, `L-02`, `L-04`, [PHASE_5E1_R3_REMEDIATION.md](../docs/PHASE_5E1_R3_REMEDIATION.md)), CodeRabbit #4 (`9` fixed + `1` verified), `596/596` backend, `2× 61/61` default parallel frontend, `CO_PW=0` cross-origin E2E *(uncommitted; controlled preview **ready**; **HOLD** prod promotion pending preview smoke, live Gemini re-check & Phase 6 live evals)*

### Phase 6: Live Evals, Real MCP Verification, Docs & Submission
**Goal**: Execute ≥25 (target 40) supplied intents against live deployment, capture external MCP client transcript, test incognito UI, document genuine failure/fix/regression, finalize all docs, and prepare submission package.
**Depends on**: Phase 5
**Requirements**: [EVAL-01, EVAL-02, EVAL-03, MCP-05, ENG-02, ENG-03, ENG-04, ENG-05]
**Success Criteria**:
  1. `README.md` reports exact 5 eval metrics with denominators, model/pricing assumptions, pass/fail split, and known/unknown costs.
  2. Real remote MCP client transcript (MCP Inspector / Claude Desktop / Cursor) captured against public `/mcp`.
  3. Incognito UI check, no-secrets audit, `ARCHITECTURE.md`, `docs/AI_USAGE_LOG.md`, and 3-line ≤600-char summary ready for owner submission before 26 Dec 2026 11:59 PM IST.

### Phase 7: Bonus Features (Deferred)
**Goal**: Add demonstrable bonus value only after Phases 1–6 are live-verified.
**Depends on**: Phase 6 (core complete)
**Requirements**: [BON-01, BON-02, BON-03, BON-04, BON-05]
**Success Criteria**:
  1. Any claimed bonus (priority: Hinglish ordering flow) works live and is recorded with evidence in `docs/SCORECARD.md`.

## Progress

| Phase | Plans Complete | Status | Completed |
|-------|----------------|--------|-----------|
| 0. Initialization & Planning | 1/1 | Complete | 2026-12-24 |
| 0.5. Repository Preparation | 1/1 | Complete | 2026-12-24 |
| 1. Foundation, Schema & Seed Pipeline | 2/2 (01-01 + Codex DB/seed done) | Complete | 2026-12-24 |
| 1.5. Integration Review Fixes & Branch Push | 1/1 | Complete | 2026-12-24 |
| 2. Auth, Remote `/mcp` Vertical Slice & Early Smoke Test | 2/2 local merged (`7712254`); Vercel deploy checklist handed off | Complete (local) / Deploy pending | 2026-12-24 |
| 3. Safe Commerce, Cart, Confirmation & Guardrails | 4/4 | Complete locally (`feature/commerce-orders`) | 2026-12-24 |
| 4. Order Lifecycle & All 8 MCP Tools | Delivered in Phase 3 | Complete locally (`feature/commerce-orders`) | 2026-12-24 |
| 5. Genie Agent, SSE Streaming & React UI | 9/10 (`05-01`..`05-03`, `05-06` committed at `36d05b1`; `05-04A`..`05-04E` verified locally uncommitted; `05-05`, live re-check, Neon `0003`+`0004` & Vercel deploy pending) | In progress (`feature/genie-agent`) | - |
| 6. Live Evals, Real MCP Verification, Docs & Submission | 0/TBD | Not started | - |
| 7. Bonus Features (Deferred) | 0/TBD | Deferred | - |
