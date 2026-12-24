# Roadmap: Twiggy Genie

**Detailed Plan:** See [docs/ROADMAP.md](../docs/ROADMAP.md) for deadline pacing, exit gates, risk mitigations, and early smoke test architecture.

## Overview

Build Twiggy Genie from a contract-first foundation into a deployed, MCP-verified, guardrailed AI food-ordering application before the target deadline of **26 Dec 2026 11:59 PM IST** (public rules; dashboard shows 27 Dec 2026 11:59 PM IST — target the earlier date until clarified). Core mandatory work completes in Phases 1–6; bonus features remain deferred in Phase 7 until all core scorecard rows reach `Live verified`.

## Phases

- [x] **Phase 0: Initialization & Planning** - GSD setup, contract lock, architecture, docs, and risk register
- [x] **Phase 0.5: Repository Preparation (INSERTED)** - Local Git (`main`), `.gitignore`, `.env.example`, `README.md`, `ARCHITECTURE.md`, Codex audit integration, and CodeRabbit workflow check
- [x] **Phase 1: Foundation, Schema & Seed Pipeline** - Backend scaffold, DB schema (`0001_commerce`, 14 tables), idempotent dataset seed (120/3,000/7/3,133), and shared DB contract
- [x] **Phase 1.5: Integration Review Fixes & Branch Push (INSERTED)** - `/ready` schema/seed checks, `500` correlation ID, 6 city centroids, Ruff clean, CodeRabbit review, and pushed `feature/backend-foundation`
- [ ] **Phase 2: Auth, Remote `/mcp` Vertical Slice & Early Smoke Test** - Auth/eval token, minimal Streamable HTTP `/mcp` with bearer auth, and early public deployment smoke test
- [ ] **Phase 3: Safe Commerce, Cart, Confirmation & Guardrails** - Search/filter/ETA, cart management, `preview_order`/`place_order` atomic confirmation, diet/allergen/budget/₹2,000+/injection guardrails
- [ ] **Phase 4: Order Lifecycle & All 8 MCP Tools** - Tracking simulator, terminal cancellation, `track_order`/`cancel_order`, full 8-tool typed schema check
- [ ] **Phase 5: Genie Agent, SSE Streaming & React UI** - Provider-independent LLM calling `/mcp`, multi-turn handling, explicit approvals, streaming chat, tool trace panel, live cart UI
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
**Goal**: Complete catalog search/filtering, ETA computation, closed-shop checks, cart operations, atomic single-use confirmation binding, ₹2,000/₹2,001 extra approval, diet/allergen/budget enforcement, and untrusted-data injection defense.
**Depends on**: Phase 2
**Requirements**: [COMM-02, COMM-03, COMM-04, COMM-05, MCP-03, MCP-04, GRD-01, GRD-02, GRD-03, GRD-04, GRD-05]
**Success Criteria**:
  1. Closed restaurants and diet/allergen/budget violations are blocked on both `add_to_cart` and checkout recheck.
  2. Every cart-item mutation (add, update quantity, remove) atomically increments `Cart.version` inside the same transaction, invalidating prior confirmations; `place_order` atomically rejects missing, invalid, expired, reused, wrong-user, or stale-cart confirmation IDs.
  3. Orders at ₹2,000 succeed with normal confirmation; orders at ₹2,001 require explicit extra approval flag/step.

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
| 2. Auth, Remote `/mcp` Vertical Slice & Early Smoke Test | 1/2 (local gate `168/168` + CodeRabbit done; deploy pending) | In progress | - |
| 3. Safe Commerce, Cart, Confirmation & Guardrails | 0/TBD | Not started | - |
| 4. Order Lifecycle & All 8 MCP Tools | 0/TBD | Not started | - |
| 5. Genie Agent, SSE Streaming & React UI | 0/TBD | Not started | - |
| 6. Live Evals, Real MCP Verification, Docs & Submission | 0/TBD | Not started | - |
| 7. Bonus Features (Deferred) | 0/TBD | Deferred | - |
