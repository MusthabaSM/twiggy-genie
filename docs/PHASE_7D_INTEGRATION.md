# Phase 7D — Local Integration Readiness Report

## Branch & Worktree

- **Production baseline:** `main` @ `a026d470b99a4520ad9f0f1e72e0d8b89768d206` (Phase 6B remediation)
- **Bonus source branch:** `feature/group-ordering` @ `1f0ae75e0da2b1eb189ec83761050c6d6f0e08ab`
  - Phase 7A (`56a0b9c`): voice controls, Hinglish/Tanglish discovery, IST meal-period suggestions
  - Phase 7B (`c6caf71`): authenticated shared group ordering + `0005_group_ordering` migration
  - Phase 7C (`1f0ae75`): bonus voice & multilingual discovery hardening
- **Isolated integration worktree:** `C:\Users\lenovo\twiggy-genie-integration`
- **Integration branch:** `integrate/phase7-bonus` (local only — **not** pushed, merged to `main`, or deployed)
- **Merge commit:** `4c9ef668be6b45abbe634e05d6ca7d1726d5c1cc` (zero textual conflicts)

## Merge Review (All Shared Files Preserved)

Only two files overlapped between Phase 6B (`a026d47`) and Phase 7 (`1f0ae75`), and both auto-merged cleanly:

1. `frontend/src/components/layout/AppShell.tsx`
   - Preserved Phase 6B `chatStreaming` state + `reviewDisabled: chatBlockedForRecovery || chatStreaming || Boolean(uncertainOutcome)` + `onStreamingChange: setChatStreaming`.
   - Preserved Phase 7 `Group orders` (`/groups`) navigation link and `Users` icon.
2. `frontend/src/features/chat/ChatWorkspace.tsx`
   - Preserved Phase 6B destructured `onRecoveryBlockChange` / `onStreamingChange` effects.
   - Preserved Phase 7 `VoiceInput`, `speechLocales`, `useReadAloud`, `WelcomeWorkspace` `token` prop, and speaker read-aloud toggle on completed assistant replies.
3. Non-overlapping Phase 6B backend fixes (`backend/app/agent/constraints.py`, `orchestrator.py`, `prompts.py`, `tests/test_phase6b_remediation.py`) remain intact.
4. Non-overlapping Phase 7 routers (`bonus_discovery_router` at `POST /api/discovery`, `group_order_router` at `/api/groups/*`), models (`shared_orders`, `shared_order_members`, `shared_order_lines`), and `0005_group_ordering` migration remain intact.

## Backward-Compatible Database Rollout (`0004` and `0005`)

Previous `feature/group-ordering` readiness (`db/session.py`) accepted **only** `0005_group_ordering` and required all three group tables unconditionally, which would break zero-downtime deployment against a live `0004_chat_request_idempotency` database.

A separate compatibility commit updates `backend/app/db/session.py`:

- `COMPATIBLE_ALEMBIC_REVISIONS = {"0004_chat_request_idempotency", "0005_group_ordering"}`
- Base readiness requires all 4 catalogue tables (exact counts `120 / 3,000 / 7 / 3,133`), 9 commerce tables, and 5 chat tables.
- `alembic_version` must contain **exactly one** row belonging to `COMPATIBLE_ALEMBIC_REVISIONS` (rejecting empty, `0002`, `0003`, unknown, and split `{0004, 0005}` states).
- When `alembic_version` is `0005_group_ordering`, all three group tables (`shared_orders`, `shared_order_members`, `shared_order_lines`) are additionally required (`DATABASE_SCHEMA_MISSING` if absent).
- When `alembic_version` is `0004_chat_request_idempotency`, `/ready` returns `200` before `0005` is applied.

### Recommended Safe Future Rollout & Rollback Sequence (Not Executed)

1. Promote and verify Phase 6B results on `main` (never deploy during active `task-6178`).
2. Deploy the `integrate/phase7-bonus` build **before** running `0005` — `/ready` stays `200` on `0004`, while `/api/groups/*` fail closed with HTTP `503 GROUP_ORDERING_UNAVAILABLE` (via `require_group_ordering_schema`) until `0005` is applied.
3. Verify zero-compute backup branches exist (`backup-qa-0004-20261227` / `br-super-rice-biybtqsv` for `qa-preview`; create fresh backups for `development` and `production` prior to rollout), then run `alembic upgrade 0005_group_ordering` on `qa-preview` (done in Phase 7E) → `development` → `production` with explicit project/branch IDs.
4. Verify `/ready` returns `200` and smoke-test `/api/discovery` (voice/Hinglish/Tanglish/meal period) and `/api/groups` (create/join/import/checkout).
5. **Rollback:** Because this release accepts both valid `0004` and `0005` schemas, application rollback to an earlier `integrate/phase7-bonus` build works in place on `0005`. Rolling back to legacy `a026d47` (which only accepts `0004`) requires restoring from the pre-`0005` backup branch or deploying a `0005`-aware build.

## Local Verification Results (Zero Live LLM Calls, Zero Shared DB Writes)

| Check | Scope | Result |
|---|---|---|
| `ruff check` + `ruff format --check` | `backend/app/db/session.py`, `tests/test_health.py`, `tests/test_group_order.py` | **Pass** (0 errors, formatted) |
| Targeted backend `pytest` (SQLite) | `test_health`, `test_bonus_discovery`, `test_group_order`, `test_phase6b_remediation`, `test_agent_migrations_and_vault`, `test_phase1_integration` | Pre-assertion-update: `71 passed, 1 failed (legacy test_group_order:324 asserting 0004 fails), 9 skipped` |
| Targeted backend `pytest` (SQLite + **disposable PG 18**) | `tests/test_group_order.py`, `tests/test_health.py` (post `test_group_order.py:324` update) | **`31 passed, 0 failed, 0 skipped, 1 warning in 21.13s`** (incl. PG 18 `0004 -> 0005` cart preservation + dual-revision `/ready`) |
| Frontend `npm run typecheck` | `tsc --noEmit` | **Pass** (0 errors) |
| Frontend `npm run lint` | `eslint .` | **Pass** (0 errors) |
| Frontend single-worker Vitest (`--maxWorkers=1`) | `authAndShell`, `phase5d3Checkout`, `groupOrdering`, `bonusExperience`, `phase6bRemediation` | **`5/5` files, `27/27` tests passed** (`22.17s`) |
| Frontend `npm run build` | `tsc -b && vite build` | **Pass** (`5.57s`, `index-u9WU2iTV.js` `498.39 kB` / `155.90 kB` gzip; lazy `GroupWorkspace` `10.98 kB`, `JoinGroupPage` `2.33 kB`) |

## Known Limitations & Boundaries

- Voice ordering (`SpeechRecognition` / `speechSynthesis`) requires browser microphone/voice support and HTTPS/localhost; simulated in Vitest, not hardware-tested here.
- Hinglish/Tanglish deterministic parsing covers Roman-script discovery phrases inside `POST /api/discovery`; free-form multilingual chat remains governed by the existing LLM agent & deterministic guardrails.
- Shared group ordering uses REST (`/api/groups/*`); existing 8 MCP tools and Phase 6B evaluation scripts remain unchanged.
- `node_modules` junction created temporarily for verification inside `C:\Users\lenovo\twiggy-genie-integration\frontend` was removed automatically after tests.
- No push, merge into `main`, production deploy, Neon write, or live Gemini call occurred in Phase 7D.
