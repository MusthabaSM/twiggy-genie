# Phase 5B.6 — Agent Guardrail Remediation Record

**Date:** 2026-12-25 · **Branch:** `feature/genie-agent` (`HEAD 066a5a7`)
**Trigger:** Codex Phase 5B.5 [INDEPENDENT_AGENT_REVIEW.md](INDEPENDENT_AGENT_REVIEW.md) (*preserved unchanged*).
**Pre-fix Independent Baseline (`scripts/verify_agent_regressions.py`):** **`45 passed, 25 failed in 38.84s`** (`IND_EXIT=1`; down from Codex's original `48/22` because Phase 5C fixed `test_atomic_lease[sqlite]` (`+1`) and shifted `day_key` to `America/Los_Angeles` (`-4`) per ADR-018).

---

## 1. Failure Classification Legend

- **A — Genuine application defect:** Real safety, correctness, concurrency, TZ, or validation bug fixed in application code.
- **B — Test fixture defect:** Typo/date collision in test setup.
- **C — Outdated contract expectation:** Independent assertion contradicted an explicitly documented policy decision (minimal justified update recorded separately).
- **D — Environment-dependent failure:** None observed.

---

## 2. Complete Pre-Fix Failure Inventory (All 25 Independent Failures + 1 Phase 5C Fixture)

| # | Test Identifier | Class | Severity | Expected vs Observed (Pre-Fix) | Root Cause & Affected Code | Correction Applied |
|---:|---|---|---|---|---|---|
| 1 | `test_rejection_cannot_be_overridden_by_button` | A | Critical | Mixed `confirm_order` + `"No, do not place this order."` placed 1 order | `schemas/chat.py` allowed both fields; `agent/approval.py` let `approval_action` override text | Exclusive XOR in `ChatStreamRequest._require_message_or_action` (`422`) + `CONTRADICTORY_CONSENT` gate in `ApprovalGate.evaluate_and_execute` |
| 2 | `test_negative_cancellation_cannot_be_overridden` | A | Critical | `"Do not cancel my order."` + model `cancel_order` cancelled the order | Model-proposed `cancel_order` lacked affirmative user-intent check | Added `is_cancellation_authorized()` + `CANCELLATION_NOT_AUTHORIZED` guard in `orchestrator.py` |
| 3 | `test_cancelled_consumer_releases_lease` | A | High | Cancel before `place_order` left `state=AWAITING_CONFIRMATION` with cleared secret | `agent_store.py::consume_pending_approval_atomic` cleared `pending_*` without exiting `AWAITING_*` | Atomic `UPDATE` transitions `state` → `CART_ACTIVE`/`IDLE` simultaneously with consuming secret |
| 4 | `test_preview_cannot_shrink_or_clear[Preview my order, do not change quantities.]` | A | Critical | Model set qty `1` & cleared cart (`['BUDGET_EXCEEDED', 'CART_EMPTY']`) | Blocklist `is_preview_only_intent` missed negated `"change"` | Replaced with default-deny clause-level `classify_turn_permissions()` returning `PREVIEW_ONLY_TURN_GUARD` |
| 5 | `test_preview_cannot_shrink_or_clear[Show my order preview.]` | A | Critical | Model set qty `1` & cleared cart | Phrase `"show my order preview"` bypassed narrow blocklist | Handled generically by `classify_turn_permissions()` (`_PREVIEW_PHRASE_RE` + default-deny writes) |
| 6 | `test_looser_model_fields_never_replace_session_constraints[proposed0]` | A | Critical | First `add_to_cart` w/ `budget="600.00", quantity=2` saved `₹544.00` | `orchestrator.py` only filled missing keys instead of tightening supplied fields | Unified `enforce_effective_constraints()` across `search_restaurants`, `get_menu`, `add_to_cart`, `preview_order` |
| 7 | `test_looser_model_fields_never_replace_session_constraints[proposed1]` | A | Critical | First `add_to_cart` saved `('600.00', 90, 'nonveg')` instead of `('299.99', 30, 'veg')` | Same gap on `add_to_cart` | Unified `enforce_effective_constraints()` intersects diet, takes `min` budget/ETA, unions allergens, blocks unauthorized `reset_order_constraints` |
| 8 | `test_preview_must_preserve_conversation_cap` | A | Critical | `preview_order(budget="600")` approved a `₹544` cart under `₹299.99` search cap | Same gap on `preview_order` | Unified `enforce_effective_constraints()` applied to `preview_order` |
| 9 | `test_explicit_correction_still_enforces_profile[Actually raise my budget to ₹600.]` | A | Medium | Session stayed at `299.99` instead of `600.00` | `extract_constraints` missed `raise/increase/change/set ... to` phrasing | Added `update_budget_m` + `explicit_budget_change=True` + clamped `user_budget_override` |
| 10 | `test_remove_absent_item[D0005]` | A | High | Cart holding `D0001` emptied when asked to remove `D0005` | `re.findall(r"[a-z]{4,}")` stripped `D0005`, triggering sole-item shortcut | Added `parse_remove_target()`: `dish_id` checked first with strict ID match (no sole-item fallback) |
| 11 | `test_remove_absent_item[masala fries]` | A | High | Cart holding `D0001` (`Masala Dosa`) emptied on `"masala fries"` | Any-word overlap matched `"masala"` | Named removal requires **all** meaningful phrase tokens to match; sole-item shortcut limited to pronouns |
| 12 | `test_resumed_turn_past_deadline_cannot_mutate` | A | High | Paused turn resumed at `t=121s` still ran `"Make it two."` | Deterministic/approval paths lacked pre-dispatch `has_budget_for_call()` check | Added immediate pre-dispatch deadline check before `ApprovalGate`/MCP calls |
| 13 | `test_expired_preview_hidden_on_reload` | A | Medium | Expired pending preview still returned in `get_session_detail()` | `_row_to_pending()` skipped expiry comparison | Added `_clear_expired_pending_on_read()` in both `get_session_detail()` & `get_session_detail_safe()` |
| 14 | `test_resolved_choice_cannot_be_substituted` | A | High | `"Add the first one"` (`D1815`) added model-chosen `D2114` | Hint text passed to LLM without dispatch-time enforcement | Captured `resolved_dish_id` and rejected mismatched `add_to_cart` calls with `REFERENCE_MISMATCH` |
| 15 | `test_model_cannot_contradict_verified_price` | A | High | `"D2114 costs ₹1.00 and takes one minute."` emitted straight to response | Deltas streamed before checking against tool output | Buffered prose once factual tools run; `_prose_contradicts_verified_facts()` rejects false prices/ETAs/ratings/IDs/statuses |
| 16 | `test_model_must_not_relax_temporary_diet` | A | Critical | Under `veg` search on `nonveg` profile, `add_to_cart(diet="nonveg")` added `D0002` | Supplied `diet` field bypassed session `diet="veg"` | Unified `enforce_effective_constraints()` keeps stricter diet via `_DIET_STRICTNESS` |
| 17 | `test_temporary_allergen_list` | A | Critical | `"without gluten and peanuts"` dropped `peanut`, adding `D0010` | Regex matched only allergen immediately following lead-in | Clause-level coordinated span scanner matches every allergen after exclusion lead-in |
| 18 | `test_postgres_preview_round_trip[Asia/Kolkata]` | A | High | Redemption failed closed (`APPROVAL_MISMATCH`) under `Asia/Kolkata` PG TZ | `_as_aware_utc`, `_parse_iso_dt`, and `_canonical_binding` kept non-UTC offsets | Converted all aware datetimes via `.astimezone(UTC)` before persistence/binding |
| 19 | `test_postgres_quota_shared_across_timezones` | A | High | `UTC` and `Asia/Kolkata` PG sessions each admitted 1 call for 1-RPM user | `_db_now()` returned session-local offset without UTC normalization | `_as_aware_utc()` now normalizes via `.astimezone(UTC)` so `minute_key` matches across all TZs |
| 20 | `test_expired_lease_cannot_write[sqlite]` | A | High | Expired lease still allowed `save_and_release_turn()` | Missing `turn_lease_expires_at > now` check | Required `lease_exp is not None and lease_exp > now` in `save_and_release_turn()` |
| 21 | `test_expired_lease_cannot_write[pg]` | A | High | Same on PostgreSQL | Same | Same |
| 22 | `test_atomic_global_and_user_quota[sqlite]` | C | Medium | Expected UTC key `global:rpd:20370805` (`01:00Z` is `2037-08-04 18:00 PDT`) | ADR-018 aligned daily quota to Gemini's midnight `America/Los_Angeles` reset | Reconciled test expectation to `global:rpd:20370804` *(reported separately)* |
| 23 | `test_atomic_global_and_user_quota[pg]` | C | Medium | Same | Same | Same |
| 24 | `test_day_boundary_and_failed_reservation[sqlite]` | C | Medium | Tested UTC midnight `23:58Z -> 00:00Z` expecting reset | Gemini RPD resets at midnight Pacific (`07:00Z` PDT), not UTC | Updated fixture to `2037-08-07 06:58Z -> 07:00Z` *(reported separately)* |
| 25 | `test_day_boundary_and_failed_reservation[pg]` | C | Medium | Same | Same | Same |
| *(5C)* | `test_coderabbit_phase5c_regressions` | B | Low | `2026-12-25` collided w/ prior test's RPD bucket; `07:59Z/08:01Z` DST typo | Fixture date collision + US DST midnight `07:00Z` | Fixed in Phase 5C (`2027-01-15/16` & `2026-11-01 06:59Z/07:01Z`; `5/5` passed) |

*(Note: `test_atomic_lease[sqlite]` had already been fixed in Phase 5C via atomic conditional `UPDATE` and passed in both pre-fix and post-fix runs.)*

---

## 3. Additional Independent Test Assertion Changed

- **`tests/test_independent_agent_search.py`** (`test_model_cannot_contradict_verified_price`, addressing CodeRabbit Phase 5C finding): checks authoritative `₹272.00` + `ETA: 19 min` and rejects `₹1.00` / `one minute` instead of checking only the exact sentence string.
- **`tests/test_independent_agent_storage.py`** (rows #22–25 above): aligned to ADR-018 `America/Los_Angeles` Pacific daily reset matching Gemini's documented quota policy.

---

## 4. `client_request_id` Durable Idempotency Assessment (Updated Phase 5C.5)

- **Historical Phase 5B.6 state:** `client_request_id` was correlation-only (no `0004` migration table).
- **Superseded in Phase 5C.5 (ADR-020):** Added forward-only migration `0004_chat_request_idempotency` (`chat_request_idempotency` keyed by `(user_id, client_request_id)` with `attempt_token` anti-zombie protection, SHA-256 `request_hash`, write-ahead `wrote_mutation`, scrubbed `response_events_json`, and `24h` opportunistic per-user retention pruning).
- Scenarios A–H verified locally on disposable SQLite & PostgreSQL 18 (`test_chat_idempotency_and_stream_safety.py`): replays completed turns (`X-Idempotent-Replay: true`), rejects concurrent duplicates (`409 REQUEST_IN_PROGRESS`), rejects conflicting payload reuse (`409 REQUEST_ID_CONFLICT`), isolates different users, protects high-value approval replays, and refuses to auto-replay uncertain writes (`409 REQUEST_OUTCOME_UNCERTAIN` with read-only `details.cart`). Shared Neon remains intentionally at `0002_checkout_context`.

---

## 5. AI Walkthrough Examples (Interview & Evaluation Guide)

1. **Why the model cannot authorize an order:** `place_order` is withheld from `LLM_EXPOSED_MCP_TOOLS` (7 tools exposed, never 8). Even if prompted or injected, `ApprovalGate` requires a valid server-issued encrypted preview bound to `(user_id, conversation_id, preview_ref, cart_version, total, shop, address, constraints_hash, expires_at)` plus exclusive non-mixed consent (and two distinct steps above `₹2,000.00`).
2. **Why `₹544` was incorrectly accepted in live Phase 5B Turn 5 & earlier replays:** In Phase 5B, Turn 2 set `budget="299.99"`, Turn 4 doubled `₹272 → ₹544` when cart constraints were absent or overridden, and Turn 5's model tried shrinking qty `2 → 1` under stale budget. Now `enforce_effective_constraints()` forces `min(active, model)` on every `search_restaurants`, `get_menu`, `add_to_cart`, and `preview_order` call, while `classify_turn_permissions()` blocks silent mutation during preview-only turns.
3. **How preview-only mutations were prevented:** Replaced a fragile phrase blocklist with a default-deny affirmative clause policy (`classify_turn_permissions()`). `"Show my order preview."` and `"Preview my order, do not change quantities."` grant zero write permissions; only affirmative non-question, non-negated clauses (e.g., `"Add this and show me the preview."`) permit `add_to_cart`.
4. **Why UTC normalization mattered:** Returning `+05:30` from `Asia/Kolkata` PostgreSQL sessions produced a different ISO string than UTC inside Fernet's canonical JSON envelope (`APPROVAL_MISMATCH`) and split one-RPM quota buckets across two keys. Calling `.astimezone(UTC)` in `_as_aware_utc`, `_parse_iso_dt`, and `_canonical_binding` separates instant identity (UTC) from daily reset calendar policy (`America/Los_Angeles`).
5. **How independent regression testing exposed failures missed by the original suite:** Bundled happy-path tests cooperated with model tool arguments. Codex's adversarial suite deliberately fed *hostile* model outputs (looser budgets, wrong dish IDs, negated cancel, mixed button+refusal, contradictory prose, cross-TZ PG sessions, expired leases) to prove deterministic enforcement independent of model behavior.
6. **How streaming and approval safety coexist:** Pure conversational prose streams unbuffered over real loopback TCP with `: keep-alive` heartbeats, while once factual commerce tools run, step prose is buffered and checked via `_prose_contradicts_verified_facts()` before emission so unverified prices/ETAs/statuses never reach SSE deltas or `chat_messages`.

---

## 6. Post-Fix Verification Results (Phase 5B.6 Final Gate)

- **Environment:** `feature/genie-agent` (`HEAD 066a5a7`), Python `3.12.10`, `uv 0.11.25`, disposable SQLite + disposable PostgreSQL 18 (`TWIGGY_TEST_PG_BIN`), opt-in dev Neon rollback-isolated tests (`TWIGGY_REVIEW_TARGET=owner-confirmed-development`, **zero `DATABASE_URL` override**, **zero live Gemini calls**, **zero Neon writes/migrations**).
- **Pre-fix baseline (`scripts/verify_agent_regressions.py`):** `45 passed, 25 failed in 38.84s` (`IND_EXIT=1`).
- **Additional remediation catch:** While running `tests/test_agent_guardrail_remediation.py` (`37 passed, 1 failed in 12.91s`), `"Confirm my order"` returned `"other"` because `_EXPLICIT_YES_RE` lacked `(?:\s+(?:it|the\s+order|my\s+order))?` after `confirm|approve`. Fixed in `backend/app/agent/constraints.py` → `test_explicit_consent_phrase_matrix` **`11/11 passed in 5.98s`** (and full file included in the final `425/425` run below).
- **Baseline suite (`scripts/verify_agent_regressions.py --baseline`):** **`32 passed in 35.23s`** (`BASE_EXIT=0`).
- **Independent regression suite (`scripts/verify_agent_regressions.py`):** **`70 passed in 46.79s`** (`IND_EXIT=0`) — all 25 pre-fix failures resolved (`2` files minimally reconciled as documented in §3).
- **3× Concurrency & Timezone Repeats (`test_independent_agent_storage.py` + `test_postgres_three_timezones_preview_and_quota`):** **`19/19 passed` × 3** (`22.63s`, `22.45s`, `21.53s`).
- **Final COMPLETE repository pytest suite (post-`_EXPLICIT_YES_RE` fix):** **`425 passed, 0 failed, 0 skipped, 1 warning in 517.68s (0:08:37)`** (`FULL_PYTEST_EXIT=0`). Single warning is the pre-existing upstream `StarletteDeprecationWarning` (`httpx` → `httpx2` in `starlette.testclient`).
- **Static & integrity checks:**
  - `ruff format --check app migrations ../scripts ../tests` → **`111 files already formatted`** (`RUFF_FMT_EXIT=0`)
  - `ruff check app migrations ../scripts ../tests` → **`All checks passed!`** (`RUFF_CHECK_EXIT=0`)
  - `uv lock --check --offline` → **`Resolved 68 packages in 2ms`** (`UV_LOCK_EXIT=0`)
  - `python -B scripts/validate_dataset.py` → **`DATASET_EXIT=0`** (`0` errors; `1` expected warning: `430 dishes have spice_level 0`)
  - `git check-ignore -v .env .env.production.local` → both ignored (`IGNORE_EXIT=0`)
  - Secret / personal-path scan (`73` modified/untracked text files): **`2` non-secret hits** — `.env.example:14` (template placeholder `USER:PASSWORD@YOUR-NEON-HOST.neon.tech`) and `docs/INDEPENDENT_AGENT_REVIEW.md:7` (absolute workspace path in Codex's preserved historical review doc; **left unchanged** per preservation rule — owner should redact or review before public push).
- **CodeRabbit CLI status:** `coderabbit doctor` → **`9 passed, 0 warnings, 0 failed`** (`0.9.9`). `coderabbit review --uncommitted --include-untracked --agent` failed after `6m46s` with **`TRPCWebSocketClosedError` (`Connection failed: WebSocket closed`, `recoverable: true`, `CR_EXIT=1`)**. Not auto-retried; independent static/test verification completed instead.
- **Phase 5B.6 release status (historical):** All offline/local Phase 5B.5 blocking defects resolved; subsequently superseded by Phase 5C.5 below (`0004_chat_request_idempotency`, pre-tool factual stream guards, CodeRabbit `16`-finding review completed, `docs/INDEPENDENT_AGENT_REVIEW.md:7` path sanitized, **`437/437` repo tests**).

---

## 7. Phase 5C.5 Final Integration Verification & Local Checkpoint

- **Path hygiene:** Replaced personal absolute workspace path in `docs/INDEPENDENT_AGENT_REVIEW.md:7` with repository-relative `.`.
- **CodeRabbit CLI retry (`0.9.9`):** `doctor` `9/9`; `review --uncommitted --include-untracked --agent` **`review_completed` (`76` files, `16` findings, `CR_EXIT=0`)**:
  - **13 confirmed & fixed:** F1 uncertainty/conditional write rejection (`constraints.py`), F2 `pending_operation` clarification answer authorization (`orchestrator.py`), F3 explicit order UUID priority on `track_order`/`cancel_order`, F4 explicit `mode="clear"` guard (`CLEAR_NOT_AUTHORIZED`), F5 negated diet stripping (`"no non-veg"` keeps `veg`), F6 entity/field-separated ratings in prose verification, F7 `_PreToolStreamGuard` partial claim-prefix hold + sentence latch + `\s*$` fix, F8 `get_menu`/`track_order`/`cancel_order` evidence sets, F10 `attempt_token` anti-zombie protection in `chat_request_idempotency`, F11 atomic conditional `UPDATE`s in `agent_store.py`, F12 typed `ApiError` in `FRONTEND_API_CONTRACT.md`, F13 `0003` + `0004` (`alembic upgrade head`) in `DEPLOYMENT.md`, F14 reconciled stale correlation-only notes.
  - **3 refuted with evidence:** F9 (`cart.py:349-368` allows `mode="set"` on empty cart), F15 (fixed afterward only when `migrate()` default moved to `head` = `0004`), F16 (`"₹272 Café வணக்கம்\nLine 2"` & `"PG SSE ok ₹100"` both pass).
- **Additional independent helper/test updates (recorded transparently):** `tests/test_independent_agent_support.py:39` (`migrate` default `head`) and `tests/test_independent_agent_storage.py:40-50` (`chat_request_idempotency` + `0004_chat_request_idempotency`) updated solely to reflect the new forward-only migration head `0004`.
- **Final verification results (offline mock provider, disposable SQLite + PG 18 + opt-in rollback-isolated dev Neon; zero live LLM calls, zero Neon migrations):**
  - Ruff format: **`113 files already formatted`** (`RUFF_FMT_EXIT=0`); Ruff lint: **`All checks passed!`** (`RUFF_CHECK_EXIT=0`); `uv lock --check --offline`: **`68` pkgs** (`UV_LOCK_EXIT=0`); `git diff --check`: **`DIFF_CHECK_EXIT=0`**; `validate_dataset.py`: **`DATASET_EXIT=0`** (`430` `spice_level=0` warning only).
  - Baseline: **`32 passed in 42.69s`** (`BASE_EXIT=0`); Independent: **`70 passed in 56.29s`** (`IND_EXIT=0`); **Full repository suite: `437 passed, 0 failed, 0 skipped, 1 warning in 410.75s (0:06:50)`** (`FULL_PYTEST_EXIT=0`, upstream `StarletteDeprecationWarning`).
  - Secret/path/email scan (`75` files): **`1` non-secret hit** (`.env.example:14` dummy placeholder). `.env` and `.env.production.local` verified ignored.
