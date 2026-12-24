---
gsd_state_version: '1.0'
status: planning
progress:
  total_phases: 10
  completed_phases: 4
  total_plans: 7
  completed_plans: 6
  percent: 40
---

# Project State

## Project Reference

See: `.planning/PROJECT.md` (updated 2026-12-24)

**Core value:** Deterministic server-side enforcement of auth, diet, allergen, budget, confirmation, and approval guardrails across one `/mcp` contract used by both external clients and Genie.
**Current focus:** Phase 2.6B local gate passed (`168/168`, CodeRabbit `5/5` fixed) and pushed on `feature/auth-mcp` — awaiting owner review/merge to `main` & Vercel smoke deploy before Phase 3 (remaining 7 MCP tools + guardrails).

## Current Position

Phase: 2 of 7 (Auth, Remote `/mcp` Vertical Slice & Early Smoke Test — Local gate complete)
Plan: 1.5 of 2 (Phases 2A–2.6B local complete; public Vercel HTTPS smoke deploy pending)
Status: Verified (`168/168` single complete run, `46/46` Ruff, `0001_commerce` head, CodeRabbit `5/5` fixed); ready to merge & deploy
Last activity: 2026-12-24 — Completed Phase 2.6B (C+T2 policy sync, CodeRabbit review, full 168-test gate, branch push)

Progress: [████░░░░░░] 40%

## Performance Metrics

**Velocity:**
- Total plans completed: 2 (Phase 0 planning, Phase 0.5 repo prep)
- Average duration: N/A
- Total execution time: N/A

**By Phase:**

| Phase | Plans | Total | Avg/Plan |
|-------|-------|-------|----------|
| 0. Initialization & Planning | 1 | - | - |
| 0.5. Repository Preparation | 1 | - | - |
| 1. Backend Foundation (01-01) | 1 | - | - |
| 1. DB Schema & Seed (Codex) | 1 | - | - |
| 1.5. Integration Fixes & Review | 1 | - | - |
| 2A. Auth, Profile & Eval Token (02-01) | 1 | - | - |
| 2A.1 / 2B / 2C / 2.5A / 2.5B / 2.6A / 2.6B. PG Auth, MCP, Vercel Prep, C+T2, Gate | 1 | - | - |

## Accumulated Context

### Decisions

Full log in `docs/DECISIONS.md`.

- Modular monolith FastAPI service hosting REST `/api/*`, SSE, Streamable HTTP `/mcp`, and static SPA in production.
- PostgreSQL (Neon proposed), SQLAlchemy 2.x, Alembic, and `uv` accepted.
- Accept dataset `spice_level` `0–5` without modifying data; preserve original IDs (`R001–R120`, `D0001–D3000`).
- Interchangeable `LLMProvider` interface; Gemini initially.
- Local Git initialized on `main` (no commits/remote yet); `commit_docs: false`.
- CodeRabbit CLI `0.9.9` verified workflow: `coderabbit review --uncommitted --include-untracked --agent`.

### Pending Todos

None yet.

### Blockers/Concerns

- **Vercel deployment pending**: Vercel project not yet created/deployed; disable Deployment Protection on evaluator URL and confirm `PUBLIC_BASE_URL` / Neon **default production branch** target before any prod migration.
- **Remaining 7 MCP tools**: Only `search_restaurants` is implemented; `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order` remain for Phases 3–4.
- **Docker optional**: Vercel is the finalized primary host; Docker CLI remains optional for local portability.
- **Phase 3 mandatory invariant (preserved from CodeRabbit review)**: Every cart-item mutation (add, update quantity, remove) **must** atomically increment `Cart.version` inside the same transaction so prior `order_confirmations` become stale and fail `place_order`.
- **Upstream warning**: Starlette `TestClient` emits `StarletteDeprecationWarning` recommending `httpx2` (documented, not suppressed).
- **Deadline & 5-day commit ambiguity**: Public rules say 26 Dec 2026 11:59 PM IST; dashboard says 27 Dec 2026 11:59 PM IST and asks for commits across 5 days. Target 26 Dec and clarify with organizer (never backdate commits).

## Deferred Items

| Category | Item | Status | Deferred At | Milestone |
|----------|------|--------|-------------|-----------|
| Bonus | Hinglish, preference memory, pushed tracking, voice, time/weather suggestions | Deferred | Phase 0 | v1.0 |

## Session Continuity

Last session: 2026-12-24 15:49 IST
Stopped at: Phase 2.6B complete on `feature/auth-mcp` (not merged to `main`, not deployed yet)
Resume file: None
