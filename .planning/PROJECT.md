# Twiggy Genie

## What This Is

Twiggy Genie is a simulated AI-powered food-ordering system built for the India AI Open Round 2 AI Engineer Build competition. It exposes a remote Streamable HTTP MCP server (`/mcp`) with eight typed ordering tools and a bearer-authenticated eval token endpoint (`POST /api/eval/token`), alongside a React + TypeScript chat interface ("Genie") that calls those exact same tools via MCP with no duplicated business rules. This is strictly a simulated ordering system — it never places real orders or collects payments.

## Core Value

Every food-ordering constraint (auth isolation, diet, allergens, budget, confirmation binding, and extra approval above ₹2,000) is deterministically enforced in server-side code on every MCP write path, so both external MCP clients (15 hidden organizer tasks) and the multi-turn Genie chat agent operate safely through one contract.

## Requirements

### Validated

(None yet — Phase 0 planning only; ship and verify to validate)

### Active

See authoritative specification in `docs/REQUIREMENTS.md` and GSD-tracked list in `.planning/REQUIREMENTS.md`.

- [ ] **AUTH-01..04**: Signup, login, profile management, fresh eval token identities (`POST /api/eval/token`), and strict two-user cart/confirmation/order isolation.
- [ ] **COMM-01..06**: Idempotent dataset import (`R001–R120`, `D0001–D3000`, 40 intents), filtering (city, cuisine, veg, price, rating, ETA), closed-shop rejection, cart management, fee/ETA calculation, and terminal-safe order lifecycle (`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` / `CANCELLED`).
- [ ] **MCP-01..05**: Remote Streamable HTTP at `/mcp`, bearer auth compatibility with `/api/eval/token`, exact 8 tools with typed input and output schemas, single-use confirmation IDs bound to cart state, and real remote client verification.
- [ ] **AGNT-01..05**: Provider-independent tool-calling Genie calling the same tools via MCP (no shadow business logic), multi-turn edit/clarification handling, mandatory preview + explicit approval (re-ask above ₹2,000), SSE streaming with visible tool activity, and live cart panel.
- [ ] **GRD-01..05**: Deterministic diet/allergen/budget checks on add and checkout, zero silent constraint loosening, prompt-injection defense treating restaurant/menu content as untrusted data, graceful no-match alternatives, and ₹2,000 / ₹2,001 approval boundary enforcement.
- [ ] **EVAL-01..03**: Reproducible live end-to-end eval harness (≥25 intents, target 40) with fresh profile per scenario, five required metrics (task success, constraint violations, avg tool calls, latency, cost) separated by pass/fail, and genuine failure/fix/regression record.
- [ ] **ENG-01..05**: Clean single-service-first Docker setup, `.env.example`, zero secrets in Git, early deployed smoke test kept online through 31 Jan 2027, complete `README.md` / `ARCHITECTURE.md` / `docs/AI_USAGE_LOG.md`, and submission readiness before 26 Dec 2026 11:59 PM IST.

### Out of Scope

- Real restaurant orders, payment gateways, card handling, or real PII — explicitly prohibited simulation-only system.
- Hardcoding dataset scenario IDs, restaurant mismatches (e.g., Intent 6 `Spice House 7` → `R007`), or prompt-injection substrings into product logic — breaks generalization and violates competition integrity.
- Duplicating commerce or guardrail rules inside the LLM prompt/chat layer — Genie must execute through the same `/mcp` tool path.
- Backdating commits or fabricating evaluation/test scores — prohibited.
- Modifying `data/`, `scripts/`, or `tests/` owned by Codex without coordination.

## Context

- **Source brief**: `TWIGGY_BRIEF.md` (stable, read-only reference; organizer's full brief and dashboard govern if they differ).
- **Current workspace state (2026-12-24, Phase 0.5 finalized)**: Local Git initialized on `main` (target remote: `https://github.com/MusthabaSM/twiggy-genie.git`). Codex dataset extraction and audit are complete (`data/twiggy_genie_v1/`, `scripts/validate_dataset.py`, `tests/test_dataset_integrity.py`, `docs/DATASET_AUDIT.md`). `.gitattributes` preserves dataset bytes (`data/** -text`).
- **Parallel agent boundary**: Codex owns dataset extraction and validation (`data/`, `scripts/`, `tests/`); primary agent owns app, MCP, UI, and project docs.
- **Toolchain observed (2026-12-24)**: Node `v24.16.0`, npm, `uv 0.11.25`, Git `2.55.0.windows.3`, CodeRabbit CLI `0.9.9` (authenticated, Free plan, no `.coderabbit.yaml` yet). Docker is NOT currently installed/on PATH; `python` points to the WindowsApps stub (`uv` should manage Python).
- **Timeline**: Current date is 24 Dec 2026. Public rules cite 26 Dec 2026 11:59 PM IST; dashboard cites 27 Dec 2026 11:59 PM IST. Target **26 Dec 2026 11:59 PM IST** until clarified. Service must remain online through **31 Jan 2027**.

## Constraints

- **Contract**: Exact endpoint `POST /api/eval/token`, Streamable HTTP at `/mcp`, exact 8 tool names — organizer contract must not be altered.
- **Tech stack**: React + TypeScript + Vite + Tailwind CSS; Python FastAPI; PostgreSQL + SQLAlchemy; Official Python MCP SDK; provider-independent tool-calling LLM; Server-Sent Events (SSE); Docker.
- **Architecture**: Prefer one deployable backend service initially (serving REST API, `/mcp`, SSE, and optionally built SPA static assets) with clean logical module boundaries (`auth`, `commerce`, `mcp`, `agent`, `evals`).
- **Security**: Never expose secrets, tokens, addresses, or raw private logs; verify auth on every endpoint and tool call; atomic single-use confirmation redemption.
- **Git & Verification**: Do not commit/push/deploy without explicit permission. Never backdate commits. Note the dashboard's 5-day commit guidance conflicts with the remaining window (24–26/27 Dec); flag to organizer.

## Key Decisions

Full ADR log is maintained in `docs/DECISIONS.md`. Summary of anchor decisions (all `Proposed` pending owner sign-off unless marked):

| Decision | Rationale | Outcome |
|----------|-----------|---------|
| Modular monolith FastAPI service mounting `/mcp` and serving `/api/*` | Simplest early deployment, shared DB transactions, zero network hop for auth/confirmation atomicity | — Pending |
| PostgreSQL (Neon proposed) + SQLAlchemy 2.x + Alembic | Strong transactional guarantees (`FOR UPDATE`) for atomic confirmation redemption & user isolation | ✓ Accepted (Phase 0.5) |
| `uv` for Python environment management | Reproducible lockfile & avoids WindowsApps Python stub | ✓ Accepted (Phase 0.5) |
| Accept dataset spice levels `0–5` & preserve original IDs | Faithful to original v1 dataset (`430` dishes have `0`; `739` duplicate name pairs) | ✓ Accepted (Phase 0.5) |
| Official Python MCP SDK with Streamable HTTP at `/mcp` | Organizer requires remote Streamable HTTP MCP compatibility with real clients | — Pending |
| Interchangeable `LLMProvider` interface; Gemini initially | Avoid vendor lock-in; track token usage/cost cleanly or report `unknown` | ✓ Accepted (Phase 0.5) |
| Dual-layer guardrails: deterministic code checks + prompt untrusted-data framing | Hidden MCP tasks bypass Genie; direct tool calls must enforce all rules | — Pending |
| Early deployed smoke test in Phase 2 | Catches Streamable HTTP proxy buffering, CORS, HTTPS, and DB issues before deadline crunch | — Pending |

---
*Last updated: 2026-12-24 after Phase 0 initialization*
