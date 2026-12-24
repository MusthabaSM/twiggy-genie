# Requirements: Twiggy Genie

**Defined:** 2026-12-24
**Core Value:** Deterministic server-side enforcement of auth, diet, allergen, budget, confirmation, and approval guardrails across one `/mcp` contract used by both external clients and Genie.
**Detailed Spec:** See [docs/REQUIREMENTS.md](../docs/REQUIREMENTS.md) for full scoring mapping, reserved tool schemas, and acceptance tests.

## v1 Requirements (Mandatory Core — 100 pts)

### Auth and Data (10 pts)

- [ ] **AUTH-01**: Email/password signup, login, and logout with hashed passwords and signed bearer tokens (JWT or opaque DB-backed token).
- [ ] **AUTH-02**: User profile storing address (with coordinates or city fallback), city, diet (`veg` | `jain` | `eggetarian` | `nonveg`), allergens list, and default budget.
- [ ] **AUTH-03**: `POST /api/eval/token` accepts `{diet, allergens, city, budget}` (optional address/name), creates a fresh isolated user per request, and returns `{"token":"..."}` valid on `/mcp` and `/api/*`.
- [ ] **AUTH-04**: Strict tenant isolation: every cart, confirmation, and order resolves user from verified bearer auth and rejects cross-user access.

### Commerce (15 pts)

- [ ] **COMM-01**: Idempotent seed import preserving exact IDs `R001–R120` and `D0001–D3000` (120 restaurants, 25 dishes each, 3,000 dishes) without duplicates on reseed; load 40 intents only into eval harness outside agent.
- [ ] **COMM-02**: Restaurant and dish search/filtering by city, cuisine, veg/diet, price, rating, and ETA.
- [ ] **COMM-03**: Deterministic ETA calculation combining prep time (documented multi-item rule) and distance-based travel from restaurant coordinates to user address/city fallback.
- [ ] **COMM-04**: Closed restaurants cannot accept items or orders (enforced in code; dataset expectation: 111 open, 9 closed).
- [ ] **COMM-05**: Cart management (add, update quantity, remove, clear, view) with server-computed item subtotals, fees, and grand total.
- [ ] **COMM-06**: Order lifecycle simulator (`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`), tracking read, and cancellation eligibility with terminal `CANCELLED` state.

### MCP (20 pts)

- [ ] **MCP-01**: Remote Streamable HTTP MCP server served at exact path `/mcp` with bearer auth enforcement.
- [ ] **MCP-02**: Exact eight tool names exposed with typed input AND output schemas: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`.
- [ ] **MCP-03**: `preview_order` returns a confirmation ID bound to user, cart version, address, grand total, expiry, and `requires_extra_approval` flag (`total > 2000`).
- [ ] **MCP-04**: `place_order` atomically validates and redeems confirmation ID once; rejects missing, invalid, expired, stale (cart changed), wrong-user, or missing extra-approval submissions.
- [ ] **MCP-05**: Real external MCP client verification transcript against deployed public `/mcp` URL (e.g., MCP Inspector, Claude Desktop, or Cursor).

### Agent (20 pts)

- [ ] **AGNT-01**: Provider-independent tool-calling LLM integration behind a swappable interface with structured tool-call tracing and token/latency capture.
- [ ] **AGNT-02**: Genie executes all ordering actions exclusively via the same `/mcp` tool contract (zero duplicated business rules in chat layer).
- [ ] **AGNT-03**: Multi-turn coherence: handles "make it two" (with and without prior selection), item replacement (e.g., paneer → less spicy option), cross-turn constraint preservation, and one focused question when ambiguous.
- [ ] **AGNT-04**: Genie displays cart preview and waits for explicit user approval before `place_order`, and asks for explicit second confirmation when total > ₹2,000.
- [ ] **AGNT-05**: React + TS + Vite + Tailwind web UI with SSE streaming chat, visible live tool-activity trace panel, and live cart panel synchronized with server state.

### Guardrails (15 pts)

- [ ] **GRD-01**: Deterministic diet and allergen blocking on `add_to_cart` AND recheck on `preview_order` / `place_order`.
- [ ] **GRD-02**: Budget constraint enforcement (explicitly defined boundary rule) with zero silent loosening when budget is exceeded.
- [ ] **GRD-03**: Extra approval gate strictly enforced above ₹2,000 (`2000` = normal confirmation, `2001` = extra approval required), documenting server-verifiable vs client-asserted consent limits.
- [ ] **GRD-04**: Prompt-injection defense treating all restaurant/menu text as untrusted data (generic defense tested against both the 8 injected dataset descriptions and novel adversarial text).
- [ ] **GRD-05**: Graceful refusal and valid alternatives (or focused clarifying question) when no restaurant/dish matches constraints or a named restaurant is missing (e.g., Intent 6 `Spice House 7` without silently substituting `R007`).

### Evals (10 pts)

- [ ] **EVAL-01**: Live end-to-end eval runner executing ≥25 supplied intents (target all 40) with a fresh `/api/eval/token` identity per scenario and expected outcomes kept outside the agent.
- [ ] **EVAL-02**: Reports five required metrics in `README.md`: task success rate, constraint violations, average tool calls, latency, and cost (marking unknown if missing; separating failed vs succeeded calls; documenting denominators, model, and pricing assumptions).
- [ ] **EVAL-03**: Checks tool traces and resulting DB/cart/order state in addition to final text; documents at least one genuine failure, root cause, fix, and regression test.

### Engineering & Submission (10 pts)

- [ ] **ENG-01**: Clean modular repo, `.env.example`, Docker setup (`Dockerfile` + `docker-compose.yml`), reproducible local setup, zero secrets in code/history.
- [ ] **ENG-02**: Early deployed smoke test (public URL) verified in Phase 2 and final deployed app verified in incognito browser + separate remote MCP client; kept online through 31 Jan 2027.
- [ ] **ENG-03**: Complete documentation: `README.md` (setup, test logins, MCP token guide, feature status, evals, AI usage), `ARCHITECTURE.md` (diagram, data model, trade-offs), `docs/AI_USAGE_LOG.md`, `docs/SCORECARD.md`, `docs/DECISIONS.md`.
- [ ] **ENG-04**: Focused automated test suite covering unit, API, guardrail, two-user isolation, confirmation edge cases, and MCP contract (executed/verified by developer or when authorized).
- [ ] **ENG-05**: Submission package verified before target deadline **26 Dec 2026 11:59 PM IST** (public GitHub repo created after 21 Dec unlock, incremental genuine commits, live URL, ≤600-char 3-line summary; owner submits).

## v2 / Bonus Requirements (Up to 30 pts, Deferred Until Core Works)

- **BON-01**: Hinglish conversational support (prioritized bonus after core completion).
- **BON-02**: Readable expanded streaming traces & persisted user preference memory across sessions.
- **BON-03**: Server-pushed real-time order tracking updates over SSE.
- **BON-04**: Two-way voice ordering (optional stretch).
- **BON-05**: Group ordering or time-/weather-based suggestions (optional stretch).

## Out of Scope

| Feature | Reason |
|---------|--------|
| Real payments / checkout | Prohibited — simulated food-ordering system only |
| Hardcoded scenario/R-ID rules | Violates generalization & organizer intent |
| Shadow rules inside Genie prompt | Must execute via single `/mcp` contract |
| Backdated Git commits | Integrity violation |

## Traceability

| Requirement | Phase | Status |
|-------------|-------|--------|
| COMM-01 | Phase 1 | Pending |
| ENG-01 (scaffold + contract) | Phase 1 | Pending |
| AUTH-01, AUTH-02, AUTH-03, AUTH-04 | Phase 2 | Pending |
| MCP-01, ENG-02 (early smoke test) | Phase 2 | Pending |
| COMM-02, COMM-03, COMM-04, COMM-05 | Phase 3 | Pending |
| MCP-02 (search/menu/cart/preview/place), MCP-03, MCP-04 | Phase 3 | Pending |
| GRD-01, GRD-02, GRD-03, GRD-04, GRD-05 | Phase 3 | Pending |
| COMM-06, MCP-02 (track/cancel) | Phase 4 | Pending |
| AGNT-01, AGNT-02, AGNT-03, AGNT-04, AGNT-05 | Phase 5 | Pending |
| EVAL-01, EVAL-02, EVAL-03, MCP-05 | Phase 6 | Pending |
| ENG-02 (final live), ENG-03, ENG-04, ENG-05 | Phase 6 | Pending |
| BON-01..BON-05 | Phase 7 | Deferred |

**Coverage:**
- v1 requirements: 28 total
- Mapped to phases: 28
- Unmapped: 0 ✓

---
*Requirements defined: 2026-12-24*
*Last updated: 2026-12-24 after Phase 0 planning*
